"""Category aggregation, the plug detector and the mismatch test (EXSTNGIMPL-204).

Pure functions over already-loaded rows, so every rule here is unit-testable
against a hand-computed fixture.
"""

from __future__ import annotations

from dataclasses import dataclass, field as dc_field
from datetime import date
from typing import Iterable

from . import config
from .pipeline_side import sum_cols, to_float

UNMAPPABLE = "UNMAPPABLE"
UNPOPULATED = "PIPELINE_COLUMN_UNPOPULATED"
PLUGGED = "INSTALLMENT_PLUG"
APPROX_AUTO = "APPROX_AUTO_PAYMENT"
MULTI_PULL = "MULTI_PULL_DATE"
HAS_EXCLUDED = "HAS_EXCLUDED_ROWS"
NO_PIPELINE_VALUE = "NO_PIPELINE_VALUE"
NO_SOFTPULL_VALUE = "NO_SOFTPULL_VALUE"

# Flags that mean "there is no pipeline figure here to judge". A record carrying
# one is reported as a coverage gap and kept out of every mismatch rate: the
# pipeline did not get this wrong, it never had an input.
NOT_SCORABLE = (UNMAPPABLE, UNPOPULATED)


def aggregate_soft_pull(entries: Iterable[dict]) -> dict[str, dict[str, float | None]]:
    """Sum soft-pull entries per category -> {category: {balance, payment}}.

    Balance and payment are summed independently, and a category keeps None for
    whichever side has no values at all. SoftPullEntry explicitly permits a NULL
    balance with a known payment ("nullable if only payment is known"), so a
    missing balance must not be read as a zero balance -- the client would look
    debt-free in a category where a payment is being made.

    Every row counts, including flag_for_including=false. That flag is a
    downstream decision about whether to COUNT a debt in the offer, not a claim
    about what the bureau reported, and this comparison is about what was
    reported. The excluded count is carried on the record instead.
    """
    out: dict[str, dict[str, float | None]] = {}
    for entry in entries:
        bucket = out.setdefault(
            entry["category"], {"balance": None, "payment": None, "rows": 0}
        )
        bucket["rows"] += 1
        for side, key in (("balance", "balance_amount"), ("payment", "payment_amount")):
            value = entry.get(key)
            if value is None:
                continue
            bucket[side] = value if bucket[side] is None else bucket[side] + value
    return out


def pipeline_values(
    row: dict, category: str, unpopulated: frozenset[str] = frozenset()
) -> tuple[float | None, float | None, list[str], list[str]]:
    """The pipeline's (balance, payment) for one category.

    Returns (balance, payment, balance_flags, payment_flags). The two sides are
    flagged separately because they fail separately: in the archived batches the
    auto BALANCE column is blank while the auto PAYMENT columns are zero, and
    installment is the other way round -- a real balance with no payment column.
    A single shared flag list would smear one side's gap across the other.

    A value read from an unpopulated column is discarded rather than returned as
    0. Returning the 0 would score a client's real $450 car payment against it
    and call the pipeline wrong by $450, when in truth the pipeline was never
    given auto data at all.
    """
    pair = config.FIELD_MAP_BY_CATEGORY.get(category)
    if pair is None:
        return None, None, [UNMAPPABLE], [UNMAPPABLE]

    bal_flags: list[str] = []
    pay_flags: list[str] = []

    if pair.balance_col is None:
        balance = None
        bal_flags.append(UNMAPPABLE)
    elif pair.balance_col in unpopulated:
        balance = None
        bal_flags.append(UNPOPULATED)
    else:
        balance = to_float(row.get(pair.balance_col))

    if pair.payment_col is None:
        payment = None
        pay_flags.append(UNMAPPABLE)
    else:
        payment_cols = (pair.payment_col, *pair.payment_cols_extra)
        if all(c in unpopulated for c in payment_cols):
            payment = None
            pay_flags.append(UNPOPULATED)
        else:
            payment = sum_cols(row, payment_cols)
            if pair.payment_cols_extra:
                pay_flags.append(APPROX_AUTO)
    return balance, payment, bal_flags, pay_flags


