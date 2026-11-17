"""
HUD CHUMS county loan limits for portal client badges (EXSTNGIMPL-261, EXSTNGIMPL-264).

Fetches fixed-width FHA forward and GSE (Fannie/Freddie) limits from HUD CHUMS and
maps clients via state + county FIPS (county resolved from ZIP using Census data).
"""

from __future__ import annotations

import csv
import io
import logging
import re
from dataclasses import dataclass
from datetime import date
from typing import Callable, Iterable, Optional

import requests
from django.conf import settings
from django.core.cache import cache

from sales_app.client_types import LEVEL_CONVENTIONAL, LEVEL_FHA
from sales_app.models import FinancialStatus, Users

logger = logging.getLogger(__name__)


class HudChumsParseError(ValueError):
    """Raised when a HUD CHUMS limits file fails layout or sanity validation."""


@dataclass(frozen=True)
class HudChumsFileLayout:
    """
    HUD CHUMS fixed-width county limit record layout.

    Documented at https://apps.hud.gov/pub/chums/file_layouts.html (Limits2010).
    FHA forward and GSE files share these positions for county rows.
    """

    layout_version: str
    min_line_length: int
    one_unit_limit: slice
    state: slice
    county_fips: slice


# 1-based HUD doc positions → 0-based Python slices.
CHUMS_LIMITS2010_LAYOUT = HudChumsFileLayout(
    layout_version="Limits2010",
    min_line_length=106,
    one_unit_limit=slice(73, 80),  # pos 074–080: limit for 1 living unit
    state=slice(101, 103),  # pos 102–103: state abbreviation
    county_fips=slice(103, 106),  # pos 104–106: county FIPS
)

# Post-2020 conforming/FHA county limits stay within this band; rejects shifted parses.
MIN_PLAUSIBLE_LOAN_LIMIT = 50_000
MAX_PLAUSIBLE_LOAN_LIMIT = 3_500_000

# US has ~3,200 county equivalents; well below this implies a layout/parse failure.
MIN_EXPECTED_COUNTY_ROWS = 2_500

# Sample-line probe: at least this fraction must look like valid county rows.
MIN_LAYOUT_PROBE_HIT_RATE = 0.05
MIN_LAYOUT_PROBE_HITS = 10
LAYOUT_PROBE_SAMPLE_SIZE = 200

_STATE_ABBREV_RE = re.compile(r"^[A-Z]{2}$")
_COUNTY_FIPS_RE = re.compile(r"^\d{3}$")

STATE_FIPS_TO_ABBREV: dict[str, str] = {
    "01": "AL",
    "02": "AK",
    "04": "AZ",
    "05": "AR",
    "06": "CA",
    "08": "CO",
    "09": "CT",
    "10": "DE",
    "11": "DC",
    "12": "FL",
    "13": "GA",
    "15": "HI",
    "16": "ID",
    "17": "IL",
    "18": "IN",
    "19": "IA",
    "20": "KS",
    "21": "KY",
    "22": "LA",
    "23": "ME",
    "24": "MD",
    "25": "MA",
    "26": "MI",
    "27": "MN",
    "28": "MS",
    "29": "MO",
    "30": "MT",
    "31": "NE",
    "32": "NV",
    "33": "NH",
    "34": "NJ",
    "35": "NM",
    "36": "NY",
    "37": "NC",
    "38": "ND",
    "39": "OH",
    "40": "OK",
    "41": "OR",
    "42": "PA",
    "44": "RI",
    "45": "SC",
    "46": "SD",
    "47": "TN",
    "48": "TX",
    "49": "UT",
    "50": "VT",
    "51": "VA",
    "53": "WA",
    "54": "WV",
    "55": "WI",
    "56": "WY",
    "60": "AS",
    "66": "GU",
    "69": "MP",
    "72": "PR",
    "78": "VI",
}

STATE_ABBREV_TO_FIPS: dict[str, str] = {
    abbrev: fips for fips, abbrev in STATE_FIPS_TO_ABBREV.items()
}

VALID_STATE_ABBREVS = frozenset(STATE_FIPS_TO_ABBREV.values())

CACHE_KEY_ZCTA_COUNTY = "zcta_county_fips_by_zip_state"


@dataclass(frozen=True)
class HudChumsLimitsConfig:
    """Config for a HUD CHUMS county loan-limit file (FHA forward or GSE)."""

    cache_key_prefix: str
    settings_url_attr: str
    default_url: Callable[[], str]

    def cache_key(self) -> str:
        return f"{self.cache_key_prefix}_{date.today().year}"

    def limits_url(self) -> str:
        return getattr(settings, self.settings_url_attr, self.default_url())


