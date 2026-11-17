"""GET /internal/clients/<id>/dscr/: a DSCR client's own dashboard figures.

For the borrower's DSCR dashboard on goodloan.ai (EXSTNGIMPL-399). The figures
are views.dscr_figures(), the same call the portal's DSCR page makes, so the
borrower and the rep see one set of numbers.

What the borrower must NOT get decides most of this module, so every field is
listed by name and nothing passes through by default:

- The coverage verdict's route (qualifies / provisional / no_ratio /
  declined), as ``verdict`` or as ``projection.route``. Sal, spike review
  2026-10-27: the server uses it, the browser never sees it. Only the door
  cash-out figure is kept.
- Text written for reps: unavailable reasons ("Set it on the Base Rates
  page"), rate_note and a property's pricing note ("Enter the client's FICO").
  The borrower gets a code or a flag instead and the page words it.
- Pricing inputs (base rate, hard money rate, the search mode), row ids,
  sources and model instances.

Rows a rep excluded from the client's picture (flag_for_including off) are
left out too: the panels' totals already leave them out.
"""

from sales_app import dscr_projection
from sales_app.views import dscr_figures

from .serializers import jsonable

PROPERTY_FIELDS = (
    "address",
    "is_primary",
    "property_type",
    "estimated_value",
    "estimated_equity",
    "available_equity",
    "open_loan_balance",
    "open_loan_payment",
    "monthly_rent",
    "monthly_taxes",
    "monthly_insurance",
    "monthly_hoa",
    "debt_service",
    "debt_service_basis",
)

PORTFOLIO_FIELDS = (
    "door_count",
    "total_value",
    "total_equity",
    "total_available_equity",
    "total_loan_balance",
    "door_value",
    "door_equity",
    "door_available_equity",
    "door_loan_balance",
    "gross_rent",
)

# portfolio()'s doors_missing_* are lists of rows; the borrower gets counts.
PORTFOLIO_MISSING = ("value", "rent", "payment", "escrow")

DEBT_BUCKET_FIELDS = (
    "count",
    "balance",
    "payment",
    "weighted_rate",
    "missing_rate_count",
)

COVERAGE_FIELDS = (
    "ratio",
    "basis",
    "gross_rent",
    "debt_service",
    "door_count",
    "doors_counted",
    "doors_excluded",
    "doors_missing_rent",
    "doors_missing_payment",
    "doors_missing_escrow",
)

SUMMARY_FIELDS = (
    "doors",
    "gross_rent",
    "mortgage_payments",
    "net_of_mortgages",
    "retained",
    "consumer_debt_payment",
)

PROJECTION_FIELDS = (
    "ltv_cap",
    "fico",
    "fico_missing_assumed_640",
    "dscr_ratio_assumed",
    "hard_money_term_months",
    "hard_money_points",
    "requested_cash",
    "objective",
    "closing_cost_share",
    "rate",
    "rate_pct",
    "term_months",
    "door_count",
    "door_value",
    "liens",
    "gross_rent",
    "doors_missing_rent",
    "doors_missing_payment",
    "escrow",
    "escrow_basis",
    "current",
    "entity_held",
    "expansion",
    "capacity",
)

# The three plans project() builds. "cash_flow" and "properties" are the
# templates' second names for max_cash and its properties; sent once.
PROJECTION_SCENARIOS = ("max_cash", "debt_payoff", "rate_term")

SCENARIO_FIELDS = (
    "summary",
    "dscr_count",
    "hard_money_count",
    "kept_count",
    "new_loan",
    "closing_costs",
    "points",
    "rate",
    "rate_pct",
    "ltv",
    "new_loan_payment",
    "cash_available",
    "cash_at_closing",
    "principal_interest",
    "door_service",
    "debt_payment",
    "total_payment",
    "total_balance",
    "cash_flow",
    "cash_flow_change",
    "payment_change",
    "coverage",
    "unmet",
    "unmet_note",
    "tax_deduction",
)

PLAN_PROPERTY_FIELDS = (
    "address",
    "value",
    "lien",
    "rent",
    "units",
    "ltv_cap",
    "kind",
    "label",
    "hard_money",
    "ltv",
    "loan",
    "rate",
    "rate_pct",
    "payment",
    "closing_costs",
    "points",
    "net_cash",
    "dscr_ratio",
    "ratio_assumed",
    "interest_only",
    "term_months",
)

# Why a projection is missing, as a code the page words for a borrower.
UNAVAILABLE_CODES = {
    dscr_projection.NO_BASE_RATE: "not_priced",
    dscr_projection.PROJECTION_FAILED: "not_computed",
}


def _pick(source, fields):
    return {name: source.get(name) for name in fields}


def _debt_row(entry):
    return {
        "category": entry.category,
        "subcategory": entry.subcategory,
        "lender": entry.lender,
        "balance": entry.balance_amount,
        "payment": entry.payment_amount,
        "rate": entry.interest_rate,
    }


def _debt_bucket(bucket, fields=DEBT_BUCKET_FIELDS):
    out = _pick(bucket, fields)
    out["rows"] = [_debt_row(r) for r in bucket.get("rows") or []]
    return out


def _portfolio(book):
    if not book:
        return None
    out = _pick(book, PORTFOLIO_FIELDS)
    for name in PORTFOLIO_MISSING:
        out[f"doors_missing_{name}"] = len(book.get(f"doors_missing_{name}") or [])
    out["properties"] = [_pick(row, PROPERTY_FIELDS) for row in book.get("all") or []]
    return out


def _debts(debts):
    return {
        "personal": _debt_bucket(debts["personal"]),
        "business": _debt_bucket(debts["business"]),
        "total_balance": debts.get("total_balance"),
        "total_payment": debts.get("total_payment"),
    }


def _coverage(coverage):
    if not coverage:
        return None
    out = _pick(coverage, COVERAGE_FIELDS)
    out["available"] = coverage.get("ratio") is not None
    return out


def _scenario(plan):
    out = _pick(plan, SCENARIO_FIELDS)
    out["cleared"] = _debt_bucket(plan["cleared"], ("count", "balance", "payment"))
    out["left"] = _debt_bucket(plan["left"], ("count", "balance", "payment"))
    out["properties"] = [_pick(p, PLAN_PROPERTY_FIELDS) for p in plan["properties"]]
    return out


def _projection(projection):
    if projection is None:
        return None
    if not projection.get("available"):
        reason = projection.get("unavailable_reason")
        return {
            "available": False,
            "reason": UNAVAILABLE_CODES.get(reason, "not_computed"),
        }
    out = {"available": True, **_pick(projection, PROJECTION_FIELDS)}
    out["debt_to_clear"] = _debt_bucket(
        projection["debt_to_clear"], ("count", "balance", "payment", "personal_balance")
    )
    for name in PROJECTION_SCENARIOS:
        out[name] = _scenario(projection[name])
    return out


def borrower_view(figures):
    """dscr.dashboard_context()'s dict, cut down to what a borrower may see."""
    verdict = figures.get("verdict") or {}
    return jsonable(
        {
            "enabled": True,
            "portfolio": _portfolio(figures.get("portfolio")),
            "debts": _debts(figures["debts"]),
            "coverage": _coverage(figures.get("coverage")),
            "door_cash_out": verdict.get("door_cash_out"),
            "projection": _projection(figures.get("projection")),
            "summary": (
                _pick(figures["summary"], SUMMARY_FIELDS)
                if figures.get("summary")
                else None
            ),
        }
    )


def dscr_for(user_id):
    return borrower_view(dscr_figures(user_id))