def detect_installment_plug(out_row: dict, all26: float | None) -> bool:
    """True when the installment payment is the ALL26 residual, not a real figure.

    calc/financial_module.py:71-76 assigns ALL26 minus the component payments to
    'Installment Total Monthly Payment', but only when that field is 0 and
    installment-minus-student debt is positive. Rather than re-implement that
    branching, this detects the plug from its arithmetic signature: the emitted
    installment payment equals the residual to within a cent.

    Detecting the result instead of re-deriving the condition means the detector
    cannot drift out of step with the pipeline's own guards -- and it is
    checkable against a fixture by hand.
    """
    if all26 is None:
        return False
    emitted = to_float(out_row.get(config.PLUG_TARGET_COL))
    if emitted is None or emitted <= 0:
        return False
    components = sum_cols(out_row, config.PLUG_COMPONENT_COLS) or 0.0
    residual = all26 - components
    if residual <= 0:
        return False
    return abs(emitted - residual) <= 0.01


def is_mismatch(soft: float | None, pipe: float | None, side: str) -> bool | None:
    """Both-sided tolerance test. None when either side has no figure to compare.

    A value must miss by BOTH the dollar floor and the relative share to count
    as a mismatch, so cent-level noise on a $400k mortgage and a $3 gap on a $40
    payment both read as agreement.

    The relative share is taken against the soft-pull figure, which is the
    reference being measured against. When that reference is 0 the ratio is
    undefined, so the dollar floor alone decides -- otherwise a pipeline figure
    of $900 against a reported $0 would divide by zero or, worse, be scored a
    match.
    """
    if soft is None or pipe is None:
        return None
    abs_tol = config.BALANCE_ABS_TOL if side == "balance" else config.PAYMENT_ABS_TOL
    rel_tol = config.BALANCE_REL_TOL if side == "balance" else config.PAYMENT_REL_TOL
    delta = abs(pipe - soft)
    if delta <= abs_tol:
        return False
    if soft == 0:
        return True
    return (delta / abs(soft)) > rel_tol


@dataclass
class Record:
    """One comparison: a client, a category, a side (balance or payment)."""

    user_id: int
    batch: str
    stratum: str
    pull_date: date
    batch_date: date
    category: str
    side: str
    soft_value: float | None
    rerun_value: float | None
    frozen_value: float | None
    flags: list[str] = dc_field(default_factory=list)
    soft_rows: int = 0

    @property
    def skew_days(self) -> int:
        """Days between the bureau file and the soft pull. Signed, pull minus batch."""
        return (self.pull_date - self.batch_date).days

    @property
    def near_in_time(self) -> bool:
        return abs(self.skew_days) <= config.NEAR_IN_TIME_DAYS

    @property
    def delta(self) -> float | None:
        """Re-run minus soft pull. Positive = the pipeline overstates."""
        if self.rerun_value is None or self.soft_value is None:
            return None
        return self.rerun_value - self.soft_value

    @property
    def delta_pct(self) -> float | None:
        if self.delta is None or not self.soft_value:
            return None
        return self.delta / abs(self.soft_value)

    @property
    def mismatch(self) -> bool | None:
        return is_mismatch(self.soft_value, self.rerun_value, self.side)

    @property
    def comparable(self) -> bool:
        """Scorable: both sides have a figure AND the pipeline actually had an input."""
        if self.mismatch is None:
            return False
        return not any(flag in self.flags for flag in NOT_SCORABLE)

    @property
    def coverage_gap(self) -> bool:
        """The soft pull reported a figure and the pipeline has none at all.

        Distinct from a mismatch: this is not our arithmetic being wrong, it is
        our arithmetic being blind. Reported as its own count.
        """
        return self.soft_value is not None and any(
            flag in self.flags for flag in NOT_SCORABLE
        )

    @property
    def frozen_matches_rerun(self) -> bool | None:
        """Drift control: did today's code reproduce June's figure?

        Compared at a cent, not at the report thresholds -- the question is
        whether the calculator changed, and a $40 drift that hides under a $50
        tolerance is still a change.
        """
        if self.frozen_value is None or self.rerun_value is None:
            return None
        return abs(self.frozen_value - self.rerun_value) <= 0.01


