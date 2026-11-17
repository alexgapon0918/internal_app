"""HTTP client for the Elementix investor-intelligence API (v1).

Transport only. Knows nothing about our scoring or templates -- see mapping.py
for the shape translation. Deliberately mirrors the retry/timeout/lazy-config
shape of sales_app/utils/prefi/client.py so there is one outbound HTTP idiom
in this repo.

VERIFIED against a live 200 on 2026-08-14:
    GET https://app.elementix.com/api/v1/coverage?page=1&perPage=1
    Authorization: Bearer <key>
    -> {"data": [ {...} ], "nextPage": 2}
The base URL, the auth header form, and the {data, nextPage} envelope are
therefore facts. Everything in mapping.py is not -- read the header there.

BUDGET. The trial is capped at 10,000 requests and 500 unlock credits, and the
request cap binds first. Every call increments a process-local counter
(request_count()); nothing in this prototype spends a credit, and there is no
unlock function here on purpose -- adding one is a deliberate act, not an
import away.
"""

from __future__ import annotations

import logging
import time

import requests
from decouple import config

from .errors import ElementixAuthError, ElementixBlockedFilterError, ElementixError

logger = logging.getLogger(__name__)

_MAX_RETRIES = 3
_TIMEOUT = (5, 30)  # (connect, read), same as prefi.
_DEFAULT_BASE_URL = "https://app.elementix.com/api/v1"

# Fair lending. The API accepts both of these and they demonstrably work
# (of 8,081 TX borrowers with 5+ loans, hasHispanicName=true returns 2,193).
# For a lender, prospecting on inferred ethnicity or gender is ECOA/Reg B and
# Fair Housing exposure regardless of intent, so the guard is here in the
# transport rather than in a policy document: an engineer cannot reach the
# vendor with either parameter without deleting this code. Locked by test.
_BLOCKED_PARAMS = frozenset({"hasHispanicName", "gender"})

_request_count = 0


def request_count() -> int:
    """Requests this process has sent. Process-local, so it resets on restart --
    it is a guard against a runaway loop, not a substitute for the vendor's
    own usage page."""
    return _request_count


def _base_url() -> str:
    # Read lazily: module-level config() breaks import when the env var is
    # absent, and views.py imports this module at startup.
    return config("ELEMENTIX_API_URL", default=_DEFAULT_BASE_URL).rstrip("/")


def api_key() -> str | None:
    """The configured key, or None.

    Two names are accepted because the key currently lives in .env as the
    bare lowercase `elementix=`, while ELEMENTIX_API_KEY is what a reader
    would expect. Prefer the explicit name; fall back to what is really there.
    """
    return config("ELEMENTIX_API_KEY", default=None) or config(
        "elementix", default=None
    )


def is_configured() -> bool:
    return bool(api_key())


def _headers() -> dict:
    key = api_key()
    if not key:
        raise ElementixAuthError("No Elementix API key is configured.")
    return {
        "Accept": "application/json",
        "Authorization": f"Bearer {key}",
        # Their edge returns 403 to unrecognised clients on the marketing
        # domain; the API host does not require this, but sending it costs
        # nothing and removes a class of confusing failure.
        "User-Agent": "goodloan-internal-sales-app/1.0",
    }


def _blocked_keys(payload) -> set[str]:
    """Walk nested containers. A JSON body can nest a filter object where a
    query string cannot, so a top-level key check is not enough for POST."""
    if isinstance(payload, dict):
        found = _BLOCKED_PARAMS & set(payload)
        for value in payload.values():
            found |= _blocked_keys(value)
        return found
    if isinstance(payload, (list, tuple)):
        return set().union(*(_blocked_keys(i) for i in payload)) if payload else set()
    return set()


def _reject_blocked(payload: dict, where: str) -> None:
    blocked = sorted(_blocked_keys(payload))
    if blocked:
        raise ElementixBlockedFilterError(
            "Refusing to send fair-lending-sensitive filter(s) to Elementix "
            f"({where}): {', '.join(blocked)}. Prospecting on inferred "
            "ethnicity or gender is ECOA/Reg B and Fair Housing exposure "
            "for a lender."
        )


