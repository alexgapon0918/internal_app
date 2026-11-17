"""The Clients-list filter registry -- EXSTNGIMPL-321.

57 filters in 10 groups, declared once and consumed by three things that
otherwise drift apart: the drawer's fields, the SQL, and the applied-filter chip
text. Adding a column later is one entry here, not three edits.

HOW A FILTER REACHES SQL. The prototype hands `advMatch` a ready fact sheet
computed in JS. Ours cannot: the equivalent is `UserFinancialStatus.to_dict()`,
Python assembled from a positional array, and there are ~225,000 clients behind
server-side pagination. So each filter declares a `source`, and the builder
dispatches on it:

    USER   a column on `users`                  -> plain lookup
    FS     a column on the CURRENT financial_status row -> pinned join
    FM     a column on financial_metrics        -> plain join (unique per user)
    EXPR   a named SQL expression (no column exists)
    SIDE   a lookup into a side table, as Exists() or a Subquery
    QB     the filter builds its own Q (existence and has-any-of tests)
    None   no production source -- the filter ships disabled with a note

WHY FS AND FM ARE JOINS, NOT SUBQUERIES. `financial_status` holds more than one
row for 3,268 clients. Every condition on it is pinned to the row the client's
own page shows (`views.latest_fs_id_subquery`, PR1) and accumulated into ONE
`.filter()` call, because Django applies conditions to the same joined row only
within a single call. Split across two calls it builds a second join and a
client can satisfy two conditions on two different rows -- invisible at the call
site, so `test_client_filters_321.SingleJoinTests` asserts it. One join serves
however many filters are active; ~30 correlated subqueries would not.

EXPR uses a subquery over that same pinned row, so a computed value and a column
value always describe one row.

FIELD ORDER DEVIATES FROM THE PROTOTYPE, DELIBERATELY. The ticket's rule is
ranges, then singles, then toggles, then chips -- interleaving spans of 4 and 3
is what reintroduces ragged rows. `CLIENT_ADV` breaks its own rule inside
Credit, Consumer debt and Soft pull (a `number` sitting between two ranges), so
those three groups are reordered here. Group membership and the groups
themselves are untouched; only within-group order differs.
"""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Optional

from django.db.models import (
    BooleanField,
    Case,
    DecimalField,
    Exists,
    F,
    OuterRef,
    Q,
    Subquery,
    Value,
    When,
)
from django.db.models.functions import Coalesce, Greatest

# --------------------------------------------------------------------------
# source kinds
# --------------------------------------------------------------------------
USER = "user"
FS = "fs"
FM = "fm"
EXPR = "expr"
SIDE = "side"
QB = "qb"  # the filter builds its own Q -- see the QB section below


@dataclass(frozen=True)
class FilterDef:
    """One filter, as the drawer, the SQL and the chip bar all see it."""

    key: str
    label: str
    type: str  # range | number | select | text | toggle | chips
    group: str
    source: Optional[tuple] = None
    width: int = 3
    options: Optional[Callable] = None
    threshold: bool = False
    coverage: str = ""
    enabled: bool = True
    disabled_note: str = ""
    reveal: str = ""  # column label when this filter reveals a column
    #: Only for filters whose FILTER path is a Q rather than a comparable value
    #: (`household`, `pulled`): the column still needs something to display.
    reveal_expr: Optional[Callable] = None

    @property
    def is_max(self) -> bool:
        """The operator lives in the label, never in a separate control."""
        return "max" in self.label.lower()


# --------------------------------------------------------------------------
# expressions for the filters that have no column
# --------------------------------------------------------------------------
_MONEY = DecimalField(max_digits=15, decimal_places=2)
_ZERO = Value(Decimal("0"), output_field=_MONEY)


def _latest_fs_value(expr, output_field):
    """`expr`, evaluated on the row that IS the client.

    Same recency rule as `views.latest_fs_id_subquery` -- created_at DESC with
    NULLs last, then financial_status_id DESC -- so a computed value and a
    column value never describe two different rows.
    """
    from sales_app.models import FinancialStatus

    return Subquery(
        FinancialStatus.objects.filter(user_id=OuterRef("pk"))
        .order_by(F("created_at").desc(nulls_last=True), "-financial_status_id")
        .annotate(_v=expr)
        .values("_v")[:1],
        output_field=output_field,
    )


def equity_expression():
    """Available equity, mirroring `services.py`'s `total_available_equity`:
    `max(home_value - current_balance, 0)`. The clamp matters -- an underwater
    client has zero equity, not negative equity, and an unclamped expression
    would answer "equity >= -50000" filters nobody asked for."""
    return _latest_fs_value(
        Greatest(
            Coalesce(F("home_market_value"), _ZERO)
            - Coalesce(F("mortgage_overall_balance"), _ZERO),
            _ZERO,
        ),
        _MONEY,
    )


def cltv_expression():
    """Current combined LTV across existing liens, as a percentage.

    NOT `services.new_ltv`, which is the LTV of the PROPOSED GoodLoan -- a
    different quantity. There is no current-CLTV calculation in services.py to
    mirror, so this is a definition, not a mirror, and it is specified in the
    design doc. Conflating the two is the available mistake here.

    NULL when there is no home value: a client with no value on file has no
    CLTV, and dividing by zero to produce a huge number would sweep them into
    every "CLTV max" filter.
    """
    value = Coalesce(F("home_market_value"), _ZERO)
    liens = (
        Coalesce(F("mortgage_overall_balance"), _ZERO)
        + Coalesce(F("second_mortgage_balance"), _ZERO)
        + Coalesce(F("heloc_balance"), _ZERO)
    )
    return _latest_fs_value(
        Case(
            When(Q(home_market_value__isnull=True) | Q(home_market_value__lte=0), then=None),
            default=liens * Value(Decimal("100")) / value,
            output_field=DecimalField(max_digits=15, decimal_places=4),
        ),
        DecimalField(max_digits=15, decimal_places=4),
    )