def build_records(
    user,
    batch_name: str,
    batch_date: date,
    rerun_row: dict | None,
    frozen_row: dict | None,
    all26: float | None,
    unpopulated: frozenset[str] = frozenset(),
) -> list[Record]:
    """Every comparison record for one client in one batch.

    Covers each soft-pull category the client actually has, plus the two
    rollups. Categories the client has no soft-pull rows for are skipped: the
    pipeline having a figure where the bureau reported nothing is not a
    disagreement about a number, it is an absence, and scoring it as a mismatch
    would manufacture defects.
    """
    records: list[Record] = []
    aggregated = aggregate_soft_pull(user.entries)
    base_flags: list[str] = []
    if len(user.pull_dates) > 1:
        base_flags.append(MULTI_PULL)
    if user.excluded_rows:
        base_flags.append(HAS_EXCLUDED)
    plugged = (
        detect_installment_plug(rerun_row, all26) if rerun_row is not None else False
    )

    def add(category: str, side: str, soft, rerun, frozen, flags: list[str], rows: int) -> None:
        combined = list(base_flags) + flags
        if soft is None:
            combined.append(NO_SOFTPULL_VALUE)
        if rerun is None:
            combined.append(NO_PIPELINE_VALUE)
        records.append(
            Record(
                user_id=user.user_id,
                batch=batch_name,
                stratum=user.stratum,
                pull_date=user.last_pull,
                batch_date=batch_date,
                category=category,
                side=side,
                soft_value=soft,
                rerun_value=rerun,
                frozen_value=frozen,
                flags=combined,
                soft_rows=rows,
            )
        )

    for category, sums in sorted(aggregated.items()):
        if rerun_row:
            r_bal, r_pay, bal_flags, pay_flags = pipeline_values(
                rerun_row, category, unpopulated
            )
        else:
            r_bal, r_pay, bal_flags, pay_flags = None, None, [], []
        if frozen_row:
            f_bal, f_pay, _, _ = pipeline_values(frozen_row, category, unpopulated)
        else:
            f_bal, f_pay = None, None
        if category == "installment" and plugged:
            bal_flags = bal_flags + [PLUGGED]
            pay_flags = pay_flags + [PLUGGED]
        add(category, "balance", sums["balance"], r_bal, f_bal, bal_flags, sums["rows"])
        add(category, "payment", sums["payment"], r_pay, f_pay, pay_flags, sums["rows"])

    # Rollups: the soft-pull side is the sum across every category the client
    # has, which is the only total the entries can produce.
    soft_bal = _total(aggregated, "balance")
    soft_pay = _total(aggregated, "payment")
    roll_flags = [PLUGGED] if plugged else []
    add(
        "ALL",
        "balance",
        soft_bal,
        to_float(rerun_row.get(config.ROLLUP_BALANCE_COL)) if rerun_row else None,
        to_float(frozen_row.get(config.ROLLUP_BALANCE_COL)) if frozen_row else None,
        roll_flags,
        sum(s["rows"] for s in aggregated.values()),
    )
    add(
        "ALL",
        "payment",
        soft_pay,
        to_float(rerun_row.get(config.ROLLUP_PAYMENT_COL)) if rerun_row else None,
        to_float(frozen_row.get(config.ROLLUP_PAYMENT_COL)) if frozen_row else None,
        roll_flags,
        sum(s["rows"] for s in aggregated.values()),
    )
    return records


def _total(aggregated: dict[str, dict], side: str) -> float | None:
    values = [s[side] for s in aggregated.values() if s[side] is not None]
    return sum(values) if values else None
