"""How much a client's homeowners insurance has risen since their closing.

EXSTNGIMPL-358. The companion to EXSTNGIMPL-312's property tax figure, and
deliberately a weaker claim than it: a tax increase can be read off the
county's own assessment, an insurance increase cannot be read off anything.
Almost no file carries a premium at all -- `homeowners_insurance_annual` is
set on 37 of 229,089 financial_status rows, and *no* client has two -- so
there is nothing to difference, now or retrospectively.

So this is modelled, and the model is a market trend, not the client's policy:

    increase = modelled premium today
             - modelled premium today / (state trend since the closing year)

`insurance_model.modeled_insurance` supplies the premium today. This module
supplies the trend, from NAIC's Homeowners Report for data years 2018-2023
(`data/insurance/state_ho_premium_trend.csv`), one edition per year.

Salvador signed the approach off on EXSTNGIMPL-358 on 2026-10-21, with one
condition that is not optional: **the figure must be labelled as based on
state averages for similar coverage, not on the client's own policy.**
`TREND_BASIS_NOTE` is that sentence, so every surface says the same thing.

Two things about the data shaped the band set below.

NAIC changed its amount-of-insurance bands in 2022, and the two sets are not
nested. 2018-2021 is granular at the bottom ($49,999 and under, then $25k
steps to $200k) and coarse at the top ($500,000 and over); 2022-2023 is the
reverse -- one band under $150,000, then steps up to "$1,000,000 and over".
Neither era fits inside the other, so both are rebased onto the coarsest set
they share, which is the six bands in ``BANDS``. Every one of the 3,839 native
rows falls inside exactly one of them, so nothing straddles a boundary.

The rebasing is exposure-weighted -- sum(written premium) / sum(house years),
never a mean of the averages. On the 2023 edition that identity reproduces
NAIC's own published average to within $0.55 across all 780 rows, which is
also how the extraction was checked: it regenerates
`state_ho_premium_by_coverage.csv` exactly, 780 of 780 rows.

Returns None, never zero, wherever the figure is not knowable: a closing
before 2018, a state or coverage we cannot place, a premium the model cannot
produce. "We do not know" and "it did not go up" are different sentences, and
a rep reads them to a client.
"""

import csv
import os
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional

DATA = os.path.join(
    os.path.dirname(__file__), "data", "insurance", "state_ho_premium_trend.csv"
)

#: Earliest NAIC edition on file. A closing before this has no baseline.
FIRST_YEAR = 2018
#: The edition the premium model itself prices from (insurance_model.NAIC_YEAR).
LATEST_YEAR = 2023

#: The coarsest bands the 2018-2021 and 2022-2023 editions have in common.
#: (minimum, maximum inclusive or None, label)
BANDS = (
    (0, 149_999, "under 150,000"),
    (150_000, 199_999, "150,000 to 199,999"),
    (200_000, 299_999, "200,000 to 299,999"),
    (300_000, 399_999, "300,000 to 399,999"),
    (400_000, 499_999, "400,000 to 499,999"),
    (500_000, None, "500,000 and over"),
)

#: The one band whose average is NOT comparable across the 2022 change, so no
#: trend is reported for it.
#:
#: For 2018-2021 "under 150,000" is five merged sub-bands covering everything
#: below $150k; for 2022-2023 it is NAIC's own single band. The population
#: inside it changed as home values rose, so the two averages describe
#: different houses. It shows 36.2% of its state/year pairs with premiums
#: *falling*, against 4-10% for every bounded band, and its worst readings are
#: physically implausible -- Montana -62.8%, Hawaii -53.5%. Its median ratio
#: (1.043) sits below every other band's (1.080-1.125).
#:
#: Excluding it costs almost nothing: coverage is 75% of home value, and 11 of
#: 229,064 valued files sit under $150,000 of coverage. Those 11 get None,
#: which is what the AC asks for when there is not enough data.
UNSTABLE_BANDS = frozenset({"under 150,000"})

