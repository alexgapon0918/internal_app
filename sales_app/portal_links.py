"""Opaque per-client sign-in links for mailers (ISA-10).

A mailer prints ``https://www.goodloan.ai/signin?t=<token>`` (or a QR code of
it). The token is ``secrets.token_urlsafe(16)``: 128 random bits, 22 URL-safe
characters, no padding. Only its sha256 is stored, in ``portal_link_tokens``.

The contract the sign-in side (lambdas ``go_lander_auth``) must honour, and
which ``resolve_signin_token`` below implements for reference and tests:

* Reject anything that is not exactly 22 characters of ``[A-Za-z0-9_-]``
  before touching the database.
* Look up ``sha256(token)`` with ``purpose = 'signin'``, ``revoked_at IS NULL``
  and ``expires_at > now()``. Unknown, expired and revoked all get the same
  answer.
* The token identifies the client to start OTP sign-in for. It is never a
  session, never skips the one-time code, and nothing about the client (name,
  username, phone, user_id) goes back to the browser before the code is
  verified.
* Stamp ``used_at`` once the code is verified, not on resolve: link scanners
  and repeat QR scans would otherwise burn it.

Nothing here talks to Cognito or AWS. Minting is a database insert.
"""

import hashlib
import re
import secrets
from datetime import timedelta

from django.utils import timezone

from sales_app.models import PortalLinkToken

SIGNIN_URL = "https://www.goodloan.ai/signin"

# How long a printed link keeps working. A mailer sits on a counter for weeks
# and a campaign runs for about two months (the books print "valid through"
# 60 days out), so 90 days covers the campaign with room to spare.
DEFAULT_TTL_DAYS = 90

TOKEN_BYTES = 16  # 128 bits
TOKEN_PATTERN = re.compile(
    r"[A-Za-z0-9_-]{22}"
)  # used with fullmatch: "$" would accept a trailing newline


def hash_token(token):
    """Hex sha256 of the exact ASCII token string printed on the mailer."""
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def signin_url(token):
    return f"{SIGNIN_URL}?t={token}"


def mint_signin_token(user_id, *, batch="", created_by="", ttl_days=DEFAULT_TTL_DAYS):
    """Create a token for one client and return the RAW token.

    The raw value is returned once and never stored. Callers print it and drop
    it; losing it only means minting another.
    """
    if ttl_days <= 0:
        raise ValueError("ttl_days must be positive")
    token = secrets.token_urlsafe(TOKEN_BYTES)
    now = timezone.now()
    PortalLinkToken.objects.create(
        token_hash=hash_token(token),
        user_id=int(user_id),
        purpose=PortalLinkToken.PURPOSE_SIGNIN,
        batch=batch[:100],
        created_by=created_by[:150],
        created_at=now,
        expires_at=now + timedelta(days=ttl_days),
    )
    return token


def mint_signin_link(user_id, **kwargs):
    """``mint_signin_token`` wrapped as the URL a mailer prints."""
    return signin_url(mint_signin_token(user_id, **kwargs))


def resolve_signin_token(token):
    """Reference resolver: the active PortalLinkToken for ``token``, or None.

    Unknown, malformed, expired, revoked and wrong-purpose tokens all return
    None, so a caller cannot tell them apart.
    """
    if not isinstance(token, str) or not TOKEN_PATTERN.fullmatch(token):
        return None
    return (
        PortalLinkToken.objects.filter(
            token_hash=hash_token(token),
            purpose=PortalLinkToken.PURPOSE_SIGNIN,
            revoked_at__isnull=True,
            expires_at__gt=timezone.now(),
        )
        .only("id", "user_id")
        .first()
    )


def mark_used(link):
    """Record the first verified sign-in through ``link``. Idempotent."""
    PortalLinkToken.objects.filter(pk=link.pk, used_at__isnull=True).update(
        used_at=timezone.now()
    )


def revoke(*, user_id=None, batch=None):
    """Revoke every active token for a client, a mail run, or both.

    Returns the number of tokens revoked. Refuses to run with no filter, so a
    slip cannot revoke every printed link at once.
    """
    if user_id is None and not batch:
        raise ValueError("revoke needs a user_id or a batch")
    qs = PortalLinkToken.objects.filter(revoked_at__isnull=True)
    if user_id is not None:
        qs = qs.filter(user_id=int(user_id))
    if batch:
        qs = qs.filter(batch=batch)
    return qs.update(revoked_at=timezone.now())
