"""Pain points for the sales portal, from the shared engine (goodloan-ai/painpoints).

Engine B is the one definition of every pain point (decision D1, 2026-10-22/23):
this module only turns the app's own records into engine inputs and keeps the
results. No threshold or weight lives here.

Student loan debt (EXSTNGIMPL-302) is scored in $50,000 tiers by the engine
(``result.student_loan``, rules ``attributes.student_loan``):
  $50,000  → 1x
  $100,000 → 2x
  $250,000 → 5x
  $500,000 → 10x
level = floor(total_student_loan_balance / 50_000), 0 under $50,000, capped.
This module still parses the app's balance values, which arrive as Decimals,
floats and currency strings.

EXSTNGIMPL-385 (Pain Point Impact 1..n) is ``result.impact``: every pain point
scoring 50+, wording ones (FICO, age, state) included, ordered within the
household. Who gets contacted is the engine's fit, which never reads them.
"""

from __future__ import annotations

import math
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from typing import Any, Iterable, Optional, Union

from painpoints import Household as EngineHousehold
from painpoints import load_rules, score_household
from painpoints.adapters.user_export import household_from_row
from painpoints.model import student_loan


@lru_cache(maxsize=1)
def engine_rules():
    """The engine's default rule set, loaded and validated once per process."""
    return load_rules()


_STUDENT_LOAN = engine_rules().attributes["student_loan"]
STUDENT_LOAN_PAIN_TIER = Decimal(str(_STUDENT_LOAN["tier"]))
STUDENT_LOAN_CATEGORY = "student_loan"
# Badge cap: ticket examples top out at 10x ($500K). 20x is $1M — still
# extreme, but a $999,999,999 data glitch must not render as 19999x.
STUDENT_LOAN_PAIN_MAX_LEVEL = _STUDENT_LOAN["max_level"]
# is_finite() is True for 1e33, which then overflows Decimal's 28-digit
# context on // (InvalidOperation: DivisionImpossible). Anything above
# this is not a real student-loan balance.
_MAX_PARSEABLE_AMOUNT = Decimal("1e20")
_CURRENCY_CHARS = re.compile(r"[\s$,]")


def _to_decimal(value: Any) -> Decimal:
    if value is None or value == "":
        return Decimal("0")
    if isinstance(value, bool):
        return Decimal("0")
    if isinstance(value, float) and not math.isfinite(value):
        return Decimal("0")
    if isinstance(value, Decimal):
        amount = value
    elif isinstance(value, str):
        cleaned = value.strip()
        if not cleaned:
            return Decimal("0")
        negative = cleaned.startswith("(") and cleaned.endswith(")")
        if negative:
            cleaned = cleaned[1:-1]
        cleaned = _CURRENCY_CHARS.sub("", cleaned)
        if negative:
            cleaned = "-" + cleaned
        try:
            amount = Decimal(cleaned)
        except (InvalidOperation, TypeError, ValueError):
            return Decimal("0")
    else:
        try:
            amount = Decimal(str(value))
        except (InvalidOperation, TypeError, ValueError, OverflowError):
            return Decimal("0")
    if not amount.is_finite() or amount.copy_abs() > _MAX_PARSEABLE_AMOUNT:
        return Decimal("0")
    return amount


def student_loan_pain_level(
    balance: Optional[Union[Decimal, float, int, str]],
) -> int:
    """Return the $50K-tier pain level for a student loan balance (0 if under $50K)."""
    amount = _to_decimal(balance)
    if amount < STUDENT_LOAN_PAIN_TIER:
        return 0
    badge = student_loan(
        EngineHousehold(id="", student_loan_balance=float(amount)), engine_rules()
    )
    return badge["level"] if badge else 0


def student_loan_pain_payload(
    balance: Optional[Union[Decimal, float, int, str]],
) -> dict:
    """Balance + level for templates / API consumers.

    level / multiplier are the same $50K-tier value; multiplier is the
    ticket's "1x / 2x / …" wording. isPainPoint is True when level >= 1.
    """
    amount = _to_decimal(balance)
    level = student_loan_pain_level(amount)
    try:
        as_float = float(amount)
    except (OverflowError, ValueError):
        as_float = 0.0
    if not math.isfinite(as_float):
        as_float = 0.0
    return {
        "balance": as_float,
        "level": level,
        "multiplier": level,
        "isPainPoint": level >= 1,
    }


