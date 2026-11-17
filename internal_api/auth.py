"""Who is calling the internal API: a rep, or goodloan-api itself.

Two credentials, and every view checks one of them (``internal_endpoint``):

- A rep token, ``Authorization: Bearer glr_...``. POST /internal/token issues
  it to an existing InternalUser for their portal password plus a code from
  the authenticator they already set up for the portal (django-two-factor's
  TOTP device). The app forwards it on each call, so Django knows which rep is
  asking and scopes what they see (scoping.py). It may read and write.

- The service token, ``X-GoodLoan-Service-Token``, compared in constant time
  with INTERNAL_API_SECRET. For server-to-server reads where no rep is
  signed in (an offer page a client opened, a background refresh). An unset
  secret refuses everything. It is read-only: a write needs a rep, so every
  change is attributed to a person.

Rep tokens are signed (django.core.signing, SECRET_KEY), not stored, so this
app has no table and no migration. That also means a token cannot be revoked
one by one; it dies when it expires (an hour by default), and at once when the
rep's password changes, their account is deactivated, or their TOTP device is
removed, because each request re-checks all three. A token can be refreshed
without the password, but never past twelve hours from the sign-in.

Tokens and passwords are never logged.
"""

import hmac
import logging
import time
from dataclasses import dataclass
from functools import wraps
from typing import Optional

from decouple import config
from django.contrib.auth import authenticate, get_user_model
from django.core import signing
from django.core.cache import cache
from django.http import JsonResponse
from django.utils.crypto import salted_hmac
from django.views.decorators.csrf import csrf_exempt
from django_otp.plugins.otp_totp.models import TOTPDevice

logger = logging.getLogger(__name__)

SERVICE_HEADER = "HTTP_X_GOODLOAN_SERVICE_TOKEN"
TOKEN_PREFIX = "glr_"
_SALT = "internal_api.rep_token.v1"

# Sign-in attempts that fail (password or code) before /internal/token stops
# answering for that username or address, and for how long.
MAX_FAILED_SIGN_INS = 5
LOCKOUT_SECONDS = 15 * 60


def rep_token_ttl():
    return config("INTERNAL_API_REP_TOKEN_TTL_SECONDS", default=3600, cast=int)


def rep_session_max():
    return config("INTERNAL_API_REP_SESSION_MAX_SECONDS", default=12 * 3600, cast=int)


@dataclass(frozen=True)
class Principal:
    """The caller. ``rep`` is the InternalUser for a rep token, None for the service."""

    kind: str
    rep: Optional[object] = None

    @property
    def is_service(self):
        return self.kind == "service"

    @property
    def label(self):
        """Who an edit is recorded against (ClientFieldEdit.edited_by)."""
        return self.rep.get_username()[:150] if self.rep else "service:goodloan-api"


SERVICE = Principal(kind="service")


def service_token_matches(request):
    expected = config("INTERNAL_API_SECRET", default="")
    provided = request.META.get(SERVICE_HEADER, "")
    if not expected or not provided:
        return False
    return hmac.compare_digest(str(provided), str(expected))


def has_confirmed_totp(user):
    return TOTPDevice.objects.devices_for_user(user, confirmed=True).exists()


def verify_totp(user, code):
    """True when ``code`` is a current code from one of the rep's authenticators.

    TOTPDevice.verify_token refuses a code already used (replay) and backs
    off after repeated failures (django-otp's throttling), so neither is
    reimplemented here.
    """
    code = "".join(str(code or "").split())
    if not code.isdigit():
        return False
    return any(
        device.verify_token(code)
        for device in TOTPDevice.objects.devices_for_user(user, confirmed=True)
    )


def _fingerprint(user):
    """Changes when the password, the active flag or the account changes."""
    return salted_hmac(
        _SALT, f"{user.pk}:{user.password}:{user.is_active}"
    ).hexdigest()[:24]


def issue_rep_token(user, authenticated_at=None):
    """(token, expires_at epoch seconds) for a rep who just proved who they are.

    ``authenticated_at`` carries a refresh's original sign-in time, so
    refreshing never stretches a session past rep_session_max().
    """
    now = int(time.time())
    signed_in = int(authenticated_at or now)
    payload = {"u": user.pk, "f": _fingerprint(user), "a": signed_in}
    token = TOKEN_PREFIX + signing.dumps(payload, salt=_SALT, compress=False)
    return token, min(now + rep_token_ttl(), signed_in + rep_session_max())


class TokenRejected(Exception):
    """A rep token that cannot be used. The message says why, for the caller."""