def has_second_expression():
    """Any second lien at all -- a second mortgage or a HELOC. A definition,
    like `cltv`; nothing in services.py computes this boolean."""
    return _latest_fs_value(
        Case(
            When(
                Q(second_mortgage_balance__gt=0) | Q(heloc_balance__gt=0),
                then=Value(True),
            ),
            default=Value(False),
            output_field=BooleanField(),
        ),
        BooleanField(),
    )


def _installment_net_expression():
    """Installment debt net of student loans, in both data regimes, never
    negative. Mirrors `services.installment_debt_excluding_student`, and is the
    same rule the list's non-mortgage SQL carried until it drifted from its
    Python twice (49e230fc, 006643b9) and was replaced by the engine's stored
    figure (ClientListFigures)."""
    return Case(
        When(
            installment_debt_wo_student_loan__gt=0,
            then=F("installment_debt_wo_student_loan"),
        ),
        default=Greatest(
            Coalesce(F("installment_debt"), _ZERO)
            - Coalesce(F("student_loan_balance"), _ZERO),
            _ZERO,
        ),
        output_field=_MONEY,
    )


def installment_ex_student_expression():
    return _latest_fs_value(_installment_net_expression(), _MONEY)


EXPRESSIONS = {
    "equity": equity_expression,
    "cltv": cltv_expression,
    "hasSecond": has_second_expression,
    "installmentExStudent": installment_ex_student_expression,
}


# --------------------------------------------------------------------------
# side-table sources
# --------------------------------------------------------------------------
def _model(model_path):
    from django.apps import apps

    app_label, model_name = model_path.split(".")
    return apps.get_model(app_label, model_name)


def _exists(model_path, **conditions):
    """Whether the client has a matching row in a side table. Used for toggles,
    where `__exact=True` on the resulting boolean is the whole filter."""

    def build(**_ctx):
        return Exists(_model(model_path).objects.filter(user_id=OuterRef("pk"), **conditions))

    return build


def _side_value(model_path, column, order_by=("-pk",), **conditions):
    """One column from a client's newest matching row in a side table.

    `-pk`, not `-id`: `FhaCalculation`'s primary key IS `user_id` and the table
    has no `id` column, so naming one raises `FieldError` while the queryset is
    being built -- a 500 on the Clients list rather than an empty result. `-pk`
    resolves to whatever the model's key actually is, so it is identical to
    `-id` for every other side model here. (`county` and `fhaLimit` are the two
    affected filters; found by the EXSTNGIMPL-321 AC #3 option sweep.)

    `conditions` matters for `field_provenance`, which stores one row PER FIELD:
    without `field_key` both the home-value and mortgage-balance filters would
    read whichever provenance row happened to be newest and silently answer each
    other's question.
    """

    def build(**_ctx):
        return Subquery(
            _model(model_path).objects
            .filter(user_id=OuterRef("pk"), **conditions)
            .order_by(*order_by)
            .values(column)[:1]
        )

    return build


# --------------------------------------------------------------------------
# Q-builder sources
#
# Three filters cannot be a lookup against a single annotated value:
#   `pulled`    a yes/no select over an EXISTENCE test, not a column value
#   `household` same, phrased as linked / not linked
#   `adverse`   chips over a HAS-ANY-OF test: a client can carry several kinds,
#               so matching the newest one only would miss the others
# Each takes the parsed value and returns a Q, or None to be ignored.
# --------------------------------------------------------------------------
def _qb_pulled(value, **_ctx):
    has = Q(pk__in=_model("sales_app.SoftPullEntry").objects.values("user_id"))
    if value == "yes":
        return has
    if value == "no":
        return ~has
    return None


def _qb_household(value, **_ctx):
    linked = Q(
        pk__in=_model("sales_app.HouseholdMember").objects
        .filter(unlinked_at__isnull=True)
        .values("user_id")
    )
    if value == "linked":
        return linked
    if value == "single":
        return ~linked
    return None


def _qb_adverse(value, **_ctx):
    return Q(
        pk__in=_model("sales_app.SoftPullAdverseItem").objects
        .filter(kind__in=list(value))
        .values("user_id")
    )


def _qb_favourite(value, username=None, **_ctx):
    """Needs the acting user, which only the view knows."""
    if not username or value is not True:
        return None
    from auth_app.models import UserFavoriteClient

    # The ids are materialised, NOT left as a queryset. `user_favorite_client`
    # lives in the separate `django-internal-users` database, and a queryset
    # here would be inlined as a subquery into a query against `goodloan`,
    # where that relation does not exist -- `ProgrammingError`, a 500. The
    # Favourites tab has always read the ids first for this reason
    # (`views.user_list`); the drawer's toggle did not until 2026-10-09. Under
    # TESTING both aliases are one database, so only the Q's shape can be
    # asserted -- see `FavouriteFilterTests`.
    favourite_ids = list(
        UserFavoriteClient.objects.filter(user__username=username).values_list(
            "client_id", flat=True
        )
    )
    return Q(pk__in=favourite_ids)


# --------------------------------------------------------------------------
# the registry
# --------------------------------------------------------------------------
GROUP_ORDER = [
    "Borrower",
    "Opportunity",
    "Credit",
    "Consumer debt",
    "Home & first mortgage",
    "Second liens",
    "Soft pull & adverse",
    "FHA",
    "Data quality",
    "Pipeline",
]