FHA_LIMITS_CONFIG = HudChumsLimitsConfig(
    cache_key_prefix="hud_fha_forward_limits_index",
    settings_url_attr="HUD_FHA_FORWARD_LIMITS_URL",
    default_url=lambda: (
        f"https://apps.hud.gov/pub/chums/cy{date.today().year}-forward-limits.txt"
    ),
)

GSE_LIMITS_CONFIG = HudChumsLimitsConfig(
    cache_key_prefix="hud_gse_limits_index",
    settings_url_attr="HUD_GSE_LIMITS_URL",
    default_url=lambda: (
        f"https://apps.hud.gov/pub/chums/cy{date.today().year}-gse-limits.txt"
    ),
)


def default_hud_fha_forward_limits_url() -> str:
    return FHA_LIMITS_CONFIG.default_url()


def default_hud_gse_limits_url() -> str:
    return GSE_LIMITS_CONFIG.default_url()


def _limits_cache_key(config: HudChumsLimitsConfig) -> str:
    return config.cache_key()


def is_valid_state_abbrev(state: str) -> bool:
    return bool(_STATE_ABBREV_RE.match(state) and state in VALID_STATE_ABBREVS)


def is_valid_county_fips(county_fips: str) -> bool:
    return bool(_COUNTY_FIPS_RE.match(county_fips))


def is_plausible_loan_limit(limit: int) -> bool:
    return MIN_PLAUSIBLE_LOAN_LIMIT <= limit <= MAX_PLAUSIBLE_LOAN_LIMIT


def _line_matches_layout(line: str, layout: HudChumsFileLayout) -> bool:
    """Return True when fixed-width fields at `layout` positions look like a county row."""
    if len(line) < layout.min_line_length:
        return False
    state = line[layout.state].strip().upper()
    county_fips = line[layout.county_fips].strip()
    limit_str = line[layout.one_unit_limit].strip()
    if not is_valid_state_abbrev(state) or not is_valid_county_fips(county_fips):
        return False
    if not limit_str.isdigit():
        return False
    return is_plausible_loan_limit(int(limit_str))


def probe_hud_chums_layout(
    text: str,
    layout: HudChumsFileLayout = CHUMS_LIMITS2010_LAYOUT,
) -> bool:
    """
    Detect whether `text` matches the expected HUD CHUMS fixed-width layout.

    Samples non-empty lines and checks that a reasonable share contain valid
    state / county FIPS / 1-unit limit values at the documented positions.
    """
    candidates = [
        line.rstrip("\r\n")
        for line in text.splitlines()
        if line.strip() and len(line.rstrip("\r\n")) >= layout.min_line_length
    ]
    if len(candidates) < MIN_LAYOUT_PROBE_HITS:
        return False

    sample = candidates[:LAYOUT_PROBE_SAMPLE_SIZE]
    hits = sum(1 for line in sample if _line_matches_layout(line, layout))
    required = max(MIN_LAYOUT_PROBE_HITS, int(len(sample) * MIN_LAYOUT_PROBE_HIT_RATE))
    return hits >= required


def validate_parsed_limits_index(
    index: dict[tuple[str, str], int],
    *,
    source: str,
    layout: HudChumsFileLayout = CHUMS_LIMITS2010_LAYOUT,
) -> None:
    """Raise HudChumsParseError when a parsed index looks corrupt or incomplete."""
    if len(index) < MIN_EXPECTED_COUNTY_ROWS:
        raise HudChumsParseError(
            f"{source}: expected at least {MIN_EXPECTED_COUNTY_ROWS} county rows "
            f"using layout {layout.layout_version}, parsed {len(index)}"
        )

    states = {state for state, _ in index}
    if len(states) < 40:
        raise HudChumsParseError(
            f"{source}: expected county rows across many states, got {len(states)} "
            f"unique state abbreviations"
        )

    for (state, county_fips), limit in index.items():
        if not is_valid_state_abbrev(state):
            raise HudChumsParseError(f"{source}: invalid state abbreviation {state!r}")
        if not is_valid_county_fips(county_fips):
            raise HudChumsParseError(f"{source}: invalid county FIPS {county_fips!r}")
        if not is_plausible_loan_limit(limit):
            raise HudChumsParseError(
                f"{source}: implausible 1-unit limit {limit} for {state}/{county_fips}"
            )


def parse_hud_limit_line(
    line: str,
    config: HudChumsLimitsConfig | None = None,
    layout: HudChumsFileLayout = CHUMS_LIMITS2010_LAYOUT,
) -> tuple[str, str, int] | None:
    """Parse one HUD CHUMS fixed-width county loan-limit record."""
    if not _line_matches_layout(line, layout):
        return None

    state = line[layout.state].strip().upper()
    county_fips = line[layout.county_fips].strip()
    limit = int(line[layout.one_unit_limit].strip())
    return state, county_fips, limit


