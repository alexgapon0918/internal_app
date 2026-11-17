"""Exception types for the DataMoon integration.

Mirrors sales_app/utils/elementix/errors.py so callers can catch one vendor's
failures without importing the other's.
"""

from __future__ import annotations


class DataMoonError(Exception):
    """Any DataMoon call that did not produce usable data."""


class DataMoonAuthError(DataMoonError):
    """The vendor rejected our API key, or we have none configured.

    DataMoon answers a bad key with 403 {"error":"Invalid API key."} (verified
    2026-09-28). Never retried, and the response body is never attached -- the
    key travels in the request body, so an echo of it is a credential leak.
    """


class DataMoonQuotaError(DataMoonError):
    """Our own daily cap is spent. Not a vendor error.

    Raised rather than returning empty on purpose: a silent skip makes a
    truncated backfill look complete, and shows a rep "no data found" for a
    client who was never actually looked up.
    """