_SOFT_PULL_COVERAGE = "under 1% of clients have a pull on file"
_FHA_COVERAGE = "about 8% of clients have FHA figures"
_PROVENANCE_COVERAGE = "3.6% of clients have provenance recorded; anything unpulled is modelled"

CLIENT_FILTERS = [
    # ---------------- Borrower ----------------
    FilterDef("fico", "FICO", "range", "Borrower", (USER, "fico"), width=4, reveal="FICO"),
    FilterDef("state", "State", "select", "Borrower", (USER, "state")),
    FilterDef("city", "City", "text", "Borrower", (USER, "city")),
    FilterDef(
        "county", "County", "select", "Borrower",
        (SIDE, _side_value("sales_app.FhaCalculation", "county_name")),
        coverage=_FHA_COVERAGE, reveal="County",
    ),
    FilterDef(
        "namesOnTitle", "Other name on title", "text", "Borrower",
        (SIDE, _side_value("sales_app.PropertyEntry", "owner_names")),
        coverage="24 clients have another name on title",
    ),
    FilterDef(
        "household", "Household", "select", "Borrower", (QB, _qb_household),
        width=4, reveal="Household",
        reveal_expr=_exists("sales_app.HouseholdMember", unlinked_at__isnull=True),
        coverage=(
            "a linked household, not a spouse's name -- 126,587 clients name a "
            "spouse who has no file"
        ),
    ),
    # ---------------- Opportunity ----------------
    FilterDef(
        "savingsMo", "Monthly saving ($/mo)", "range", "Opportunity",
        (FS, "cached_monthly_savings"), width=4, reveal="Saving",
    ),
    FilterDef(
        "newTerm", "New term (months)", "range", "Opportunity",
        (FS, "new_term_with_goodloan"), width=4, reveal="New term",
    ),
    FilterDef("campaign", "Direct mailer", "select", "Opportunity", (FS, "campaign"), width=4),
    FilterDef(
        "consolidateStudent", "Has student loans to consolidate", "toggle",
        "Opportunity", (FS, "consolidate_student_loans"), width=5,
    ),
    FilterDef("level", "Product level", "chips", "Opportunity", (FS, "level"), width=12),
    FilterDef(
        "loanType", "Client type", "chips", "Opportunity", None, width=12,
        enabled=False,
        disabled_note=(
            "No source. `users` has no loan_type column; loan_type exists only on "
            "fha_calculations (FHA-specific) and property_records (795 rows). "
            "Product level already carries this."
        ),
    ),
    # ---------------- Credit ----------------
    # Reordered against the prototype so ranges precede singles -- see module docstring.
    FilterDef("dti", "Debt-to-income (%)", "range", "Credit", (FM, "debt_to_income"), width=4, reveal="DTI"),
    FilterDef("accounts", "Open accounts", "range", "Credit", (FM, "open_accounts_count"), width=4, reveal="Accounts"),
    FilterDef("utilization", "Utilization (%)", "range", "Credit", (FM, "credit_card_utilization"), width=4, reveal="Utilization"),
    FilterDef(
        "revLimit", "Revolving credit limit ($)", "range", "Credit",
        (SIDE, _side_value("sales_app.SoftPullEntry", "credit_limit")),
        width=4, coverage=_SOFT_PULL_COVERAGE, reveal="Card limit",
    ),
    FilterDef(
        "income", "Estimated income (min $)", "number", "Credit",
        (SIDE, _side_value("sales_app.ClientEstimatedIncome", "annual_income")),
        reveal="Income",
        coverage=(
            "an estimate, never verified -- derived from debt-to-income and the "
            "payment total, and undefined for clients with neither"
        ),
    ),
    FilterDef(
        "refiCount", "Times refinanced (min)", "number", "Credit",
        (FM, "refinance_count"), reveal="Refis",
        enabled=False,
        disabled_note=(
            "No data. financial_metrics.refinance_count is NULL for all 225,478 "
            "clients (measured 2026-10-09), so every bound returns nobody. The "
            "column and this filter are correct -- the pipeline has never "
            "written it. Re-enable the day it does."
        ),
    ),
    FilterDef(
        "pubRecs", "Collections & charge-offs", "select", "Credit",
        (FM, "public_records_collections"), width=4, threshold=True, reveal="Derogs",
        enabled=False,
        disabled_note=(
            "No data. financial_metrics.public_records_collections is NULL for "
            "all 225,478 clients (measured 2026-10-09). Note this killed 'None' "
            "too: that option is = 0, and a NULL is not a zero."
        ),
    ),
    # ---------------- Consumer debt ----------------
    # The engine's figure, stored per client (ClientListFigures): the SQL copy
    # it replaces could not see the unticked accounts the client page counts.
    FilterDef("nonMortgage", "Total non-mortgage debt ($)", "range", "Consumer debt", (SIDE, _side_value("sales_app.ClientListFigures", "non_mortgage_balance")), width=4, reveal="Total debt"),
    FilterDef(
        "monthlyPayment", "Total monthly payments ($)", "range", "Consumer debt",
        (FS, "monthly_payment"), width=4, reveal="Monthly",
    ),
    FilterDef("revBal", "Revolving debt ($)", "range", "Consumer debt", (FS, "resolving_debt"), width=4, reveal="Revolving"),
    FilterDef("revPay", "Revolving monthly payment ($)", "range", "Consumer debt", (FS, "resolving_debt_monthly_payment"), width=4, reveal="Revolving/mo"),
    FilterDef("installment", "Installment debt ($)", "range", "Consumer debt", (FS, "installment_debt"), width=4, reveal="Installment"),
    FilterDef("installmentExStudent", "Installment excl. student ($)", "range", "Consumer debt", (EXPR, "installmentExStudent"), width=4, reveal="Instal. ex-student"),
    FilterDef("studentBal", "Student loans ($)", "range", "Consumer debt", (FS, "student_loan_balance"), width=4, reveal="Student"),
    FilterDef("studentPay", "Student-loan payment ($)", "range", "Consumer debt", (FS, "student_loan_payment"), width=4, reveal="Student/mo"),
    FilterDef("autoBal", "Auto loan (min $)", "number", "Consumer debt", (FS, "auto_loan_total_balance"), reveal="Auto"),
    # ---------------- Home & first mortgage ----------------
    FilterDef("marketValue", "Home value ($)", "range", "Home & first mortgage", (FS, "home_market_value"), width=4, reveal="Home value"),
    FilterDef("purchasePrice", "Purchase price ($)", "range", "Home & first mortgage", (FS, "purchase_price"), width=4, reveal="Paid"),
    FilterDef("mortgageBal", "First-mortgage balance ($)", "range", "Home & first mortgage", (FS, "mortgage_overall_balance"), width=4, reveal="1st mortgage"),
    FilterDef("curRate", "Current rate (%)", "range", "Home & first mortgage", (FS, "mortgage_current_rate"), width=4, reveal="Rate"),
    FilterDef("origAmount", "Original loan amount ($)", "range", "Home & first mortgage", (FS, "original_loan_amount"), width=4, reveal="Orig. loan"),
    FilterDef("taxes", "Property taxes, annual ($)", "range", "Home & first mortgage", (FS, "property_taxes"), width=4, reveal="Taxes/yr"),
    FilterDef("insurance", "Insurance, annual ($)", "range", "Home & first mortgage", (FS, "homeowners_insurance_annual"), width=4, reveal="Insurance/yr"),
    FilterDef("lender", "Lender", "select", "Home & first mortgage", (FS, "lender"), width=4, reveal="Lender"),
    FilterDef("equity", "Available equity (min $)", "number", "Home & first mortgage", (EXPR, "equity"), reveal="Equity"),
    FilterDef("cltv", "CLTV max (%)", "number", "Home & first mortgage", (EXPR, "cltv"), reveal="CLTV"),
    # ---------------- Second liens ----------------
    FilterDef("secondRate", "Second-lien rate (%)", "range", "Second liens", (FS, "second_mortgage_current_rate"), width=4, reveal="2nd rate"),
    FilterDef("secondPay", "Second-lien payment ($)", "range", "Second liens", (FS, "second_mortgage_monthly_payment"), width=4, reveal="2nd pay"),
    FilterDef("helocBal", "HELOC balance (min $)", "number", "Second liens", (FS, "heloc_balance"), reveal="HELOC"),
    FilterDef(
        "secondaryCount", "Number of second liens", "select", "Second liens",
        (FS, "mortgage_secondary_number"), width=4, threshold=True, reveal="2nd liens",
    ),
    FilterDef("hasSecond", "Has any second lien", "toggle", "Second liens", (EXPR, "hasSecond"), width=4, reveal="2nd lien"),
    # ---------------- Soft pull & adverse ----------------
    # Reordered against the prototype so the range precedes the selects.
    FilterDef(
        "inquiries", "Inquiries, 6 months", "range", "Soft pull & adverse",
        (SIDE, _side_value("sales_app.SoftPullCreditSummary", "inquiries_6mo")),
        width=4, coverage=_SOFT_PULL_COVERAGE, reveal="Inquiries",
    ),
    FilterDef(
        "pulled", "Soft pull", "select", "Soft pull & adverse", (QB, _qb_pulled),
        coverage=_SOFT_PULL_COVERAGE, reveal="Soft pull",
        reveal_expr=_exists("sales_app.SoftPullEntry"),
    ),
    FilterDef(
        "ficoRange", "FICO band from the pull", "select", "Soft pull & adverse",
        (SIDE, _side_value("sales_app.PreFiPrequalification", "fico_range")),
        width=4, coverage="75 clients have a pre-qualification on file", reveal="FICO band",
    ),
    FilterDef(
        "latePay", "Late payments", "select", "Soft pull & adverse",
        (SIDE, _side_value("sales_app.SoftPullCreditSummary", "late_pay_2yr")),
        threshold=True, coverage=_SOFT_PULL_COVERAGE, reveal="Late pays",
    ),
    FilterDef(
        "collections", "Collections", "select", "Soft pull & adverse",
        (SIDE, _side_value("sales_app.SoftPullCreditSummary", "collections_open")),
        threshold=True, coverage=_SOFT_PULL_COVERAGE, reveal="Collections",
    ),
    FilterDef(
        "freeze", "Credit freeze on file", "toggle", "Soft pull & adverse",
        (SIDE, _exists("sales_app.PreFiPrequalification", credit_freeze=True)),
        width=4, coverage="75 clients have a pre-qualification on file",
    ),
    FilterDef(
        "adverse", "Adverse item type", "chips", "Soft pull & adverse",
        (QB, _qb_adverse), width=12, coverage=_SOFT_PULL_COVERAGE,
    ),
    # ---------------- FHA ----------------
    FilterDef(
        "fhaLimit", "County FHA limit ($)", "range", "FHA",
        (SIDE, _side_value("sales_app.FhaCalculation", "fha_limit")),
        width=4, coverage=_FHA_COVERAGE, reveal="FHA limit",
    ),
    FilterDef(
        "loanCapped", "Loan capped by the FHA limit", "toggle", "FHA",
        (SIDE, _exists("sales_app.FhaCalculation", loan_capped=True)),
        width=5, coverage=_FHA_COVERAGE,
    ),
    # ---------------- Data quality ----------------
    FilterDef(
        "provValue", "Home value is", "select", "Data quality",
        (SIDE, _side_value("sales_app.FieldProvenance", "source",
                           order_by=("-recorded_at", "-id"),
                           field_key="homeMarketValue")),
        width=4, coverage=_PROVENANCE_COVERAGE, reveal="Value is",
        enabled=False,
        disabled_note=(
            "No data. field_provenance holds exactly one key -- "
            "mortgageCurrentRate, 8,043 rows, source always 'estimated' "
            "(measured 2026-10-09). It records no homeMarketValue key, so both "
            "Verified and Estimated return nobody."
        ),
    ),
    FilterDef(
        "provMtg", "Mortgage balance is", "select", "Data quality",
        (SIDE, _side_value("sales_app.FieldProvenance", "source",
                           order_by=("-recorded_at", "-id"),
                           field_key="mortgageOverallBalance")),
        width=4, coverage=_PROVENANCE_COVERAGE, reveal="Balance is",
        enabled=False,
        disabled_note=(
            "No data. field_provenance records no mortgageOverallBalance key "
            "either -- see Home value is. The whole group is pending until "
            "provenance is written for more than one field."
        ),
    ),
    FilterDef(
        "provFico", "FICO is", "select", "Data quality", None, width=4,
        enabled=False,
        coverage=_PROVENANCE_COVERAGE,
        disabled_note=(
            "No source. field_provenance records homeMarketValue, "
            "mortgageOverallBalance and other financial_status keys, but has no "
            "fico key at all -- see provenance.py. FICO provenance is not tracked."
        ),
    ),
    # ---------------- Pipeline ----------------
    FilterDef(
        "dealStage", "Deal stage", "select", "Pipeline", None, width=6,
        enabled=False,
        disabled_note="Available once the processing platform is connected.",
    ),
    FilterDef("fav", "Favourite only", "toggle", "Pipeline", (QB, _qb_favourite), width=4),
]