def parse_hud_limits_file(
    text: str,
    config: HudChumsLimitsConfig | None = None,
    *,
    layout: HudChumsFileLayout = CHUMS_LIMITS2010_LAYOUT,
    source: str = "HUD CHUMS limits file",
    validate: bool = True,
) -> dict[tuple[str, str], int]:
    """Build {(state_abbrev, county_fips): one_unit_limit} from a HUD file body."""
    if validate and not probe_hud_chums_layout(text, layout):
        raise HudChumsParseError(
            f"{source}: file does not match expected HUD CHUMS layout "
            f"{layout.layout_version}; column positions may have changed"
        )

    index: dict[tuple[str, str], int] = {}
    for line in text.splitlines():
        parsed = parse_hud_limit_line(line, config=config, layout=layout)
        if not parsed:
            continue
        state, county_fips, limit = parsed
        index[(state, county_fips)] = limit

    if validate:
        validate_parsed_limits_index(index, source=source, layout=layout)
    return index


def parse_zcta_county_file(text: str) -> dict[tuple[str, str], str]:
    """
    Build {(zip5, state_abbrev): county_fips} from Census ZCTA-county CSV.

    When a ZIP spans multiple counties in a state, keep the county with the
    highest population allocation (ZPOPPCT).
    """
    best: dict[tuple[str, str], tuple[float, str]] = {}
    reader = csv.DictReader(io.StringIO(text))
    for row in reader:
        zip_code = (row.get("ZCTA5") or "").strip()
        state_fips = (row.get("STATE") or "").strip()
        county_fips = (row.get("COUNTY") or "").strip()
        if not zip_code or not state_fips or not county_fips:
            continue
        state_abbrev = STATE_FIPS_TO_ABBREV.get(state_fips)
        if not state_abbrev:
            continue
        try:
            pop_pct = float(row.get("ZPOPPCT") or 0)
        except ValueError:
            pop_pct = 0.0
        key = (zip_code, state_abbrev)
        current = best.get(key)
        if current is None or pop_pct > current[0]:
            best[key] = (pop_pct, county_fips.zfill(3))
    return {key: county for key, (_, county) in best.items()}


def _fetch_text(url: str) -> str:
    response = requests.get(url, timeout=(10, 120))
    response.raise_for_status()
    return response.text


def _get_limits_index(config: HudChumsLimitsConfig) -> dict[tuple[str, str], int] | None:
    cache_key = _limits_cache_key(config)
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    url = config.limits_url()
    try:
        index = parse_hud_limits_file(
            _fetch_text(url),
            config=config,
            source=url,
        )
    except HudChumsParseError:
        logger.exception("HUD CHUMS limits file failed validation: %s", url)
        return None
    except Exception:
        logger.exception("Failed to fetch HUD CHUMS limits from %s", url)
        return None
    if not index:
        logger.error("HUD CHUMS limits file at %s parsed to empty index", url)
        return None

    timeout = getattr(settings, "HUD_LOAN_LIMITS_CACHE_TIMEOUT", None)
    if timeout is None:
        timeout = getattr(settings, "HUD_FHA_LIMITS_CACHE_TIMEOUT", 604800)
    cache.set(cache_key, index, timeout=timeout)
    return index


def get_fha_limits_index() -> dict[tuple[str, str], int] | None:
    return _get_limits_index(FHA_LIMITS_CONFIG)


def get_gse_limits_index() -> dict[tuple[str, str], int] | None:
    return _get_limits_index(GSE_LIMITS_CONFIG)


def get_zcta_county_map() -> dict[tuple[str, str], str] | None:
    cached = cache.get(CACHE_KEY_ZCTA_COUNTY)
    if cached is not None:
        return cached
    url = getattr(
        settings,
        "ZCTA_COUNTY_URL",
        "https://www2.census.gov/geo/docs/maps-data/data/rel/zcta_county_rel_10.txt",
    )
    try:
        mapping = parse_zcta_county_file(_fetch_text(url))
    except Exception:
        logger.exception("Failed to fetch ZCTA-county crosswalk from %s", url)
        return None
    if not mapping:
        logger.error("ZCTA-county crosswalk at %s parsed to empty map", url)
        return None
    timeout = getattr(settings, "HUD_LOAN_LIMITS_CACHE_TIMEOUT", None)
    if timeout is None:
        timeout = getattr(settings, "HUD_FHA_LIMITS_CACHE_TIMEOUT", 604800)
    cache.set(CACHE_KEY_ZCTA_COUNTY, mapping, timeout=timeout)
    return mapping