def rep_from_token(token):
    """(InternalUser, signed-in epoch) for a valid rep token, else TokenRejected."""
    if not token.startswith(TOKEN_PREFIX):
        raise TokenRejected("Not a GoodLoan rep token.")
    try:
        payload = signing.loads(
            token[len(TOKEN_PREFIX) :], salt=_SALT, max_age=rep_token_ttl()
        )
    except signing.SignatureExpired:
        raise TokenRejected("Your sign-in has expired. Sign in again.")
    except signing.BadSignature:
        raise TokenRejected("Not a GoodLoan rep token.")
    if time.time() - payload.get("a", 0) > rep_session_max():
        raise TokenRejected("Your sign-in has expired. Sign in again.")
    user = get_user_model().objects.filter(pk=payload.get("u")).first()
    if (
        user is None
        or not user.is_active
        or not hmac.compare_digest(str(payload.get("f", "")), _fingerprint(user))
        or not has_confirmed_totp(user)
    ):
        raise TokenRejected("This sign-in is no longer valid. Sign in again.")
    return user, payload["a"]


def _bearer(request):
    header = request.META.get("HTTP_AUTHORIZATION", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return None
    return value.strip()


def authenticate_request(request):
    """(Principal, None) or (None, the JsonResponse refusing the call).

    A bearer token wins over the service token when both are sent: the rep's
    identity is what scoping needs. A bad rep token is a 401 so the app knows
    to sign the rep in again; a missing or wrong service token is a 403.
    """
    token = _bearer(request)
    if token is not None:
        try:
            rep, _signed_in = rep_from_token(token)
        except TokenRejected as e:
            return None, JsonResponse(
                {"error": str(e), "code": "token_invalid"}, status=401
            )
        return Principal(kind="rep", rep=rep), None
    if service_token_matches(request):
        return SERVICE, None
    return None, JsonResponse({"error": "Forbidden"}, status=403)


def internal_endpoint(methods, service=True):
    """Gate a view on a rep token or the service token.

    ``methods``: the HTTP methods the view answers. ``service``: whether the
    service token may call it (reads); False for writes, which need a rep.
    The view is called as ``view(request, principal, ...)``. CSRF does not
    apply: no cookie or session is involved, only the headers above.
    """
    allowed = tuple(m.upper() for m in methods)

    def decorate(view):
        @csrf_exempt
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if request.method not in allowed:
                response = JsonResponse({"error": "Method not allowed"}, status=405)
                response["Allow"] = ", ".join(allowed)
                return response
            principal, refusal = authenticate_request(request)
            if refusal is not None:
                logger.warning(
                    "internal_api: refused %s %s (%s)",
                    request.method,
                    request.path,
                    refusal.status_code,
                )
                return refusal
            if principal.is_service and not service:
                return JsonResponse(
                    {
                        "error": "This needs a rep's sign-in; the service token is read-only.",
                        "code": "rep_required",
                    },
                    status=403,
                )
            if principal.rep is not None:
                # Code that attributes work to request.user (the API call
                # ledger) sees the rep, not AnonymousUser.
                request.user = principal.rep
            return view(request, principal, *args, **kwargs)

        return wrapped

    return decorate


# ---------------------------------------------------------------------------
# Sign-in throttling for POST /internal/token
# ---------------------------------------------------------------------------


def _client_ip(request):
    return request.META.get("REMOTE_ADDR", "") or "unknown"


def _fail_keys(request, username):
    return (
        f"internal_api:signin_fail:user:{username.strip().lower()}",
        f"internal_api:signin_fail:ip:{_client_ip(request)}",
    )


def sign_in_locked(request, username):
    try:
        return any(
            (cache.get(key) or 0) >= MAX_FAILED_SIGN_INS
            for key in _fail_keys(request, username)
        )
    except Exception:
        # The authenticator's own throttle still applies; a cache outage must
        # not lock every rep out.
        logger.exception("internal_api: sign-in throttle unavailable")
        return False


def record_failed_sign_in(request, username):
    try:
        for key in _fail_keys(request, username):
            if not cache.add(key, 1, LOCKOUT_SECONDS):
                cache.set(key, (cache.get(key) or 0) + 1, LOCKOUT_SECONDS)
    except Exception:
        logger.exception("internal_api: could not record a failed sign-in")


def clear_failed_sign_ins(request, username):
    try:
        cache.delete_many(list(_fail_keys(request, username)))
    except Exception:
        logger.exception("internal_api: could not clear failed sign-ins")


def resolve_username(identifier):
    """A username for what the rep typed: their username, or their email."""
    identifier = (identifier or "").strip()
    if not identifier:
        return ""
    User = get_user_model()
    if User.objects.filter(username=identifier).exists():
        return identifier
    matches = list(
        User.objects.filter(email__iexact=identifier).values_list(
            "username", flat=True
        )[:2]
    )
    # Two accounts on one email cannot be told apart; neither signs in by it.
    return matches[0] if len(matches) == 1 else identifier


def check_credentials(request, username, password):
    """The InternalUser for a right password, else None. Inactive users get None."""
    return authenticate(request, username=username, password=password)
