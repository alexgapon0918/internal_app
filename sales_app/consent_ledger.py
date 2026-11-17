"""Validate and store consent records (WEB-03 / LAM-06 / WEB-07).

Two callers:

* ``client_soft_pull_refresh`` (views.py), for the dashboard soft-pull
  authorization the softPullRefresh Lambda forwards (LAM-06).
* ``lead_consent_intake`` (below), for the lead forms' consents that the
  signup Lambda forwards (WEB-03).

The browser chooses the text version and reports the hash it rendered; this
module checks both against ``lead_consent_texts`` so a client can't invent a
version or claim a hash for words it never showed. IP and user agent are
always the CALLER's view of the consumer (the Lambda's API Gateway request
context), passed in separately -- never read from the consent object itself.
"""

import datetime
import hmac
import json
import logging
import re

from decouple import config
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_ipv46_address
from django.db import transaction
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from sales_app.models import (
    ConsentKind,
    ConsentSource,
    LeadConsentRecord,
    LeadConsentText,
)

logger = logging.getLogger(__name__)

_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_E164 = re.compile(r"^\+[1-9]\d{6,14}$")
_USER_AGENT_MAX = 512
_PAGE_URL_MAX = 500
_BUTTON_LABEL_MAX = 100


class ConsentRecordError(ValueError):
    """The consent object is missing, malformed or doesn't match a known text.

    The message is for logs. Callers show the consumer generic copy.
    """


def allow_unapproved_texts():
    """Test environments only: accept placeholder (unapproved) texts where
    approval is otherwise required. Mirrors the Lambda's
    ALLOW_PLACEHOLDER_CONSENT_TEXT."""
    return bool(getattr(settings, "ALLOW_UNAPPROVED_CONSENT_TEXT", False))


def _parse_timestamp(value):
    if not isinstance(value, str) or not value or len(value) > 64:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _clean_ip(value):
    if value in (None, ""):
        return None
    value = str(value).strip()
    try:
        validate_ipv46_address(value)
    except ValidationError:
        raise ConsentRecordError(f"not an IP address: {value!r}")
    return value


def store_consent_record(
    record,
    *,
    kind,
    source,
    require_approved,
    ip_address,
    user_agent="",
    user_id=None,
    phone_e164="",
    email="",
    request_id="",
    require_checked=False,
):
    """Validate one consent object and append it to lead_consent_records.

    ``record`` is the browser's object:
        {"text_version", "text_hash", "checked", "timestamp" (or
         "client_timestamp"), optional "page_url", "button_label"}

    Raises ConsentRecordError when it doesn't check out; nothing is stored.
    """
    if not isinstance(record, dict):
        raise ConsentRecordError(
            f"consent record is not an object: {type(record).__name__}"
        )

    version = record.get("text_version")
    text_hash = record.get("text_hash")
    checked = record.get("checked")
    client_ts = _parse_timestamp(
        record.get("timestamp") or record.get("client_timestamp")
    )

    if not isinstance(version, str) or not version:
        raise ConsentRecordError("text_version missing")
    text = LeadConsentText.objects.filter(pk=version).first()
    if text is None:
        raise ConsentRecordError(f"unknown text_version {version!r}")
    if text.kind != kind:
        raise ConsentRecordError(
            f"text_version {version!r} is a {text.kind}, not a {kind}"
        )
    if not isinstance(text_hash, str) or not _SHA256_HEX.match(text_hash):
        raise ConsentRecordError("text_hash is not a SHA-256 hex digest")
    if not hmac.compare_digest(text_hash, text.sha256):
        raise ConsentRecordError(f"text_hash does not match text_version {version!r}")
    if require_approved and not text.approved and not allow_unapproved_texts():
        raise ConsentRecordError(f"text_version {version!r} is not counsel-approved")
    if not isinstance(checked, bool):
        raise ConsentRecordError("checked is not a boolean")
    if require_checked and not checked:
        raise ConsentRecordError("checkbox not ticked")
    if client_ts is None:
        raise ConsentRecordError("timestamp is not ISO 8601 with a zone")
    if source not in ConsentSource.values:
        raise ConsentRecordError(f"unknown source {source!r}")

    return LeadConsentRecord.objects.create(
        text=text,
        kind=kind,
        text_hash=text_hash,
        checked=checked,
        client_timestamp=client_ts,
        page_url=str(record.get("page_url") or "")[:_PAGE_URL_MAX],
        button_label=str(record.get("button_label") or "")[:_BUTTON_LABEL_MAX],
        ip_address=_clean_ip(ip_address),
        user_agent=str(user_agent or "")[:_USER_AGENT_MAX],
        user_id=user_id,
        phone_e164=phone_e164 or "",
        email=(email or "")[:254],
        source=source,
        request_id=str(request_id or "")[:64],
    )


