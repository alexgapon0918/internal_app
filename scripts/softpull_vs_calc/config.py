"""Paths, batch registry, the field map and the mismatch thresholds (EXSTNGIMPL-204).

Everything dataset-specific lives here so the comparison modules stay pure
functions over data. See
docs/superpowers/specs/2026-10-08-softpull-vs-calculations-design.md.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

# The calculations repo holds the archived pipeline runs. Its data/ is gitignored,
# so writing a slice under data/exstngimpl204/ leaves the repo clean.
CALC_REPO = Path(os.environ.get("CALC_REPO", r"C:/Users/mamma/calculations"))
CALC_DATA = CALC_REPO / "data"
SLICE_DIR = CALC_DATA / "exstngimpl204"


@dataclass(frozen=True)
class Batch:
    """One archived pipeline run.

    run_date is the date the pipeline produced the output, taken from the
    step05_9_calculated.csv mtime. It is a PROXY for the bureau file's as-of
    date: the input carries no report date (only per-trade dates like MTG_DATE),
    and the vendor file is named 061626. All four runs land in June 2026, so the
    proxy is good to within days -- which is all the time-skew stratification
    needs, since the skews being separated are months.
    """

    name: str
    subdir: str
    run_date: date

    @property
    def dir(self) -> Path:
        return CALC_DATA / self.subdir if self.subdir else CALC_DATA

    @property
    def imputed(self) -> Path:
        return self.dir / "step05_8_imputed.csv"

    @property
    def calculated(self) -> Path:
        return self.dir / "step05_9_calculated.csv"


BATCHES = (
    Batch("root", "", date(2026, 6, 17)),
    Batch("conv", "conv", date(2026, 6, 20)),
    Batch("fha", "fha", date(2026, 6, 24)),
    Batch("recovery2134", "recovery2134", date(2026, 6, 18)),
)

# Input-side (step05_8) join keys, in the bureau's own upper-case naming.
IN_EMAIL = "EMAIL"
IN_PHONE = "PHONE"
IN_ALL26 = "ALL26"

# Output-side (step05_9 CUSTOM_HEADERS) join keys.
OUT_EMAIL = "Email"
OUT_PHONE = "Phone"


@dataclass(frozen=True)
class FieldPair:
    """How one soft-pull category maps onto the pipeline's output columns.

    balance_col/payment_col are None where the pipeline has no comparable
    column; such a category is reported as UNMAPPABLE rather than forced onto a
    neighbouring column.

    payment_cols_extra exists for auto loans only. The pipeline stores the
    highest and second-highest auto payment in separate columns and never a
    total, while the soft pull records one row per account. Summing the two
    pipeline columns is the closest available comparison and is flagged
    APPROX_AUTO_PAYMENT on every record so the approximation is never silent.
    """

    category: str
    balance_col: str | None
    payment_col: str | None
    payment_cols_extra: tuple[str, ...] = ()
    notes: str = ""


FIELD_MAP = (
    FieldPair("mortgage", "Mortgage: Overall Balance", "Monthly Mortgage Payment"),
    FieldPair(
        "second_mortgage",
        "Estimated 2nd Mortgage: (If Heloc Is 2 mortgage)",
        None,
        notes="Pipeline has no 2nd-mortgage payment column.",
    ),
    FieldPair(
        "heloc",
        "Home Equity: (HELOC Only) Balance",
        "Home Equity: Monthly Payment For All Balances",
    ),
    FieldPair("revolving", "Revolving Debt", "Monthly Revolving Debt Payment"),
    FieldPair("installment", "Installment Debt", "Installment Monthly Payment"),
    FieldPair(
        "auto_loan",
        "Auto Loan: All Open Balances",
        "Auto Loan: Highest Payment",
        payment_cols_extra=("Auto Loan: Second Highest Payment",),
        notes="Highest + second highest; the pipeline stores no auto payment total.",
    ),
    FieldPair("student_loan", "Student Loan: Balance", "Student Loan: Payment"),
)

FIELD_MAP_BY_CATEGORY = {p.category: p for p in FIELD_MAP}

# The rollups. The payment rollup is deliberately "Calculated Overall Payment
# Without Edu": that is the column step06 maps onto
# financial_status.monthly_payment (pipeline/step06_db_upload/constants.py:44),
# i.e. the only overall payment a rep or client ever sees. The May 2026 ticket
# comment compared ALL26 instead, which is why its figures could not be
# reconciled against prod -- ALL26 is carried separately, from the step05_8
# input, because step05_9 does not emit it.
ROLLUP_BALANCE_COL = "All Balances:MTG + Instal + Rev + Auto + HELOC"
ROLLUP_PAYMENT_COL = "Calculated Overall Payment Without Edu"
ROLLUP_PAYMENT_ALT_COL = "Calculated Overall Payment With Estimated Instal Payment"

# Components the plug detector reconstructs, mirroring the sum built in
# calc/financial_module.py:58-70 before the residual is assigned.
PLUG_COMPONENT_COLS = (
    "Monthly Mortgage Payment",
    "Monthly Revolving Debt Payment",
    "Auto Loan: Highest Payment",
    "Auto Loan: Second Highest Payment",
    "Student Loan: Payment",
    "Home Equity: Monthly Payment For All Balances",
)
PLUG_TARGET_COL = "Installment Monthly Payment"

# A mismatch is both-sided: a figure must miss by a dollar floor AND a relative
# share before it counts, so that cent-level noise on a $400k mortgage and a $3
# gap on a $40 payment are both treated as agreement. Match rates are reported
# at these thresholds and as a raw delta distribution, so the thresholds are a
# lens rather than the verdict.
BALANCE_ABS_TOL = 50.0
BALANCE_REL_TOL = 0.02
PAYMENT_ABS_TOL = 25.0
PAYMENT_REL_TOL = 0.05

# Near-in-time headline subset: a soft pull taken within this many days of the
# bureau file is comparing roughly contemporaneous data. Beyond it, balances have
# genuinely moved and a mismatch is not evidence of a calculation defect.
NEAR_IN_TIME_DAYS = 90

SHUFFLE_SEED = 20261008  # fixed so the negative control is reproducible