FILTERS_BY_KEY = {f.key: f for f in CLIENT_FILTERS}


# --------------------------------------------------------------------------
# reading values off the querystring
# --------------------------------------------------------------------------
def _get(params, name):
    value = params.get(name)
    if isinstance(value, (list, tuple)):
        return value[0] if value else None
    return value


def _get_list(params, name):
    if hasattr(params, "getlist"):
        return params.getlist(name)
    value = params.get(name)
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value] if value not in (None, "") else []


def read_value(params, fd: FilterDef):
    """The raw value for one filter, or None when it is not doing anything.

    Mirrors the prototype's `advLive`: empty string, absent, 'Any', an empty
    chip list and an off toggle are all inactive.
    """
    if fd.type == "range":
        lo = _get(params, f"{fd.key}_from")
        hi = _get(params, f"{fd.key}_to")
        lo = lo if lo not in (None, "") else None
        hi = hi if hi not in (None, "") else None
        if lo is None and hi is None:
            return None
        return {"from": lo, "to": hi}
    if fd.type == "chips":
        values = [v for v in _get_list(params, fd.key) if v not in (None, "")]
        return values or None
    raw = _get(params, fd.key)
    if raw in (None, "", "Any"):
        return None
    if fd.type == "toggle":
        return True if str(raw).lower() in ("1", "true", "on", "yes") else None
    return raw


