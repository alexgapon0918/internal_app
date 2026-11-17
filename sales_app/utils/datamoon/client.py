"""HTTP client for the DataMoon Enrichment API (v2).

Transport only. Knows nothing about our templates or what we store -- see
mapping.py for the shape translation and the field allowlist.

VERIFIED against the live vendor on 2026-09-28, so the following are facts:

    POST https://app.datamoon.com/api/v2/GetDataByPhone
    Content-Type: application/json
    {"api_key": "<key>", "phone": "6199174651"}
    -> 200 {"success":true,"customId":null,"data":{"identities":[ {...} ]}}

* the key goes in the JSON BODY as "api_key", NOT in a header
* a bad key -> 403 {"error":"Invalid API key."}
* a missing field -> 422 {"success":false,"error(s)":{...}}
* a miss -> 200 with an empty identities list
* phone accepts bare 10-digit and +1 E.164 -- identical responses
* exactly two endpoints exist; GetDataByAddress/Name/MD5/IP, Enrich, Identity,
  GetCredits, Balance, Usage and Account all 404

NOTE: this is a DIFFERENT PRODUCT from the intent/export API at
intentapi.datamoon.com, which uses an X-API-Key header and whose key was
inactive on 2026-09-24. Do not merge the two clients.

BUDGET. The vendor publishes no quota, no price and no credits endpoint, so
every call -- hit, miss or error -- writes an ApiCallLedger row and is refused
once budget.DAILY_CALL_CAP is spent. Retries do not count as extra spend.
"""

from __future__ import annotations

import logging
import time

import requests
from decouple import config
from django.utils import timezone

from sales_app.ledger_attribution import ledger_rep_fields
from sales_app.models import ApiCallLedger

from . import budget
from .errors import DataMoonAuthError, DataMoonError, DataMoonQuotaError

logger = logging.getLogger(__name__)

_MAX_RETRIES = 3
_TIMEOUT = (5, 30)  # (connect, read), same as prefi and elementix.
_DEFAULT_BASE_URL = "https://app.datamoon.com/api/v2"

PHONE_ENDPOINT = "GetDataByPhone"
EMAIL_ENDPOINT = "GetDataByEmail"


def _base_url() -> str:
    # Read lazily: a module-level config() breaks import when the env var is
    # absent, and views.py imports this module at startup.
    return config("DATAMOON_API_URL", default=_DEFAULT_BASE_URL).rstrip("/")


def api_key() -> str | None:
    """The configured key, or None."""
    return config("DATAMOON_API_KEY", default=None) or config("datamoon", default=None)


def is_configured() -> bool:
    return bool(api_key())


def _record(endpoint: str, user_id: int | None, outcome: str) -> None:
    """One ledger row per call. Never lets a bookkeeping failure break a
    lookup a rep is waiting on."""
    try:
        ApiCallLedger.objects.create(
            called_at=timezone.now(),
            endpoint=endpoint,
            # OTHER rather than a new Caller choice on purpose: adding one
            # generates a migration, and deploy does not run migrations here
            # (they are applied by hand). The endpoint field carries the
            # detail instead.
            caller=ApiCallLedger.Caller.OTHER,
            user_id=user_id,
            outcome=outcome,
            # The rep whose request spent this lookup, or NULL.
            **ledger_rep_fields(),
        )
    except Exception:  # pragma: no cover - bookkeeping must not break a lookup
        logger.exception("Could not write DataMoon ledger row for %s", endpoint)


def _call(endpoint: str, payload: dict, user_id: int | None) -> dict:
    """POST one lookup, with the cap, the ledger and the retry ladder.

    Raises DataMoonAuthError on a missing key or 401/403 (never retried, body
    never logged -- the key travels in the body and may be echoed back),
    DataMoonQuotaError when our own daily cap is spent, DataMoonError on
    anything else.
    """
    key = api_key()
    if not key:
        raise DataMoonAuthError("No DataMoon API key is configured.")

    if budget.remaining_today() <= 0:
        raise DataMoonQuotaError(
            f"The DataMoon daily cap of {budget.DAILY_CALL_CAP} calls is spent. "
            "This is our own ceiling, not the vendor's -- raise "
            "budget.DAILY_CALL_CAP once pricing is agreed."
        )

    url = f"{_base_url()}/{endpoint}"
    body = dict(payload, api_key=key)
    last_error = None

    for attempt in range(1, _MAX_RETRIES + 1):
        try:
            resp = requests.post(
                url,
                json=body,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                timeout=_TIMEOUT,
            )

            if resp.status_code in (401, 403):
                # Never retry an auth failure and never echo the body: the key
                # was in the request, so the response may contain it.
                _record(endpoint, user_id, "error")
                raise DataMoonAuthError(
                    f"DataMoon rejected the API key (HTTP {resp.status_code}). "
                    "It may have been rotated or deactivated."
                )

            if 500 <= resp.status_code < 600:
                last_error = f"DataMoon returned HTTP {resp.status_code}."
                logger.error(
                    "DataMoon 5xx on %s, attempt %s/%s",
                    endpoint,
                    attempt,
                    _MAX_RETRIES,
                )
                if attempt < _MAX_RETRIES:
                    time.sleep(2**attempt)
                    continue
                _record(endpoint, user_id, "error")
                raise DataMoonError(last_error)

            if 400 <= resp.status_code < 500:
                # 422 is a malformed lookup and 429 would be rate limiting.
                # Neither is retryable and neither is a bug in this client.
                _record(endpoint, user_id, "error")
                raise DataMoonError(
                    f"DataMoon rejected the request to {endpoint} "
                    f"(HTTP {resp.status_code})."
                )

            payload_out = resp.json()
            identities = ((payload_out or {}).get("data") or {}).get("identities") or []
            _record(endpoint, user_id, "hit" if identities else "not_found")
            # The endpoint is logged; the payload is not. It carries a phone
            # or an email and the key.
            logger.info(
                "DataMoon %s -> %s (%s identities)",
                endpoint,
                resp.status_code,
                len(identities),
            )
            return payload_out

        except (requests.Timeout, requests.ConnectionError) as exc:
            last_error = f"Could not reach DataMoon: {exc}"
            logger.warning(
                "DataMoon network error on %s, attempt %s/%s",
                endpoint,
                attempt,
                _MAX_RETRIES,
            )
            if attempt < _MAX_RETRIES:
                time.sleep(2**attempt)
                continue
            _record(endpoint, user_id, "error")
            raise DataMoonError(last_error)

        except ValueError as exc:
            # 200 with a non-JSON body.
            _record(endpoint, user_id, "error")
            raise DataMoonError(f"DataMoon returned a non-JSON body: {exc}")

    raise DataMoonError(last_error or "DataMoon call failed.")


def get_data_by_phone(phone: str, *, user_id: int | None = None) -> dict:
    """Look one phone up. Bare 10-digit and +1 E.164 both work unchanged."""
    return _call(PHONE_ENDPOINT, {"phone": phone}, user_id)


def get_data_by_email(email: str, *, user_id: int | None = None) -> dict:
    """Look one email up.

    Phone is the better key: in the 2026-09-28 sample a real personal address
    returned zero identities while 5 of 6 phones matched.
    """
    return _call(EMAIL_ENDPOINT, {"email": email}, user_id)
