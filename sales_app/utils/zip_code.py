"""ZIP codes as fixed-width digit strings (EXSTNGIMPL-323).

Leading zeros must survive ingest and display. Numeric coercion turns
\"01720\" into 1720 / \"1720\" and breaks Northeast + PR clients.
"""

from __future__ import annotations

import math
import re
from decimal import Decimal
from typing import Any, Optional

ZIP5_RE = re.compile(r"^\d{5}$")
# Spreadsheet / JSON dumps of a numeric ZIP: 1720.0, 601.00. Scraping every
# digit from those strings yields 17200 / 60100 — real ZIPs in other states.
_NUMERIC_DUMP_RE = re.compile(r"^[+-]?\d+\.0+$")


class InvalidZipCode(ValueError):
    """Raised when a non-blank ZIP cannot be stored as exactly 5 digits."""


def zip_digits(value: Any) -> str:
    """Digit characters of a ZIP, without inventing or stealing extra zeros.

    ``int`` 1720 stays ``\"1720\"``. ``float`` / ``Decimal`` 1720.0 is the
    same truncated integer — **not** ``\"17200\"``, which is what you get if
    you take digits from ``str(1720.0)``.
    """
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, int):
        if value < 0:
            return ""
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value) or value < 0 or value != int(value):
            return ""
        return str(int(value))
    if isinstance(value, Decimal):
        if not value.is_finite() or value < 0 or value != value.to_integral_value():
            return ""
        return str(int(value))

    text = str(value).strip()
    if not text:
        return ""
    if _NUMERIC_DUMP_RE.match(text):
        text = text.split(".", 1)[0]
    return "".join(ch for ch in text if ch.isdigit())


def format_zip_code(value: Any) -> str:
    """Pad / shape a ZIP for UI, exports, PDFs, and lookups.

    Display-only. Never use this as a write path — left-padding a truncated
    value without city/state is a guess (see ``resolve_padded_zip``).

    - 1–4 digits → left-zero-padded to 5 (repairs truncated *display*)
    - 5 digits → unchanged
    - 9+ digits → ZIP+4 as ``#####-####``
    - blank / non-digit → \"\"
    """
    digits = zip_digits(value)
    if not digits:
        return ""
    if len(digits) >= 9:
        return f"{digits[:5]}-{digits[5:9]}"
    if len(digits) > 5:
        return digits[:5]
    if len(digits) < 5:
        return digits.zfill(5)
    return digits


def parse_zip_for_storage(value: Any) -> Optional[str]:
    """Return a 5-digit string for persistence, or None if blank.

    Does **not** silently zero-pad truncated values on write — that would
    guess the wrong ZIP. Callers must supply a full 5-digit code (or ZIP+4,
    from which the first 5 digits are kept). Raises InvalidZipCode otherwise.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None

    digits = zip_digits(value)
    if len(digits) >= 5:
        zip5 = digits[:5]
        if ZIP5_RE.match(zip5):
            return zip5
    raise InvalidZipCode("ZIP code must be exactly 5 digits")


def is_truncated_zip(value: Any) -> bool:
    """True when value has 1–4 digit characters (leading zeros already lost)."""
    n = len(zip_digits(value))
    return 1 <= n <= 4


def zip_dedup_keys(value: Any) -> list[str]:
    """Stored ZIP strings that should collide with ``value`` for client dedup.

    ``idx_users_dedup_name_addr_zip`` compares raw ``zip_code`` text. Until
    truncated rows are backfilled, ``01720`` (new ingest) and ``1720``
    (legacy) are different keys for the same client. Include every unpadded
    width of a 5-digit ZIP, and the left-padded form of a truncated one.
    Do **not** right-pad (``1720`` → ``17200``); that is a different ZIP.
    """
    digits = zip_digits(value)
    if not digits:
        return []
    keys = {digits}
    stripped = digits.lstrip("0") or "0"
    keys.add(stripped)
    if len(digits) == 5:
        for width in range(len(stripped), 5):
            keys.add(stripped.zfill(width))
        keys.add(digits)
    else:
        keys.add(digits.zfill(5))
        for width in range(len(stripped), 5):
            keys.add(stripped.zfill(width))
    return sorted(keys)


def resolve_padded_zip(
    value: Any,
    state: Optional[str],
    zcta_map: dict[tuple[str, str], str] | None,
) -> Optional[str]:
    """Propose a 5-digit repair only if (padded ZIP, state) exists in ZCTA.

    Blind zfill is ambiguous; Census ZCTA×state is the validation available
    in this app (city names are not in that file).
    """
    digits = zip_digits(value)
    if not digits or len(digits) >= 5:
        return None
    state_abbrev = (state or "").strip().upper()
    if not state_abbrev or not zcta_map:
        return None
    candidate = digits.zfill(5)
    if (candidate, state_abbrev) in zcta_map:
        return candidate
    return None