def _number(raw):
    try:
        return Decimal(str(raw))
    except (InvalidOperation, TypeError, ValueError):
        return None


def build_lookups(fd: FilterDef, value: Any):
    """`{lookup_suffix: coerced_value}` for one active filter, or None when the
    supplied value is malformed and the filter should be ignored.

    A NULL column cannot satisfy any of these: Django's `__gte` / `__lte` /
    `__exact` all exclude NULLs, which is the prototype's rule that an unpulled
    client does not answer a bound.
    """
    if fd.type == "range":
        out = {}
        if value.get("from") is not None:
            lo = _number(value["from"])
            if lo is None:
                return None
            out["__gte"] = lo
        if value.get("to") is not None:
            hi = _number(value["to"])
            if hi is None:
                return None
            out["__lte"] = hi
        return out or None
    if fd.type == "number":
        n = _number(value)
        if n is None:
            return None
        return {"__lte" if fd.is_max else "__gte": n}
    if fd.type == "toggle":
        return {"__exact": True}
    if fd.type == "chips":
        return {"__in": list(value)}
    if fd.type == "text":
        return {"__icontains": value}
    if fd.threshold:
        # "1 or more" is a bound; "None" must mean exactly zero, or it matches
        # everyone.
        n = _number(value)
        if n is None:
            return None
        return {"__exact": n} if n == 0 else {"__gte": n}
    return {"__exact": value}