#: Salvador's labelling condition, EXSTNGIMPL-358 2026-10-21. Read by every
#: surface that prints the figure, so they cannot word it differently.
TREND_BASIS_NOTE = (
    "Estimated from state averages for similar coverage, not from this "
    "client's own policy."
)


@dataclass(frozen=True)
class InsuranceIncrease:
    """What the rep sees, and what produced it."""

    monthly: float
    annual: float
    premium_now: float
    premium_at_closing: float
    from_year: int
    to_year: int
    state: str
    band: str
    trend_ratio: float
    basis_note: str = TREND_BASIS_NOTE

    # Direction and magnitude are separate, the same split TaxIncrease uses
    # (EXSTNGIMPL-312, review of #405). A fall must not render as
    # "Down $-25.00/mo" -- the minus sign is already the word.
    @property
    def rose(self) -> bool:
        return self.annual > 0

    @property
    def unchanged(self) -> bool:
        """The trend was flat. Real, and distinct from "we cannot say"."""
        return self.annual == 0

    @property
    def monthly_size(self) -> float:
        return abs(self.monthly)

    @property
    def annual_size(self) -> float:
        return abs(self.annual)


def band_for(coverage) -> Optional[str]:
    """The band a coverage amount sits in, or None if it cannot be placed."""
    try:
        amount = float(coverage)
    except (TypeError, ValueError):
        return None
    if amount <= 0:
        return None
    for low, high, label in BANDS:
        if amount >= low and (high is None or amount <= high):
            return label
    return None


@lru_cache(maxsize=1)
def _premiums():
    """{(state, year, band): average premium} from the NAIC editions."""
    table = {}
    with open(DATA, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            average = row.get("avg_annual_premium_usd")
            if not average:
                continue
            try:
                table[
                    (
                        row["state"].strip().upper(),
                        int(row["data_year"]),
                        row["common_band"].strip(),
                    )
                ] = float(average)
            except (TypeError, ValueError):
                continue
    return table


def premium(state, year, coverage) -> Optional[float]:
    """NAIC's average HO-3 premium for a state, year and coverage amount."""
    band = band_for(coverage)
    if band is None or not state:
        return None
    try:
        year = int(year)
    except (TypeError, ValueError):
        return None
    return _premiums().get((str(state).strip().upper()[:2], year, band))


def trend_ratio(state, coverage, from_year, to_year=LATEST_YEAR) -> Optional[float]:
    """How far premiums moved between two years, for this state and coverage.

    1.20 means premiums are 20% higher in `to_year` than in `from_year`. None
    when either end is missing, or when the earlier figure is not positive --
    a ratio against zero is not a trend.
    """
    try:
        from_year = int(from_year)
    except (TypeError, ValueError):
        return None
    if from_year < FIRST_YEAR or from_year >= to_year:
        return None
    if band_for(coverage) in UNSTABLE_BANDS:
        return None
    then = premium(state, from_year, coverage)
    now = premium(state, to_year, coverage)
    if not then or not now or then <= 0:
        return None
    return now / then


def insurance_increase(
    state, coverage, closing_year, premium_now, to_year=LATEST_YEAR
) -> Optional[InsuranceIncrease]:
    """The estimated rise in this client's premium since their closing.

    `premium_now` is the client's modelled premium today, from
    `insurance_model.modeled_insurance(...).annual`. The trend carries it back
    to the closing year; the difference is what the rep sees.

    None whenever the figure is not knowable -- the AC's "degrades gracefully"
    -- rather than a zero a rep would read as "it has not gone up".
    """
    ratio = trend_ratio(state, coverage, closing_year, to_year)
    if ratio is None:
        return None
    try:
        now = float(premium_now)
    except (TypeError, ValueError):
        return None
    if now <= 0:
        return None
    then = now / ratio
    annual = now - then
    return InsuranceIncrease(
        monthly=round(annual / 12, 2),
        annual=round(annual, 2),
        premium_now=round(now, 2),
        premium_at_closing=round(then, 2),
        from_year=int(closing_year),
        to_year=int(to_year),
        state=str(state).strip().upper()[:2],
        band=band_for(coverage),
        trend_ratio=round(ratio, 4),
    )