# ---------------------------------------------------------------------------
# Intake for the signup Lambda (WEB-03).
# ---------------------------------------------------------------------------

# Lead form -> its consents. marketing_contact is on every form; credit_pull
# only where a pull follows (the lander).
_LEAD_CONSENT_KINDS = {
    ConsentKind.MARKETING_CONTACT: True,  # required in every lead
    ConsentKind.CREDIT_PULL: False,  # optional key
}


def _lead_intake_authorized(request):
    """Same shared-secret pattern as _client_soft_pull_authorized, with its own
    secret: the signup Lambda must not be able to start a credit pull, and the
    soft-pull Lambda has no business writing lead consents. A missing or blank
    secret denies."""
    expected = config("LEAD_CONSENT_SECRET", default="")
    provided = request.META.get("HTTP_X_GOODLOAN_SERVICE_TOKEN", "")
    if not expected or not provided:
        return False
    return hmac.compare_digest(str(provided), str(expected))


@csrf_exempt
@require_http_methods(["POST"])
def lead_consent_intake(request):
    """Store the consent records of one lead (called by the signup Lambda).

    Request:
        X-Goodloan-Service-Token: <LEAD_CONSENT_SECRET>
        {
          "source": "lander" | "signup",
          "phone_e164": "+12025550147",
          "email": "...",                       optional
          "ip": "<API Gateway sourceIp>",
          "user_agent": "<User-Agent header>",
          "request_id": "<Lambda request id>",  optional
          "consent": {
            "marketing_contact": {text_version, text_hash, checked, timestamp,
                                  page_url, button_label},
            "credit_pull": {...}                 lander only
          }
        }

    All records of one lead are stored together or not at all.
    Unapproved (placeholder) texts ARE accepted here: this records what the
    consumer was shown, it authorizes nothing. The soft-pull path is the one
    that requires approved wording.

    Responses: 201 {"stored": [ids]}, 400 {"error": ...}, 403.
    """
    if not _lead_intake_authorized(request):
        logger.warning("unauthorised lead consent intake attempt")
        return JsonResponse({"error": "Not authorised."}, status=403)

    try:
        body = json.loads(request.body or "{}")
    except ValueError:
        return JsonResponse({"error": "Malformed request."}, status=400)
    if not isinstance(body, dict):
        return JsonResponse({"error": "Malformed request."}, status=400)

    source = body.get("source")
    if source not in (ConsentSource.LANDER, ConsentSource.SIGNUP):
        return JsonResponse({"error": "source must be lander or signup."}, status=400)

    phone = str(body.get("phone_e164") or "").strip()
    if not _E164.match(phone):
        return JsonResponse({"error": "phone_e164 must be E.164."}, status=400)

    if not body.get("ip"):
        return JsonResponse({"error": "ip is required."}, status=400)

    consent = body.get("consent")
    if not isinstance(consent, dict) or not isinstance(
        consent.get(ConsentKind.MARKETING_CONTACT), dict
    ):
        return JsonResponse(
            {"error": "consent.marketing_contact is required."}, status=400
        )
    unknown = set(consent) - set(_LEAD_CONSENT_KINDS)
    if unknown:
        return JsonResponse(
            {"error": f"unknown consent kinds: {sorted(unknown)}"}, status=400
        )

    try:
        with transaction.atomic():
            stored = [
                store_consent_record(
                    consent[kind],
                    kind=kind,
                    source=source,
                    require_approved=False,
                    ip_address=body.get("ip"),
                    user_agent=body.get("user_agent") or "",
                    phone_e164=phone,
                    email=str(body.get("email") or "").strip(),
                    request_id=body.get("request_id") or "",
                )
                for kind in _LEAD_CONSENT_KINDS
                if kind in consent
            ]
    except ConsentRecordError as exc:
        logger.warning("lead consent refused: %s", exc)
        return JsonResponse({"error": str(exc)}, status=400)

    return JsonResponse({"stored": [r.pk for r in stored]}, status=201)