# --------------------------------------------------------------------------
# the builder
# --------------------------------------------------------------------------
def apply_client_filters(queryset, params, username=None):
    """Apply the drawer's filters to `queryset`.

    Returns `(queryset, active)`, where `active` is `[(FilterDef, raw_value)]`
    in REGISTRY order -- not querystring order, so the chip bar and the revealed
    columns stay put as a rep edits the drawer.
    """
    from sales_app.views import latest_fs_id_subquery

    active = []
    user_kw = {}
    fs_kw = {}
    fm_kw = {}
    annotations = {}
    annotation_kw = {}
    q_objects = []

    for fd in CLIENT_FILTERS:
        if not fd.enabled or not fd.source:
            continue
        raw = read_value(params, fd)
        if raw is None:
            continue

        kind, payload = fd.source

        if kind == QB:
            q = payload(raw, username=username)
            if q is None:
                continue
            q_objects.append(q)
            active.append((fd, raw))
            continue

        lookups = build_lookups(fd, raw)
        if not lookups:
            continue

        if kind == USER:
            target, bucket = payload, user_kw
        elif kind == FS:
            target, bucket = f"financialstatus__{payload}", fs_kw
        elif kind == FM:
            target, bucket = f"financialmetrics__{payload}", fm_kw
        elif kind in (EXPR, SIDE):
            name = f"_f_{fd.key}"
            annotations[name] = (
                EXPRESSIONS[payload]() if kind == EXPR else payload()
            )
            target, bucket = name, annotation_kw
        else:  # pragma: no cover - guarded by the registry tests
            continue

        for suffix, value in lookups.items():
            bucket[f"{target}{suffix}"] = value
        active.append((fd, raw))

    if user_kw:
        queryset = queryset.filter(**user_kw)

    # ONE call each, pinned. See the module docstring: splitting these builds a
    # second join and lets two conditions match two different rows.
    if fs_kw:
        queryset = queryset.annotate(_latest_fs=latest_fs_id_subquery()).filter(
            financialstatus__financial_status_id=F("_latest_fs"), **fs_kw
        )
    # financial_metrics needs no pin: `uniq_fin_metrics_user` is a real UNIQUE
    # constraint on user_id in prod AND in isa_test_db, and prod's maximum rows
    # per user is 1. A plain join cannot multiply. `test_client_filters_321`
    # asserts the constraint still exists, so dropping it fails a test rather
    # than silently duplicating rows here.
    if fm_kw:
        queryset = queryset.filter(**fm_kw)
    if annotations:
        queryset = queryset.annotate(**annotations).filter(**annotation_kw)
    for q in q_objects:
        queryset = queryset.filter(q)

    return queryset, active


# --------------------------------------------------------------------------
# presentation -- the registry's third consumer
#
# The drawer's fields and the SQL both come from the registry above. So does
# what the chip bar says and which columns the table reveals, because the
# alternative is three descriptions of one filter drifting apart. Matching on
# labels in particular does not work: "Est. saving" and "Saving" are the same
# metric in different units.
# --------------------------------------------------------------------------
import logging
import re

logger = logging.getLogger(__name__)

#: Group-level sparsity, stated on the heading. Distinct from a field's own
#: `coverage`: the group note says "almost nobody is in this group at all",
#: while a field note explains one control. Without the group note a rep opens
#: Soft pull, gets nothing from seven controls, and files a bug.
GROUP_COVERAGE = {
    "Soft pull & adverse": "under 1% of clients have a soft pull on file",
    "FHA": "about 8% of clients have FHA figures",
    "Data quality": "3.6% of clients have provenance recorded; anything unpulled is modelled",
}

#: A sort chip and a drawer field can name the SAME metric in different units --
#: `highest_savings` is annual where `savingsMo` is monthly. Unmapped, both claim
#: a column and the table prints one number twice. `campaign_date` has no twin.
SORT_EQUIVALENCE = {
    "highest_savings": "savingsMo",
    "number_of_accounts": "accounts",
    "high_cc_debt": "revBal",
    "high_non_mortgage": "nonMortgage",
    "utilization": "utilization",
    "fico_620_plus": "fico",
    "fico_500_620": "fico",
}

#: At most three extra columns INCLUDING the sort column. Past that the phone
#: card layout stops working.
COLUMN_CAP = 3


@dataclass(frozen=True)
class RevealedColumn:
    key: str
    label: str
    #: The sort chip that ranks this same metric, when one exists, so chips and
    #: columns are one system rather than two. Most drawer fields have no sort
    #: chip -- SORT_CHOICES covers eight metrics out of 57 -- and those headers
    #: stay plain text. Making every field sortable means ordering on an
    #: arbitrary annotation, which is its own change.
    sort_key: str = ""


@dataclass(frozen=True)
class GroupSummary:
    name: str
    fields: tuple
    active_count: int
    open: bool
    coverage: str


def short_label(fd: FilterDef) -> str:
    """The label with its unit hint and operator word removed.

    'Available equity (min $)' becomes 'Available equity'; 'CLTV max (%)' becomes
    'CLTV'. The operator is restated by the chip, so leaving 'max' in produces
    the doubled-up "CLTV max <= 70%".
    """
    label = re.sub(r"\s*\([^)]*\)\s*$", "", fd.label)
    return re.sub(r"\s+(max|min)$", "", label, flags=re.IGNORECASE)


def _unit(fd: FilterDef) -> str:
    if "$" in fd.label:
        return "money"
    if "%" in fd.label:
        return "percent"
    return ""


def _fmt(fd: FilterDef, raw) -> str:
    unit = _unit(fd)
    try:
        number = Decimal(str(raw))
    except (InvalidOperation, TypeError, ValueError):
        return str(raw)
    if number == number.to_integral_value():
        text = f"{int(number):,}"
    else:
        text = f"{number:,}"
    if unit == "money":
        return "$" + text
    if unit == "percent":
        return text + "%"
    return text


def labels_for(fd: FilterDef) -> dict:
    """`{value: label}` for the CHIP BAR -- a different question from `options_for`.

    The options are what a rep may pick. The labels must name any value that
    reaches the chip bar, including one a saved view or a hand-built URL
    carries that the option list no longer offers.

    `level` is where the two part company: its options are the products clients
    actually hold, so `7` is not offered, but the chip for a saved view holding
    `level=7` must still read "Purchase" rather than a bare "7". Coupling the
    label to the option list would make the chip text depend on who is in the
    book, which is not what a label is.
    """
    if fd.key in ("level", "loanType"):
        from sales_app.client_types import LEVEL_TO_DISPLAY

        return {str(k): v for k, v in LEVEL_TO_DISPLAY.items()}
    return dict(options_for(fd))