def normalize_zip_code(zip_code: Optional[str]) -> str:
    """ZIP5 for county lookup when the value already has ≥5 digits.

    Does **not** blind zero-pad truncated 1–4 digit values — that invents a
    ZIP without state/ZCTA validation (EXSTNGIMPL-323). Callers with state
    and a ZCTA map should use ``resolve_padded_zip`` (see
    ``lookup_county_loan_limit``). ZIP+4 keeps the first five digits.
    """
    from sales_app.utils.zip_code import zip_digits

    digits = zip_digits(zip_code)
    if len(digits) >= 5:
        return digits[:5]
    return ""


def lookup_county_loan_limit(
    state: Optional[str],
    zip_code: Optional[str],
    *,
    limits_index: dict[tuple[str, str], int] | None,
    zcta_map: dict[tuple[str, str], str] | None,
) -> int | None:
    """Return the HUD 1-unit county loan limit for a state + ZIP, or None."""
    from sales_app.utils.zip_code import resolve_padded_zip

    state_abbrev = (state or "").strip().upper()
    if not state_abbrev or not limits_index or not zcta_map:
        return None

    zip5 = normalize_zip_code(zip_code)
    if not zip5:
        # Legacy truncated rows: pad only when (candidate, state) is in ZCTA.
        zip5 = resolve_padded_zip(zip_code, state_abbrev, zcta_map) or ""
    if not zip5:
        return None

    county_fips = zcta_map.get((zip5, state_abbrev))
    if not county_fips:
        return None
    return limits_index.get((state_abbrev, county_fips))


def lookup_fha_loan_limit(
    state: Optional[str],
    zip_code: Optional[str],
    *,
    limits_index: dict[tuple[str, str], int] | None = None,
    zcta_map: dict[tuple[str, str], str] | None = None,
) -> int | None:
    if limits_index is None:
        limits_index = get_fha_limits_index()
    if zcta_map is None:
        zcta_map = get_zcta_county_map()
    return lookup_county_loan_limit(
        state, zip_code, limits_index=limits_index, zcta_map=zcta_map
    )


def lookup_conventional_loan_limit(
    state: Optional[str],
    zip_code: Optional[str],
    *,
    limits_index: dict[tuple[str, str], int] | None = None,
    zcta_map: dict[tuple[str, str], str] | None = None,
) -> int | None:
    if limits_index is None:
        limits_index = get_gse_limits_index()
    if zcta_map is None:
        zcta_map = get_zcta_county_map()
    return lookup_county_loan_limit(
        state, zip_code, limits_index=limits_index, zcta_map=zcta_map
    )


def latest_levels_for_users(user_ids: Iterable[int]) -> dict[int, int]:
    from django.db.models import F, OuterRef, Subquery

    user_ids = list(user_ids)
    if not user_ids:
        return {}
    latest_fs_id = Subquery(
        FinancialStatus.objects.filter(user_id=OuterRef("user_id"))
        .order_by("-created_at", "-financial_status_id")
        .values("financial_status_id")[:1]
    )
    rows = (
        FinancialStatus.objects.annotate(_latest_id=latest_fs_id)
        .filter(financial_status_id=F("_latest_id"), user_id__in=user_ids)
        .values_list("user_id", "level")
    )
    return dict(rows)


def attach_loan_limit_badges_to_users(users: Iterable[Users]) -> None:
    """Set FHA and Conventional loan-limit badges for eligible clients on a page."""
    users = list(users)
    if not users:
        return

    for user in users:
        user.fha_loan_limit = None
        user.conventional_loan_limit = None

    levels = latest_levels_for_users(u.user_id for u in users)
    fha_users = [u for u in users if levels.get(u.user_id) == LEVEL_FHA]
    conventional_users = [u for u in users if levels.get(u.user_id) == LEVEL_CONVENTIONAL]
    if not fha_users and not conventional_users:
        return

    zcta_map = get_zcta_county_map()
    if not zcta_map:
        return

    fha_index = get_fha_limits_index() if fha_users else None
    gse_index = get_gse_limits_index() if (fha_users or conventional_users) else None

    if fha_users and fha_index:
        for user in fha_users:
            user.fha_loan_limit = lookup_county_loan_limit(
                user.state,
                user.zip_code,
                limits_index=fha_index,
                zcta_map=zcta_map,
            )

    # FHA clients are also eligible for Conventional; Conventional-only clients get GSE limit.
    gse_users = fha_users + conventional_users
    if gse_users and gse_index:
        for user in gse_users:
            user.conventional_loan_limit = lookup_county_loan_limit(
                user.state,
                user.zip_code,
                limits_index=gse_index,
                zcta_map=zcta_map,
            )


def attach_fha_loan_limits_to_users(users: Iterable[Users]) -> None:
    """Backward-compatible wrapper; attaches FHA and Conventional badges."""
    attach_loan_limit_badges_to_users(users)
