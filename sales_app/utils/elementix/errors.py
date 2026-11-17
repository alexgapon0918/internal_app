"""Exception types for the Elementix integration.

Mirrors sales_app/utils/prefi/errors.py so callers can catch one vendor's
failures without importing the other's.
"""

from __future__ import annotations


class ElementixError(Exception):
    """Any Elementix call that did not produce usable data."""


class ElementixAuthError(ElementixError):
    """The vendor rejected our API key (401/403).

    Split out because it is never retried and never surfaced to a user with
    the response body attached -- see client.py.
    """


class ElementixBlockedFilterError(ElementixError):
    """A caller passed a filter we refuse to send. See client._BLOCKED_PARAMS.

    Not a vendor error: we raise this before the request leaves the process.
    """