def describe(fd: FilterDef, value) -> str:
    """One active field, phrased the way a person would say it.

    This is what the applied-filter bar shows, and for a field inside a collapsed
    group it is the only visible trace that the field holds a value -- and the
    only way to remove it without hunting for it.
    """
    name = short_label(fd)

    if fd.type == "range":
        lo, hi = value.get("from"), value.get("to")
        if lo not in (None, "") and hi not in (None, ""):
            if _unit(fd) == "percent":
                return name + " " + _fmt(fd, lo).rstrip("%") + chr(8211) + _fmt(fd, hi)
            return name + " " + _fmt(fd, lo) + chr(8211) + _fmt(fd, hi)
        if lo not in (None, ""):
            return name + " " + chr(8805) + " " + _fmt(fd, lo)
        return name + " " + chr(8804) + " " + _fmt(fd, hi)

    if fd.type == "number":
        operator = chr(8804) if fd.is_max else chr(8805)
        return name + " " + operator + " " + _fmt(fd, value)

    if fd.type == "toggle":
        return name

    labels = labels_for(fd)

    if fd.type == "chips":
        shown = [labels.get(str(v), str(v)) for v in value]
        return name + " " + ", ".join(shown)

    if fd.type == "text":
        return name + ' "' + str(value) + '"'

    return name + " " + labels.get(str(value), str(value))


def group_summaries(active):
    """One entry per group, in prototype order, carrying its active count.

    A group holding a value is OPEN. A filter sitting inside a collapsed group
    with no sign of it is what the chip bar exists to prevent, and applying a
    saved view onto collapsed groups reads as though it did nothing.
    """
    counts = {}
    for fd, _value in active:
        counts[fd.group] = counts.get(fd.group, 0) + 1

    out = []
    for name in GROUP_ORDER:
        fields = tuple(f for f in CLIENT_FILTERS if f.group == name)
        count = counts.get(name, 0)
        out.append(
            GroupSummary(
                name=name,
                fields=fields,
                active_count=count,
                open=count > 0,
                coverage=GROUP_COVERAGE.get(name, ""),
            )
        )
    return out


def revealed_columns(active, sort_keys):
    """`(shown, dropped)` -- the columns a filtered field earns.

    A filtered field becomes a column so a reader can see WHY each row qualified
    instead of taking the count on faith. `dropped` is returned rather than
    swallowed because a silent truncation reads as "covered everything".
    """
    duplicates = {SORT_EQUIVALENCE[k] for k in sort_keys if k in SORT_EQUIVALENCE}
    budget = COLUMN_CAP - (1 if duplicates else 0)
    sort_for_field = {v: k for k, v in SORT_EQUIVALENCE.items()}

    wanted = []
    for fd, _value in active:
        if not fd.reveal or fd.key in duplicates:
            continue
        if any(c.key == fd.key for c in wanted):
            continue
        wanted.append(
            RevealedColumn(
                key=fd.key,
                label=fd.reveal,
                sort_key=sort_for_field.get(fd.key, ""),
            )
        )

    return wanted[:budget], max(0, len(wanted) - budget)


# --------------------------------------------------------------------------
# options
# --------------------------------------------------------------------------
_THRESHOLD_OPTIONS = [("0", "None"), ("1", "1 or more"), ("2", "2 or more")]

#: The prototype's stages, kept so the disabled control shows what is coming
#: rather than an empty select that reads as broken.
DEAL_STAGES = [
    ("intake", "New"),
    ("docs", "Docs In"),
    ("underwriting", "Submitted to Underwriting"),
    ("conditional", "Conditionally Approved"),
    ("cleared", "Cleared to Close"),
    ("closed", "Closed"),
    ("purchased", "Purchased"),
]


def _distinct(model_path, column, **conditions):
    def build():
        rows = (
            _model(model_path).objects
            .filter(**conditions)
            .exclude(**{column + "__isnull": True})
            .exclude(**{column: ""})
            .values_list(column, flat=True)
            .distinct()
        )
        return [(str(v), str(v)) for v in sorted(set(rows))]

    return build


def _level_options():
    from sales_app.client_types import LEVEL_TO_DISPLAY

    return [(str(k), v) for k, v in sorted(LEVEL_TO_DISPLAY.items())]


def _level_options_in_use():
    """The products clients actually hold, not the products we sell.

    `LEVEL_TO_DISPLAY` is the product map and is right to carry Purchase; no
    client has ever had level 7, so offering it as a FILTER could only ever
    return nothing. Reading the levels from the data keeps the two questions
    apart and fixes itself the day a Purchase client exists -- rather than
    hardcoding today's book into the registry.

    Costs one `DISTINCT level` scan (~125 ms against production). See the note
    on `options_for`: every provider here runs on every Clients list page load,
    and they already total ~940 ms, of which `state` alone is ~424 ms.
    """
    from sales_app.client_types import LEVEL_TO_DISPLAY

    present = set(
        _model("sales_app.FinancialStatus").objects
        .exclude(level__isnull=True)
        .values_list("level", flat=True)
        .distinct()
    )
    return [
        (str(k), v) for k, v in sorted(LEVEL_TO_DISPLAY.items()) if k in present
    ]