def student_loan_balance_from_rows(rows: Iterable[dict]) -> Decimal:
    """Total student loan balance from merged household (or soft-pull) rows.

    Counts every student_loan tradeline regardless of flag_for_including —
    unticked loans are still recorded debt. Joint rows from build_profile /
    merge_entries are already one row (counted once).
    """
    total = Decimal("0")
    for row in rows:
        if row.get("category") != STUDENT_LOAN_CATEGORY:
            continue
        total += _to_decimal(row.get("balance_amount"))
    return total


# ---------------------------------------------------------------- engine profile (EXSTNGIMPL-385)


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def engine_row(user, financial_status, metrics=None) -> dict:
    """The app's records in the column names the engine's user-export adapter reads.

    Values stay strings, as in the export, so the adapter's own None-not-zero
    parsing applies: a blank balance is unknown, never $0.
    """
    fs = financial_status
    row = {
        "user_id": _text(user.pk),
        "birth_date": _text(user.birth_date),
        "state": _text(user.state),
        "fico": _text(user.fico),
        "va_loan_date": _text(fs.va_loan_date),
        "home_market_value": _text(fs.home_market_value),
        "purchase_date": _text(fs.purchase_date),
        "property_taxes": _text(fs.property_taxes),
        "current_balances": _text(fs.current_balances),
        "monthly_payment": _text(fs.monthly_payment),
        "mortgage_overall_balance": _text(fs.mortgage_overall_balance),
        "mortgage_monthly_payment": _text(fs.mortgage_monthly_payment),
        "mortgage_current_rate": _text(fs.mortgage_current_rate),
        "mortgage_term_length": _text(fs.mortgage_term_length),
        "original_loan_date": _text(fs.original_loan_date),
        "resolving_debt": _text(fs.resolving_debt),
        "student_loan_balance": _text(fs.student_loan_balance),
        # D11 consolidatable debt (rules v11): cards/LOC + unsecured personal + opted-in student loans.
        "personal_finance_total_balance": _text(fs.personal_finance_total_balance),
        "installment_debt_wo_student_loan": _text(fs.installment_debt_wo_student_loan),
        "auto_loan_total_balance": _text(fs.auto_loan_total_balance),
        "heloc_balance": _text(fs.heloc_balance),
        "consolidate_student_loans": _text(fs.consolidate_student_loans),
        "cached_monthly_savings": _text(fs.cached_monthly_savings),
        "level": _text(fs.level),
    }
    if metrics is not None:
        row["open_accounts_count"] = _text(metrics.open_accounts_count)
        row["credit_card_utilization"] = _text(metrics.credit_card_utilization)
        row["debt_to_income"] = _text(metrics.debt_to_income)
    return row


def score_client(user, financial_status, metrics=None, as_of: Optional[date] = None):
    """Engine result for one client file, on the engine's default rules."""
    household = household_from_row(
        engine_row(user, financial_status, metrics), as_of or date.today()
    )
    return score_household(household, engine_rules())


def profile_fields(result) -> dict:
    """What a PainPointProfile keeps: every score with evidence, highest first, and the 385 rank."""
    scored = [
        {
            "key": name,
            "score": result.pain_points[name].score,
            "evidence": result.pain_points[name].evidence,
        }
        for name in result.pain_points
    ]
    scored.sort(key=lambda p: -1 if p["score"] is None else p["score"], reverse=True)
    return {
        "rules_version": result.rules_version,
        "pain_points": scored,
        "impact": list(result.impact),
        "flags": list(result.fit.flags),
    }


def pain_point_impact(profile) -> list[dict]:
    """Pain Point Impact 1..n for the client page: rank, label, score and evidence line."""
    if profile is None:
        return []
    by_key = {p["key"]: p for p in profile.pain_points}
    return [
        {
            "rank": i,
            "key": key,
            "score": by_key[key]["score"],
            "evidence": by_key[key]["evidence"],
        }
        for i, key in enumerate(profile.impact, start=1)
        if key in by_key
    ]
