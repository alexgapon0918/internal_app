"""Modeled homeowners insurance, for files with no premium on record.

Almost no file carries a premium: homeowners_insurance_annual is set on 24 of
1,489 title-pulled clients. Until now a blank premium priced at a flat $125 a
month everywhere, a Wisconsin premium in Florida, and the pages showed $0.00
while the quote used the $125.

The model, in three steps:

1. Dwelling coverage. The assessor's improvement value from the title record
   (taxInfo.marketImprovementValue) when there is one; otherwise 75% of the
   home value, the land being the rest.
2. Base premium. The NAIC's 2023 average HO-3 written premium for the state
   and that coverage band (Dwelling Fire, Homeowners Owner-Occupied ... Report:
   Data for 2023, Table 4; data/insurance/state_ho_premium_by_coverage.csv).
   Premiums rise with coverage, so each state's bands are made non-decreasing
   first (weighted isotonic fit; thin cells such as Florida's $225-275k dip).
3. Calibration. NAIC's 2023 figures run below what clients actually pay now.
   The factor is what the escrow in real mortgage payments says: on 408 clients
   whose rate was known without the insurance model (a title rate, the 2.25% VA
   IRRRL anchor, or an agreeing bureau rate), payment - P&I - county tax - MIP
   is the insurance actually escrowed. Its median over NAIC is 1.80 nationally;
   each state's own median is shrunk toward that by 10 pseudo-clients
   (scripts/rate_isolation, 2026-10 exports). The same fit put the county tax
   bill's weight at 1.03, so the tax side checks out.

Returns None when the state or home value is unknown; callers then fall back
to the flat default.
"""

import csv
import math
import os
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional

DATA = os.path.join(os.path.dirname(__file__), "data", "insurance", "state_ho_premium_by_coverage.csv")
NAIC_YEAR = 2023
LAND_SHARE = 0.25

# implied escrowed insurance / NAIC 2023, calibrated 2026-10 (see module doc).
NATIONAL_FACTOR = 1.8005
STATE_FACTORS = {
    "AL": 1.745, "AZ": 2.121, "CA": 1.221, "CO": 2.034, "DC": 1.696, "DE": 1.925,
    "FL": 1.612, "GA": 1.831, "ID": 1.953, "IL": 2.194, "IN": 1.858, "LA": 1.718,
    "MD": 1.715, "MI": 2.000, "MN": 2.016, "NC": 1.690, "NJ": 2.744, "OH": 2.010,
    "OR": 2.554, "PA": 2.326, "SC": 1.898, "TN": 1.961, "VA": 1.631, "WA": 1.963,
}


@dataclass(frozen=True)
class ModeledInsurance:
    annual: float
    state: str
    coverage: float
    coverage_basis: str      # "title improvement value" | "75% of home value"
    naic_premium: float
    factor: float
    factor_basis: str        # "state" | "national"

    @property
    def monthly(self):
        return self.annual / 12


@lru_cache(maxsize=1)
def _bands():
    """state -> [(low, high, premium)], each state's premiums non-decreasing."""
    raw, weight = {}, {}
    with open(DATA, newline="") as fh:
        for row in csv.DictReader(fh):
            if row.get("policy_form") != "HO-3":
                continue
            lo = float(row["range_min_usd"])
            hi = float(row["range_max_usd"]) if row["range_max_usd"] else math.inf
            raw.setdefault(row["state"], []).append((lo, hi, float(row["avg_annual_premium_usd"])))
            weight.setdefault(row["state"], []).append(float(row["house_years"] or 1))
    out = {}
    for state, bands in raw.items():
        order = sorted(range(len(bands)), key=lambda i: bands[i][0])
        bands = [bands[i] for i in order]
        weights = [weight[state][i] for i in order]
        blocks = []                    # pool adjacent violators: [value, weight, count]
        for (_, _, p), w in zip(bands, weights):
            blocks.append([p, w, 1])
            while len(blocks) > 1 and blocks[-2][0] > blocks[-1][0]:
                v2, w2, n2 = blocks.pop()
                v1, w1, n1 = blocks.pop()
                blocks.append([(v1 * w1 + v2 * w2) / (w1 + w2), w1 + w2, n1 + n2])
        fitted = [v for v, _, n in blocks for _ in range(n)]
        out[state] = [(lo, hi, v) for (lo, hi, _), v in zip(bands, fitted)]
    return out


def naic_premium(state: str, coverage: float) -> Optional[float]:
    bands = _bands().get((state or "").upper()) or _bands().get("US")
    if not bands or not coverage or coverage <= 0:
        return None
    for lo, hi, p in bands:
        if lo <= coverage <= hi:
            return p
    return bands[-1][2]


def modeled_insurance(state, home_value, improvement_value=None) -> Optional[ModeledInsurance]:
    """The modeled annual premium for a home, or None when it can't be modeled."""
    state = (str(state or "").strip().upper())[:2]
    try:
        improvement = float(improvement_value or 0)
        value = float(home_value or 0)
    except (TypeError, ValueError):
        return None
    if improvement > 0:
        coverage, basis = improvement, "title improvement value"
    elif value > 0:
        coverage, basis = value * (1 - LAND_SHARE), "75% of home value"
    else:
        return None
    if state not in _bands():
        return None
    base = naic_premium(state, coverage)
    if not base:
        return None
    factor = STATE_FACTORS.get(state, NATIONAL_FACTOR)
    return ModeledInsurance(
        annual=round(base * factor, 2), state=state, coverage=coverage, coverage_basis=basis,
        naic_premium=base, factor=factor, factor_basis="state" if state in STATE_FACTORS else "national",
    )