def _adverse_options():
    """The kinds the model declares, which are the only kinds it can store.

    The registry used to hardcode late / collection / chargeoff. The table
    stores late_pay / collection / credit_factor, so two chips matched nothing
    and `credit_factor` -- the most common kind in production -- was not
    offered at all. Reading `Kind.choices` costs no query and cannot drift.
    """
    from sales_app.models import SoftPullAdverseItem

    return list(SoftPullAdverseItem.Kind.choices)


OPTION_PROVIDERS = {
    "state": _distinct("sales_app.Users", "state"),
    "county": _distinct("sales_app.FhaCalculation", "county_name"),
    "campaign": _distinct("sales_app.FinancialStatus", "campaign"),
    "lender": _distinct("sales_app.FinancialStatus", "lender"),
    "ficoRange": _distinct("sales_app.PreFiPrequalification", "fico_range"),
    "level": _level_options_in_use,
    # Disabled, and shown greyed with the whole product map so the control
    # reads as pending rather than broken -- so it keeps the static list.
    "loanType": _level_options,
    "household": lambda: [("linked", "Linked to a co-borrower"), ("single", "Not linked")],
    "pulled": lambda: [("yes", "Run"), ("no", "Not run")],
    "provValue": lambda: [("record", "Verified"), ("estimated", "Estimated")],
    "provMtg": lambda: [("record", "Verified"), ("estimated", "Estimated")],
    "provFico": lambda: [("record", "Verified"), ("estimated", "Estimated")],
    "adverse": _adverse_options,
    "dealStage": lambda: list(DEAL_STAGES),
    "pubRecs": lambda: list(_THRESHOLD_OPTIONS),
    "secondaryCount": lambda: [("0", "None"), ("1", "One or more"), ("2", "Two or more")],
    "latePay": lambda: list(_THRESHOLD_OPTIONS),
    "collections": lambda: [("0", "None"), ("1", "1 or more")],
}


def options_for(fd: FilterDef):
    """`[(value, label)]` for a select or chips control.

    Data-driven wherever the values are data: Salvador's ruling on Direct mailer
    is that the options ARE the campaigns we store, built from the table so a new
    campaign appears without a code change.

    Disabled filters still return options, so `dealStage` can be shown greyed
    with its stages visible -- an empty control reads as broken where a greyed one
    with a note reads as pending.
    """
    provider = OPTION_PROVIDERS.get(fd.key)
    if provider is None:
        return []
    try:
        return provider()
    except Exception:
        # A dead option list must not take the page down with it.
        logger.warning("could not build options for filter %s", fd.key)
        return []


# --------------------------------------------------------------------------
# revealed-column values
#
# A filtered field becomes a column, so the page needs each row's value for it.
# Only the rows on screen are fetched -- twelve of them -- which is the same
# thing `_annotate_users_for_sort_display` already does for the sort columns.
# --------------------------------------------------------------------------
def _latest_fs_column(column):
    """One financial_status column from the row that IS the client."""
    from sales_app.models import FinancialStatus

    return Subquery(
        FinancialStatus.objects.filter(user_id=OuterRef("pk"))
        .order_by(F("created_at").desc(nulls_last=True), "-financial_status_id")
        .values(column)[:1]
    )


def _fm_column(column):
    from sales_app.models import FinancialMetrics

    return Subquery(
        FinancialMetrics.objects.filter(user_id=OuterRef("pk")).values(column)[:1]
    )


def reveal_expression(fd: FilterDef):
    """The expression that yields this filter's value for display, or None.

    Separate from the filtering path because the two want different things: the
    filter needs something to compare against, while the column needs the value
    itself.
    """
    if fd.reveal_expr is not None:
        return fd.reveal_expr()
    if not fd.source:
        return None
    kind, payload = fd.source
    if kind == USER:
        return F(payload)
    if kind == FS:
        return _latest_fs_column(payload)
    if kind == FM:
        return _fm_column(payload)
    if kind == EXPR:
        return EXPRESSIONS[payload]()
    if kind == SIDE:
        return payload()
    return None


def format_revealed(value):
    """A column value as a person reads it.

    Formatted here rather than in the template because these columns carry both
    text (lender, county) and numbers (balances, rates), and a template filter
    chain that suits one mangles the other.
    """
    if value is None or value == "":
        return "—"
    if isinstance(value, bool):
        return "Yes" if value else "—"
    if isinstance(value, Decimal):
        if value == value.to_integral_value():
            return f"{int(value):,}"
        return f"{value.normalize():,}"
    if isinstance(value, int):
        return f"{value:,}"
    return str(value)


def attach_revealed_values(users, revealed):
    """Give each user a `revealed_values` list of `(label, display)` pairs.

    One query for the whole page. A failure here must not take the list down:
    a missing column reads as an em dash, which is honest, where a 500 is not.
    """
    users = list(users or [])
    if not users or not revealed:
        for user in users:
            user.revealed_values = []
        return users

    from sales_app.models import Users

    annotations = {}
    for column in revealed:
        fd = FILTERS_BY_KEY.get(column.key)
        if fd is None:
            continue
        expression = reveal_expression(fd)
        if expression is not None:
            annotations["_rv_" + column.key] = expression

    by_pk = {}
    if annotations:
        try:
            rows = (
                Users.objects.filter(pk__in=[u.pk for u in users])
                .annotate(**annotations)
                .values("pk", *annotations.keys())
            )
            by_pk = {row["pk"]: row for row in rows}
        except Exception:
            logger.warning("could not read revealed column values", exc_info=True)

    for user in users:
        row = by_pk.get(user.pk, {})
        user.revealed_values = [
            (column.label, format_revealed(row.get("_rv_" + column.key)))
            for column in revealed
        ]
    return users