def _send(
    sender, kwarg: str, verb: str, path: str, payload: dict | None, where: str
) -> dict:
    """One retry ladder for both verbs.

    ``sender`` is passed in rather than looked up here so the per-verb patch
    targets in the tests (``...client.requests.get`` / ``...requests.post``)
    still bind. ``where`` names the payload in the fair-lending refusal and
    ``kwarg`` picks the requests keyword (``params`` for GET, ``json`` for
    POST).

    Raises ElementixAuthError on 401/403 (never retried, body never logged --
    the vendor may echo the key back), ElementixError on anything else.
    """
    global _request_count

    payload = dict(payload or {})
    _reject_blocked(payload, where=where)

    url = f"{_base_url()}{path}"
    last_error = None

    for attempt in range(1, _MAX_RETRIES + 1):
        try:
            _request_count += 1
            resp = sender(url, headers=_headers(), timeout=_TIMEOUT, **{kwarg: payload})

            if resp.status_code in (401, 403):
                # Never retry an auth failure and never log the response body.
                raise ElementixAuthError(
                    f"Elementix rejected the API key (HTTP {resp.status_code}). "
                    "The trial may have lapsed or the key may have been rotated."
                )

            if 500 <= resp.status_code < 600:
                last_error = f"Elementix returned HTTP {resp.status_code}."
                logger.error(
                    "Elementix 5xx on %s %s, attempt %s/%s",
                    verb,
                    path,
                    attempt,
                    _MAX_RETRIES,
                )
                if attempt < _MAX_RETRIES:
                    time.sleep(2**attempt)
                    continue
                raise ElementixError(last_error)

            if 400 <= resp.status_code < 500:
                # A 4xx here is routine on /search (operator free text can be
                # malformed) and a live risk on a metered trial (429). It is
                # not a bug in this client and must not retry or crash raw.
                raise ElementixError(
                    f"Elementix rejected the request to {path} "
                    f"(HTTP {resp.status_code})."
                )

            # The path is logged; the payload is not. It may carry a name.
            body = resp.json()
            logger.info(
                "Elementix %s %s -> %s (request %s this process)",
                verb,
                path,
                resp.status_code,
                _request_count,
            )
            return body

        except (requests.Timeout, requests.ConnectionError) as exc:
            last_error = f"Could not reach Elementix: {exc}"
            logger.warning(
                "Elementix network error on %s %s, attempt %s/%s",
                verb,
                path,
                attempt,
                _MAX_RETRIES,
            )
            if attempt < _MAX_RETRIES:
                time.sleep(2**attempt)
                continue
            raise ElementixError(last_error)

        except ValueError as exc:
            # 200 with a non-JSON body. Their SPA serves an HTML shell on
            # unknown /api paths, so this means "wrong path", not "bad data".
            raise ElementixError(
                f"Elementix returned a non-JSON body for {verb} {path}: {exc}"
            )

    raise ElementixError(last_error or f"The Elementix request to {path} failed.")


def get(path: str, params: dict | None = None) -> dict:
    """GET an Elementix endpoint and return the parsed body.

    ``path`` is relative to /api/v1, e.g. "/people" or "/person/{id}/entities".
    Raises ElementixAuthError on 401/403 (never retried, body never logged --
    the vendor may echo the key back), ElementixError on anything else.
    """
    return _send(requests.get, "params", "GET", path, params, where="query")


def post(path: str, body: dict | None = None) -> dict:
    """POST an Elementix endpoint and return the parsed body.

    Exists for /search, which the vendor documents as the PII-safe variant of
    its GET twin: a person's name travels in the body rather than in a query
    string that would be logged by every proxy on the way. Same retry ladder,
    same budget counter, same never-retry-an-auth-failure rule as get().
    Raises ElementixAuthError on 401/403 (never retried, body never logged --
    the vendor may echo the key back), ElementixError on anything else.
    """
    return _send(requests.post, "json", "POST", path, body, where="body")


def get_rows(path: str, params: dict | None = None) -> tuple[list, int | None]:
    """GET a list endpoint, returning (rows, next_page).

    The envelope is confirmed: {"data": [...], "nextPage": 2 | null}.
    """
    body = get(path, params)
    if not isinstance(body, dict):
        raise ElementixError(f"Elementix returned a non-object body for {path}.")
    rows = body.get("data")
    return (rows if isinstance(rows, list) else []), body.get("nextPage")


def ping() -> dict:
    """Cheapest credential check we know works: one row of /coverage.

    Costs 1 request and 0 credits. Used by the portal page to tell "the key is
    dead" apart from "the search returned nothing".
    """
    return get("/coverage", {"page": 1, "perPage": 1})
