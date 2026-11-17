"""HTTP client for the Pre-Fi pre-qualification API (v2).

Transport only. Knows nothing about soft-pull categories or Django models
-- see mapping.py for the shape translation. Mirrors the retry/timeout
shape of fetch_enriched_data_api (views.py:102) so there is one outbound
HTTP idiom in this repo.

Vendor doc: Pre-Fi API Developer Documentation (Mortgage) v2.0, 06/04/26.
"""

import logging
import time

import requests
from decouple import config

from sales_app.utils.person_name import (
    describe_name_problem,
    readable_vendor_error,
    vendor_safe_name,
)

from .errors import PreFiAuthError, PreFiError, PreFiNameError

logger = logging.getLogger(__name__)

_MAX_RETRIES = 3
_TIMEOUT = (5, 30)  # (connect, read). Read is 30s: a credit pull is slow.

# Vendor doc v2 p.5 length caps on the optional matching fields. The vendor
# fails the whole pull on an over-cap value ("City can not exceed 15
# characters."), so one is left out rather than cut: a cut value is a wrong
# address, and Zip and State still place the consumer without City.
_OPTIONAL_CAPS = {"Address": 38, "City": 15, "State": 2, "Zip": 5}


def _base_url():
    # Read lazily. Module-level config() breaks import when the env var is
    # absent (see update_cpi_data.py for that anti-pattern) and views.py
    # imports this module.
    return config("PREFI_API_URL", default="https://api.pre-fi.com/api/v2").rstrip("/")


def _headers():
    return {
        "accept": "application/json",
        "content-type": "application/json",
        "Authorization": f"Bearer {config('PREFI_API_TOKEN')}",
    }


def ping():
    """GET /ping -- connectivity + credential check. Returns the vendor body."""
    resp = requests.get(f"{_base_url()}/ping", headers=_headers(), timeout=_TIMEOUT)
    if resp.status_code in (401, 403):
        raise PreFiAuthError("Pre-Fi rejected the access token.")
    resp.raise_for_status()
    return resp.json()


def prequalify(
    first_name,
    last_name,
    email,
    phone,
    consent_ip,
    consent_date,
    address=None,
    city=None,
    state=None,
    zip_code=None,
    dob=None,
    ssn=None,
    personal_income=None,
):
    """POST /pre-qualification. Returns the parsed vendor response dict.

    consent_date must already be an ISO-8601 string with offset
    (YYYY-MM-DDThh:mm:ssTZD) -- the vendor rejects naive timestamps.
    Optional fields are omitted from the payload entirely when empty rather
    than sent as null (an explicit null trips the vendor's validation), and
    also when longer than the vendor's cap (_OPTIONAL_CAPS).
    """
    # EXSTNGIMPL-376. The vendor validates names against [a-zA-Z '\-] and
    # answers a violation with "First name contains illegal characters.
    # Requires regex ...", which the error handling below hands to the rep
    # verbatim. Reps reported it on names that look perfectly valid, and they
    # were right: production holds 'Cecelie\u2060', where the offending
    # character is an invisible WORD JOINER.
    #
    # Normalise before sending, so a smart apostrophe, an en dash, an accent
    # or a zero-width mark never costs a soft pull. Then check the result
    # ourselves: failing here spends no vendor call and lets us say which
    # character is wrong instead of quoting a pattern.
    safe_first = vendor_safe_name(first_name)
    safe_last = vendor_safe_name(last_name)
    for value, label in ((safe_first, "First name"), (safe_last, "Last name")):
        problem = describe_name_problem(value, label=label)
        if problem:
            raise PreFiNameError(problem)

    payload = {
        "FirstName": safe_first,
        "LastName": safe_last,
        "Email": (email or "").strip(),
        "Phone": (phone or "").strip(),
        "ConsentDate": consent_date,
        "ConsentIP": consent_ip,
    }
    optional = {
        "Address": address,
        "City": city,
        "State": state,
        "Zip": zip_code,
        "DOB": dob,
        "SSN": ssn,
        "PersonalIncome": personal_income,
    }
    payload.update(
        {
            k: v
            for k, v in optional.items()
            if v and len(str(v)) <= _OPTIONAL_CAPS.get(k, len(str(v)))
        }
    )

    url = f"{_base_url()}/pre-qualification"
    last_error = None

    for attempt in range(1, _MAX_RETRIES + 1):
        try:
            resp = requests.post(
                url, json=payload, headers=_headers(), timeout=_TIMEOUT
            )

            if resp.status_code in (401, 403):
                # Never retry an auth failure and never log the response body
                # -- the vendor may echo the token back in it.
                raise PreFiAuthError("Pre-Fi rejected the access token.")

            if 500 <= resp.status_code < 600:
                last_error = f"The soft pull service returned HTTP {resp.status_code}."
                logger.error("Pre-Fi 5xx on attempt %s/%s", attempt, _MAX_RETRIES)
                if attempt < _MAX_RETRIES:
                    time.sleep(2**attempt)
                    continue
                raise PreFiError(last_error)

            resp.raise_for_status()
            data = resp.json()

            # The vendor can answer HTTP 200 with Status "Failure".
            if data.get("Status") != "Success":
                # EXSTNGIMPL-376: "the error message is readable for a rep, not
                # a raw regex". The names are normalised and checked above, so
                # reaching this with a name complaint means the vendor's rule
                # is stricter than the one we were given -- still not something
                # to hand a rep as a pattern.
                #
                # The list goes in unjoined: joining first let one entry's
                # rewrite swallow the rest of them.
                errors = readable_vendor_error(data.get("Errors") or [])
                raise PreFiError(errors or "The soft pull returned no offers.")

            return data

        except (requests.Timeout, requests.ConnectionError) as exc:
            last_error = f"Could not reach the soft pull service: {exc}"
            logger.warning(
                "Pre-Fi network error on attempt %s/%s", attempt, _MAX_RETRIES
            )
            if attempt < _MAX_RETRIES:
                time.sleep(2**attempt)
                continue
            raise PreFiError(last_error)

    raise PreFiError(last_error or "The soft pull request failed.")
