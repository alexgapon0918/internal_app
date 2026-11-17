"""The internal API's OpenAPI 3.1 document, served at /internal/schema/.

Written by hand rather than generated (drf-spectacular would bring Django REST
framework and about ten more hash-pinned dependencies for six views). The
contract tests keep it honest: every response the tests produce is validated
against this document, and every route in urls.py must appear here.

The shapes pinned here are the ones the V3 app reads (its mock Django,
api/dev-server/djangoMock.js, and djangoMap.js). Engine dicts (userData,
financialData, calculatedData) are open objects: every key the engine
produces is passed through, and only the keys the app depends on are
required.
"""

NUMBER_OR_NULL = {"type": ["number", "null"]}
STRING_OR_NULL = {"type": ["string", "null"]}
INTEGER_OR_NULL = {"type": ["integer", "null"]}

ERROR = {
    "type": "object",
    "required": ["error"],
    "properties": {
        "error": {"type": "string"},
        "code": {"type": "string"},
        "field": {"type": "string"},
    },
}

USER_ROW = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "user_id",
        "first_name",
        "middle_name",
        "last_name",
        "email",
        "phone_number",
        "birth_date",
        "address",
        "city",
        "state",
        "zip_code",
        "fico",
        "do_not_call",
    ],
    "properties": {
        "user_id": {"type": "integer"},
        "first_name": STRING_OR_NULL,
        "middle_name": STRING_OR_NULL,
        "last_name": STRING_OR_NULL,
        "email": STRING_OR_NULL,
        "phone_number": STRING_OR_NULL,
        "birth_date": {
            "type": ["string", "null"],
            "description": "YYYY-MM. Django stores the month only (YYYYMM). "
            "PATCH accepts YYYY-MM-DD, YYYY-MM, YYYYMM or MM/YYYY.",
        },
        "address": STRING_OR_NULL,
        "city": STRING_OR_NULL,
        "state": STRING_OR_NULL,
        "zip_code": STRING_OR_NULL,
        "fico": INTEGER_OR_NULL,
        "do_not_call": {"type": "boolean"},
    },
}

FINANCIAL_STATUS_ROW = {
    "type": ["object", "null"],
    "additionalProperties": False,
    "description": "The newest financial_status row (the one the client page "
    "shows), or null when the client has none.",
    "required": [
        "user_id",
        "level",
        "home_market_value",
        "property_taxes",
        "purchase_date",
        "purchase_price",
        "mortgage_overall_balance",
        "mortgage_current_rate",
        "lender",
        "financial_status_id",
    ],
    "properties": {
        "user_id": {"type": "integer"},
        "level": {
            "type": ["integer", "null"],
            "description": "1 VA cash-out, 2 IRRRL, 3 FHA, 4 second lien, 5 DSCR, "
            "6 conventional, 7 purchase, 8 cash-out (general).",
        },
        "home_market_value": NUMBER_OR_NULL,
        "property_taxes": NUMBER_OR_NULL,
        "purchase_date": {"type": ["string", "null"], "description": "YYYY-MM-DD"},
        "purchase_price": NUMBER_OR_NULL,
        "mortgage_overall_balance": NUMBER_OR_NULL,
        "mortgage_current_rate": {
            "type": ["number", "null"],
            "description": "A percent, as stored (5.75).",
        },
        "lender": STRING_OR_NULL,
        "financial_status_id": {"type": "integer", "description": "Read-only."},
    },
}

HOUSEHOLD = {
    "type": ["object", "null"],
    "description": "Set when the client is linked into a household (two files).",
    "required": ["householdId", "memberUserIds"],
    "properties": {
        "householdId": {"type": "integer"},
        "memberUserIds": {"type": "array", "items": {"type": "integer"}},
        "anchorUserId": {"type": "integer"},
        "bothPulled": {"type": "boolean"},
    },
}

CLIENT_ROWS = {
    "type": "object",
    "additionalProperties": False,
    "required": ["user", "financialStatus", "household"],
    "properties": {
        "user": USER_ROW,
        "financialStatus": FINANCIAL_STATUS_ROW,
        "household": HOUSEHOLD,
    },
}

CLIENT_PATCH = {
    "type": "object",
    "additionalProperties": False,
    "description": "Only the columns that changed. user_id and financial_status_id "
    "are read-only; any other column is a 400 naming it.",
    "properties": {
        "user": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                k: v for k, v in USER_ROW["properties"].items() if k != "user_id"
            },
        },
        "financialStatus": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                k: v
                for k, v in FINANCIAL_STATUS_ROW["properties"].items()
                if k not in ("user_id", "financial_status_id")
            },
        },
    },
}

TERM_OPTION = {
    "type": "object",
    "required": [
        "months",
        "ratePct",
        "monthlyPI",
        "monthlyTotal",
        "totalInterest",
        "totalPaid",
        "payoffDate",
        "aprPct",
    ],
    "properties": {
        "months": {"type": "integer"},
        "ratePct": {"type": "number"},
        "monthlyPI": {"type": "number"},
        "monthlyTotal": {"type": "number"},
        "totalInterest": {"type": "number"},
        "totalPaid": {"type": "number"},
        "payoffDate": {"type": "string"},
        "aprPct": NUMBER_OR_NULL,
    },
}

FIFTEEN_YEAR = {
    "type": "object",
    "description": "The client page's 15-year option panel (scenario_15yr.py).",
    "required": ["available"],
    "properties": {
        "available": {"type": "boolean"},
        "reason": STRING_OR_NULL,
        "loanAmount": {"type": "number"},
        "homeValue": NUMBER_OR_NULL,
        "monthlyEscrow": {"type": "number"},
        "firstPaymentDate": {"type": "string"},
        "offer": TERM_OPTION,
        "fifteen": TERM_OPTION,
        "rateAdjustmentPct": {"type": "number"},
        "interestSaved": {"type": "number"},
        "extraPerMonth": {"type": "number"},
        "yearsSooner": {"type": ["number", "null"]},
        "affordability": {
            "type": "object",
            "required": [
                "state",
                "message",
                "limitPct",
                "dtiOfferPct",
                "dtiFifteenPct",
            ],
            "properties": {
                "state": {"type": "string"},
                "message": STRING_OR_NULL,
                "limitPct": {"type": "number"},
                "dtiOfferPct": NUMBER_OR_NULL,
                "dtiFifteenPct": NUMBER_OR_NULL,
            },
        },
        "milestones": {
            "type": "array",
            "items": {
                "type": "object",
                "required": [
                    "year",
                    "offerBalance",
                    "fifteenBalance",
                    "offerEquity",
                    "fifteenEquity",
                ],
                "properties": {
                    "year": {"type": "integer"},
                    "offerBalance": {"type": "number"},
                    "fifteenBalance": {"type": "number"},
                    "offerEquity": NUMBER_OR_NULL,
                    "fifteenEquity": NUMBER_OR_NULL,
                },
            },
        },
        "isFha": {"type": "boolean"},
    },
}

# The engine's calculatedData keys the V3 app reads (djangoMock.js figuresFor).
# Values are null where the engine cannot quote (a missing input).
CALCULATED_DATA = {
    "type": "object",
    "description": "services.py UserFinancialStatus.to_dict()['calculatedData'], "
    "every key. Rates are fractions. effectiveRateWithGoodLoan is the page's "
    "rounded value as a fraction (0.0562), null where the page says N/A.",
    "required": [
        "newLoanAmountGoodLoan",
        "newRateGoodLoan",
        "baseGoodloanRate",
        "estimatedAPR",
        "newPaymentGoodLoanNoEscrow",
        "estimatedMonthlyEscrow",
        "newMortgagePaymentGoodLoan",
        "totalMonthlyPayment",
        "paymentReduction",
        "totalMortgageBalance",
        "totalMortgagePayment",
        "fhaMonthlyMip",
        "vaFundingFee",
        "effectiveRateWithGoodLoan",
    ],
    "properties": {
        "newLoanAmountGoodLoan": NUMBER_OR_NULL,
        "newRateGoodLoan": NUMBER_OR_NULL,
        "baseGoodloanRate": NUMBER_OR_NULL,
        "estimatedAPR": NUMBER_OR_NULL,
        "newPaymentGoodLoanNoEscrow": NUMBER_OR_NULL,
        "estimatedMonthlyEscrow": NUMBER_OR_NULL,
        "newMortgagePaymentGoodLoan": NUMBER_OR_NULL,
        "totalMonthlyPayment": NUMBER_OR_NULL,
        "paymentReduction": NUMBER_OR_NULL,
        "totalMortgageBalance": NUMBER_OR_NULL,
        "totalMortgagePayment": NUMBER_OR_NULL,
        "fhaMonthlyMip": NUMBER_OR_NULL,
        "vaFundingFee": NUMBER_OR_NULL,
        "effectiveRateWithGoodLoan": NUMBER_OR_NULL,
    },
}

FINANCIAL_DATA = {
    "type": "object",
    "description": "services.py to_dict()['financialData'], every key, with "
    "financialStatusId the displayed row's id.",
    "required": ["homeMarketValue", "financialStatusId"],
    "properties": {
        "homeMarketValue": NUMBER_OR_NULL,
        "financialStatusId": {"type": "integer"},
    },
}

USER_DATA = {
    "type": "object",
    "description": "services.py to_dict()['userData'], every key. Always the "
    "person asked about, even when the figures are the household's.",
    "required": ["userId"],
    "properties": {"userId": {"type": "integer"}},
}

FIGURE_SET_PROPERTIES = {
    "level": INTEGER_OR_NULL,
    "financialStatusId": {"type": "integer"},
    "financialData": FINANCIAL_DATA,
    "calculatedData": CALCULATED_DATA,
    "fifteenYear": FIFTEEN_YEAR,
    "rateDifference": {
        "type": ["number", "null"],
        "description": "Blended rate today minus the effective rate, in "
        "percentage points (the page's rate-reduction figure).",
    },
}

CALCULATED = {
    "type": "object",
    "required": ["userId", "available"],
    "description": "available=false (with reason) when the client has no "
    "financial record; otherwise every other key below is present.",
    "properties": {
        "userId": {"type": "integer"},
        "available": {"type": "boolean"},
        "reason": {"type": "string"},
        "scope": {
            "type": "string",
            "enum": ["client", "household"],
            "description": "household: the client is linked and the figures "
            "are the Household page's (the dominant profile).",
        },
        "userData": USER_DATA,
        **FIGURE_SET_PROPERTIES,
        "household": HOUSEHOLD,
        "ownFile": {
            "type": ["object", "null"],
            "description": "With scope=household: this person's own file's "
            "figures. Null otherwise.",
            "required": list(FIGURE_SET_PROPERTIES),
            "properties": FIGURE_SET_PROPERTIES,
        },
    },
}

PRICING_REQUEST = {
    "type": "object",
    "required": ["portalUserId", "loanAmount", "ltv"],
    "properties": {
        "portalUserId": {"type": "integer"},
        "loanAmount": {"type": "number", "description": "Dollars, the 1003's note."},
        "ltv": {"type": "number", "description": "A fraction (0.92)."},
        "fico": {
            "type": ["integer", "null"],
            "description": "Null takes no FICO tier, as the engine does.",
        },
    },
}

PRICING_RESPONSE = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "rate",
        "baseRate",
        "baseRateSource",
        "product",
        "adjustments",
        "discountPoints",
        "quotedRate",
        "ficoKnown",
        "unavailableReason",
    ],
    "properties": {
        "rate": {
            "type": ["number", "null"],
            "description": "calculate_new_rate(), a fraction. Null when the "
            "client has no base rate (see unavailableReason).",
        },
        "baseRate": NUMBER_OR_NULL,
        "baseRateSource": {
            "type": ["string", "null"],
            "enum": ["client", "fha", "product", None],
        },
        "product": STRING_OR_NULL,
        "adjustments": {
            "type": ["array", "null"],
            "items": {
                "type": "object",
                "required": ["reason", "rate"],
                "properties": {
                    "reason": {"type": "string"},
                    "rate": {"type": "number"},
                },
            },
        },
        "discountPoints": {
            "type": "null",
            "description": "Django has no points rule yet.",
        },
        "quotedRate": {
            "type": ["number", "null"],
            "description": "The Loan Officer's quoted rate on file, a fraction. "
            "Never replaces rate.",
        },
        "ficoKnown": {"type": "boolean"},
        "unavailableReason": STRING_OR_NULL,
    },
}

REP = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "id",
        "username",
        "email",
        "firstName",
        "lastName",
        "isStaff",
        "isSuperuser",
    ],
    "properties": {
        "id": {"type": "integer"},
        "username": {"type": "string"},
        "email": STRING_OR_NULL,
        "firstName": STRING_OR_NULL,
        "lastName": STRING_OR_NULL,
        "isStaff": {"type": "boolean"},
        "isSuperuser": {"type": "boolean"},
    },
}

TOKEN_REQUEST = {
    "type": "object",
    "required": ["password", "otp"],
    "properties": {
        "username": {"type": "string", "description": "Or send email instead."},
        "email": {"type": "string"},
        "password": {"type": "string"},
        "otp": {
            "type": "string",
            "description": "A current code from the authenticator set up for the portal.",
        },
    },
}

TOKEN_RESPONSE = {
    "type": "object",
    "additionalProperties": False,
    "required": ["token", "tokenType", "expiresAt", "expiresIn", "rep"],
    "properties": {
        "token": {"type": "string"},
        "tokenType": {"type": "string", "enum": ["Bearer"]},
        "expiresAt": {"type": "integer", "description": "Epoch seconds."},
        "expiresIn": {"type": "integer", "description": "Seconds."},
        "rep": REP,
    },
}

CLIENT_LIST = {
    "type": "object",
    "additionalProperties": False,
    "required": ["results"],
    "properties": {"results": {"type": "array", "items": CLIENT_ROWS}},
}


def _ref(name):
    return {"$ref": f"#/components/schemas/{name}"}


def _json(name, description="OK"):
    return {
        "description": description,
        "content": {"application/json": {"schema": _ref(name)}},
    }


# --- God View (GV-08..11) ----------------------------------------------------

_ID_NAME = {
    "type": ["object", "null"],
    "additionalProperties": False,
    "required": ["id", "name"],
    "properties": {"id": {"type": "integer"}, "name": STRING_OR_NULL},
}

STALL = {
    "type": ["object", "null"],
    "description": "Null for Closed and Ended, which are never stalled.",
    "additionalProperties": False,
    "required": ["limitDays", "businessDays", "confirmed", "stalled"],
    "properties": {
        "limitDays": {"type": "integer"},
        "businessDays": {"type": "boolean"},
        "confirmed": {
            "type": "boolean",
            "description": "False for a PRD default nobody has confirmed yet.",
        },
        "stalled": {"type": "boolean", "description": "daysInStage > limitDays."},
    },
}

PROSPECT_CARD = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "opportunityId",
        "clientId",
        "borrowerName",
        "product",
        "productLabel",
        "stage",
        "stageLabel",
        "stageEnteredAt",
        "createdAt",
        "daysInStage",
        "stall",
        "endedReason",
        "owner",
        "broker",
    ],
    "properties": {
        "opportunityId": {"type": "string", "description": "Opportunity.public_id."},
        "clientId": {
            "type": ["integer", "null"],
            "description": "users.user_id of the file the rep works (portalUserId).",
        },
        "borrowerName": STRING_OR_NULL,
        "product": STRING_OR_NULL,
        "productLabel": STRING_OR_NULL,
        "stage": {"type": "string"},
        "stageLabel": {"type": "string"},
        "stageEnteredAt": {"type": "string", "description": "ISO 8601, UTC."},
        "createdAt": {"type": "string"},
        "daysInStage": {
            "type": "integer",
            "description": "Business days when the stage's limit is in business days.",
        },
        "stall": STALL,
        "endedReason": {
            "type": ["string", "null"],
            "enum": [None, "suspended", "denied", "withdrawn"],
        },
        "owner": _ID_NAME,
        "broker": _ID_NAME,
    },
}

PIPELINE_COLUMN = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "stage",
        "label",
        "purchaseOnly",
        "count",
        "stalledCount",
        "redactedCount",
        "cards",
    ],
    "properties": {
        "stage": {"type": "string"},
        "label": {"type": "string"},
        "purchaseOnly": {"type": "boolean"},
        "count": {"type": "integer", "description": "Every file in scope and filters."},
        "stalledCount": {"type": "integer"},
        "redactedCount": {
            "type": "integer",
            "description": "Lender only: files counted but not listed (not yet submitted).",
        },
        "cards": {
            "type": "array",
            "items": _ref("ProspectCard"),
            "description": "Longest in stage first, up to `limit`.",
        },
        "byReason": {
            "type": "object",
            "description": "Ended only: suspended / denied / withdrawn counts.",
        },
    },
}

_OPTION_LIST = {
    "type": "array",
    "items": {
        "type": "object",
        "additionalProperties": False,
        "required": ["id", "name"],
        "properties": {"id": {"type": "integer"}, "name": STRING_OR_NULL},
    },
}

PIPELINE = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "role",
        "redactsBorrowers",
        "asOf",
        "filters",
        "options",
        "total",
        "columns",
        "ended",
    ],
    "properties": {
        "role": {
            "type": ["string", "null"],
            "description": "The caller's PlatformRole; null = no role, and nothing is shown.",
        },
        "redactsBorrowers": {"type": "boolean"},
        "asOf": {"type": "string"},
        "filters": {"type": "object"},
        "options": {
            "type": "object",
            "additionalProperties": False,
            "required": ["brokers", "reps", "products"],
            "properties": {
                "brokers": _OPTION_LIST,
                "reps": _OPTION_LIST,
                "products": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["value", "label"],
                        "properties": {
                            "value": {"type": "string"},
                            "label": {"type": "string"},
                        },
                    },
                },
            },
        },
        "total": {"type": "integer"},
        "columns": {"type": "array", "items": _ref("PipelineColumn")},
        "ended": _ref("PipelineColumn"),
    },
}

TIMELINE = {
    "type": "object",
    "additionalProperties": False,
    "required": ["opportunity", "dashboardOpens", "events"],
    "properties": {
        "opportunity": _ref("ProspectCard"),
        "dashboardOpens": {
            "type": "object",
            "additionalProperties": False,
            "required": ["count", "first", "last"],
            "properties": {
                "count": {"type": "integer"},
                "first": STRING_OR_NULL,
                "last": STRING_OR_NULL,
            },
        },
        "events": {
            "type": "array",
            "description": "Newest first: exactly the opportunity's StageEvent rows.",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "stage",
                    "stageLabel",
                    "source",
                    "sourceLabel",
                    "reason",
                    "occurredAt",
                    "receivedAt",
                ],
                "properties": {
                    "stage": {"type": "string"},
                    "stageLabel": {"type": "string"},
                    "source": {"type": "string"},
                    "sourceLabel": {"type": "string"},
                    "reason": STRING_OR_NULL,
                    "occurredAt": {"type": "string"},
                    "receivedAt": {"type": "string"},
                },
            },
        },
    },
}


# --- Borrower DSCR dashboard (EXSTNGIMPL-399) --------------------------------
# Closed objects throughout: this response reaches a borrower, so a key that
# is not listed here is a leak, and the contract test fails on it. The
# verdict route (qualifies / provisional / ...) is never one of them.


def _closed(properties, nullable=False):
    return {
        "type": ["object", "null"] if nullable else "object",
        "additionalProperties": False,
        "required": list(properties),
        "properties": properties,
    }


def _numbers(*names):
    return {name: NUMBER_OR_NULL for name in names}


BOOLEAN = {"type": "boolean"}
BOOLEAN_OR_NULL = {"type": ["boolean", "null"]}

DSCR_DEBT_ROW = _closed(
    {
        "category": STRING_OR_NULL,
        "subcategory": STRING_OR_NULL,
        "lender": STRING_OR_NULL,
        **_numbers("balance", "payment", "rate"),
    }
)


def _debt_bucket(*numbers, counts=("count",)):
    return _closed(
        {
            **{name: {"type": "integer"} for name in counts},
            **_numbers(*numbers),
            "rows": {"type": "array", "items": DSCR_DEBT_ROW},
        }
    )


DSCR_PROPERTY = _closed(
    {
        "address": STRING_OR_NULL,
        "is_primary": BOOLEAN_OR_NULL,
        "property_type": STRING_OR_NULL,
        **_numbers(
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
        ),
        "debt_service_basis": STRING_OR_NULL,
    }
)

DSCR_PLAN_PROPERTY = _closed(
    {
        "address": STRING_OR_NULL,
        "kind": STRING_OR_NULL,
        "label": STRING_OR_NULL,
        "hard_money": BOOLEAN_OR_NULL,
        "ratio_assumed": BOOLEAN_OR_NULL,
        "interest_only": BOOLEAN_OR_NULL,
        **_numbers(
            "value",
            "lien",
            "rent",
            "units",
            "ltv_cap",
            "ltv",
            "loan",
            "rate",
            "rate_pct",
            "payment",
            "closing_costs",
            "points",
            "net_cash",
            "dscr_ratio",
            "term_months",
        ),
    }
)

DSCR_SCENARIO = _closed(
    {
        "summary": STRING_OR_NULL,
        "unmet": STRING_OR_NULL,
        "unmet_note": STRING_OR_NULL,
        **_numbers(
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
        ),
        "tax_deduction": {"type": ["object", "null"]},
        "cleared": _debt_bucket("balance", "payment"),
        "left": _debt_bucket("balance", "payment"),
        "properties": {"type": "array", "items": DSCR_PLAN_PROPERTY},
    }
)

DSCR_PROJECTION = {
    "type": ["object", "null"],
    "description": "available false carries only `reason` (not_priced or "
    "not_computed), which the page words for a borrower.",
    "additionalProperties": False,
    "required": ["available"],
    "properties": {
        "available": BOOLEAN,
        "reason": {"type": "string", "enum": ["not_priced", "not_computed"]},
        "fico": INTEGER_OR_NULL,
        "fico_missing_assumed_640": BOOLEAN_OR_NULL,
        "dscr_ratio_assumed": BOOLEAN_OR_NULL,
        "objective": STRING_OR_NULL,
        "escrow_basis": STRING_OR_NULL,
        "entity_held": {
            "type": ["boolean", "null"],
            "description": "Null while unknown; the entity card shows only on true.",
        },
        **_numbers(
            "ltv_cap",
            "hard_money_term_months",
            "hard_money_points",
            "requested_cash",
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
        ),
        "current": _closed(
            _numbers(
                "door_service",
                "debt_payment",
                "total_payment",
                "total_balance",
                "cash_flow",
                "weighted_rate",
            )
        ),
        "expansion": {"type": ["object", "null"]},
        "capacity": {"type": ["object", "null"]},
        "debt_to_clear": _debt_bucket("balance", "payment", "personal_balance"),
        "max_cash": DSCR_SCENARIO,
        "debt_payoff": DSCR_SCENARIO,
        "rate_term": DSCR_SCENARIO,
    },
}

DSCR_DASHBOARD = {
    "type": "object",
    "description": "enabled false (the switch is off) carries nothing else.",
    "additionalProperties": False,
    "required": ["enabled"],
    "properties": {
        "enabled": BOOLEAN,
        "portfolio": _closed(
            {
                "door_count": {"type": "integer"},
                **_numbers(
                    "total_value",
                    "total_equity",
                    "total_available_equity",
                    "total_loan_balance",
                    "door_value",
                    "door_equity",
                    "door_available_equity",
                    "door_loan_balance",
                    "gross_rent",
                ),
                **{
                    f"doors_missing_{name}": {"type": "integer"}
                    for name in ("value", "rent", "payment", "escrow")
                },
                "properties": {"type": "array", "items": DSCR_PROPERTY},
            },
            nullable=True,
        ),
        "debts": _closed(
            {
                "personal": _debt_bucket(
                    "balance",
                    "payment",
                    "weighted_rate",
                    counts=("count", "missing_rate_count"),
                ),
                "business": _debt_bucket(
                    "balance",
                    "payment",
                    "weighted_rate",
                    counts=("count", "missing_rate_count"),
                ),
                **_numbers("total_balance", "total_payment"),
            }
        ),
        "coverage": _closed(
            {
                "available": BOOLEAN,
                "basis": STRING_OR_NULL,
                **_numbers(
                    "ratio",
                    "gross_rent",
                    "debt_service",
                    "door_count",
                    "doors_counted",
                    "doors_excluded",
                    "doors_missing_rent",
                    "doors_missing_payment",
                    "doors_missing_escrow",
                ),
            },
            nullable=True,
        ),
        "door_cash_out": NUMBER_OR_NULL,
        "projection": DSCR_PROJECTION,
        "summary": _closed(
            {
                "doors": {"type": "integer"},
                **_numbers(
                    "gross_rent",
                    "mortgage_payments",
                    "net_of_mortgages",
                    "retained",
                    "consumer_debt_payment",
                ),
            },
            nullable=True,
        ),
    },
}


_ERRORS = {
    "400": _json("Error", "Bad input; `field` names it where there is one."),
    "401": _json("Error", "A rep token that is invalid or expired; sign in again."),
    "403": _json(
        "Error",
        "No credentials, a wrong service token, or a write " "with the service token.",
    ),
    "404": _json("Error", "No such client (or one this caller may not see)."),
}
_AUTH = [{"repToken": []}, {"serviceToken": []}]
_USER_ID = {
    "name": "user_id",
    "in": "path",
    "required": True,
    "schema": {"type": "integer"},
    "description": "users.user_id (the app's portalUserId).",
}

SCHEMAS = {
    "Error": ERROR,
    "UserRow": USER_ROW,
    "FinancialStatusRow": FINANCIAL_STATUS_ROW,
    "Household": HOUSEHOLD,
    "ClientRows": CLIENT_ROWS,
    "ClientList": CLIENT_LIST,
    "ClientPatch": CLIENT_PATCH,
    "Calculated": CALCULATED,
    "FifteenYear": FIFTEEN_YEAR,
    "PricingRequest": PRICING_REQUEST,
    "PricingResponse": PRICING_RESPONSE,
    "TokenRequest": TOKEN_REQUEST,
    "TokenResponse": TOKEN_RESPONSE,
    "Rep": REP,
    "ProspectCard": PROSPECT_CARD,
    "PipelineColumn": PIPELINE_COLUMN,
    "Pipeline": PIPELINE,
    "Timeline": TIMELINE,
    "DscrDashboard": DSCR_DASHBOARD,
}

# path -> method -> response schema name, for the contract tests.
RESPONSES = {
    ("/internal/token", "post"): "TokenResponse",
    ("/internal/token/refresh/", "post"): "TokenResponse",
    ("/internal/me/", "get"): "Rep",
    ("/internal/clients/", "get"): "ClientList",
    ("/internal/clients/{user_id}/", "get"): "ClientRows",
    ("/internal/clients/{user_id}/", "patch"): "ClientRows",
    ("/internal/clients/{user_id}/calculated/", "get"): "Calculated",
    ("/internal/clients/{user_id}/dscr/", "get"): "DscrDashboard",
    ("/internal/pricing/rate/", "post"): "PricingResponse",
    ("/internal/pipeline/", "get"): "Pipeline",
    ("/internal/opportunities/{opportunity_id}/timeline/", "get"): "Timeline",
}


def document():
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "GoodLoan internal API",
            "version": "1.0.0",
            "description": "internal_sales_app's JSON API for the rep app "
            "(GoodLoan-Desktop-and-Mobile-App, ADR 0008). Django owns client "
            "data and every figure; the app computes nothing.",
        },
        "servers": [{"url": "/"}],
        "components": {
            "securitySchemes": {
                "repToken": {
                    "type": "http",
                    "scheme": "bearer",
                    "description": "From POST /internal/token. Reads and writes; "
                    "Django scopes what the rep sees.",
                },
                "serviceToken": {
                    "type": "apiKey",
                    "in": "header",
                    "name": "X-GoodLoan-Service-Token",
                    "description": "INTERNAL_API_SECRET. Server-to-server reads only.",
                },
            },
            "schemas": SCHEMAS,
        },
        "security": _AUTH,
        "paths": {
            "/internal/token": {
                "post": {
                    "summary": "Sign a rep in: password + authenticator code -> rep token.",
                    "security": [],
                    "requestBody": {
                        "content": {
                            "application/json": {"schema": _ref("TokenRequest")}
                        }
                    },
                    "responses": {
                        "200": _json("TokenResponse"),
                        "400": _ERRORS["400"],
                        "401": _json("Error", "Wrong username, password or code."),
                        "403": _json("Error", "The rep has no authenticator set up."),
                        "429": _json("Error", "Too many failed sign-ins."),
                    },
                }
            },
            "/internal/token/refresh/": {
                "post": {
                    "summary": "A fresh rep token, never past 12 hours from sign-in.",
                    "security": [{"repToken": []}],
                    "responses": {"200": _json("TokenResponse"), "401": _ERRORS["401"]},
                }
            },
            "/internal/me/": {
                "get": {
                    "summary": "The signed-in rep.",
                    "security": [{"repToken": []}],
                    "responses": {
                        "200": _json("Rep"),
                        "401": _ERRORS["401"],
                        "403": _ERRORS["403"],
                    },
                }
            },
            "/internal/clients/": {
                "get": {
                    "summary": "Several clients' rows. Unknown ids are left out.",
                    "parameters": [
                        {
                            "name": "ids",
                            "in": "query",
                            "required": True,
                            "schema": {"type": "string"},
                            "description": "Comma-separated user_ids, up to 500.",
                        }
                    ],
                    "responses": {
                        "200": _json("ClientList"),
                        **{k: _ERRORS[k] for k in ("400", "401", "403")},
                    },
                }
            },
            "/internal/clients/{user_id}/": {
                "parameters": [_USER_ID],
                "get": {
                    "summary": "One client's users row and newest financial_status row.",
                    "responses": {
                        "200": _json("ClientRows"),
                        **{k: _ERRORS[k] for k in ("401", "403", "404")},
                    },
                },
                "patch": {
                    "summary": "Write the changed columns (rep token only). Each "
                    "change is a ClientFieldEdit, screen goodloan_app.",
                    "security": [{"repToken": []}],
                    "requestBody": {
                        "content": {"application/json": {"schema": _ref("ClientPatch")}}
                    },
                    "responses": {"200": _json("ClientRows"), **_ERRORS},
                },
            },
            "/internal/clients/{user_id}/calculated/": {
                "parameters": [_USER_ID],
                "get": {
                    "summary": "The engine's figures, as the client page (or, for a "
                    "linked client, the Household page) shows them. No vendor call.",
                    "responses": {
                        "200": _json("Calculated"),
                        **{k: _ERRORS[k] for k in ("401", "403", "404")},
                    },
                },
            },
            "/internal/clients/{user_id}/dscr/": {
                "parameters": [_USER_ID],
                "get": {
                    "summary": "A DSCR client's own dashboard figures, for the "
                    "borrower's page on goodloan.ai (EXSTNGIMPL-399): the DSCR "
                    "page's figures without the verdict route or rep-only text. "
                    "{enabled: false} while the borrower_dscr_dashboard switch "
                    "is off.",
                    "responses": {
                        "200": _json("DscrDashboard"),
                        **{k: _ERRORS[k] for k in ("401", "404")},
                        "403": _json(
                            "Error",
                            "No credentials or a wrong service token; or code "
                            "not_dscr, a client who is not DSCR level.",
                        ),
                        "500": _json("Error", "code engine_error; logged."),
                    },
                },
            },
            "/internal/pricing/rate/": {
                "post": {
                    "summary": "calculate_new_rate on the app's loan amount, LTV and FICO.",
                    "requestBody": {
                        "content": {
                            "application/json": {"schema": _ref("PricingRequest")}
                        }
                    },
                    "responses": {"200": _json("PricingResponse"), **_ERRORS},
                }
            },
            "/internal/pipeline/": {
                "get": {
                    "summary": "God View: stage columns, counts and cards in the "
                    "signed-in user's scope (GV-08, GV-10, GV-11). Rep token only.",
                    "security": [{"repToken": []}],
                    "parameters": [
                        {
                            "name": n,
                            "in": "query",
                            "required": False,
                            "schema": sch,
                            "description": d,
                        }
                        for n, sch, d in (
                            ("broker", {"type": "integer"}, "BrokerCompany id."),
                            (
                                "rep",
                                {"type": "integer"},
                                "BrokerRep id (the file's owner).",
                            ),
                            (
                                "product",
                                {"type": "string"},
                                "Opportunity product, e.g. va_cash_out.",
                            ),
                            (
                                "createdFrom",
                                {"type": "string", "format": "date"},
                                "Created on or after.",
                            ),
                            (
                                "createdTo",
                                {"type": "string", "format": "date"},
                                "Created on or before.",
                            ),
                            ("stalled", {"type": "boolean"}, "Stalled files only."),
                            (
                                "stage",
                                {"type": "string"},
                                "List cards for this column only.",
                            ),
                            (
                                "limit",
                                {"type": "integer"},
                                "Cards per column, default 50, max 500.",
                            ),
                        )
                    ],
                    "responses": {
                        "200": _json("Pipeline"),
                        **{k: _ERRORS[k] for k in ("400", "401", "403")},
                    },
                }
            },
            "/internal/opportunities/{opportunity_id}/timeline/": {
                "parameters": [
                    {
                        "name": "opportunity_id",
                        "in": "path",
                        "required": True,
                        "schema": {"type": "string", "format": "uuid"},
                        "description": "Opportunity.public_id (a card's opportunityId).",
                    }
                ],
                "get": {
                    "summary": "God View: one prospect's stage events, newest first, "
                    "with their sources and the borrower's dashboard opens (GV-09).",
                    "security": [{"repToken": []}],
                    "responses": {
                        "200": _json("Timeline"),
                        "401": _ERRORS["401"],
                        "403": _ERRORS["403"],
                        "404": _json(
                            "Error",
                            "No such prospect, or not one this user may see by name.",
                        ),
                    },
                },
            },
            "/internal/schema/": {
                "get": {
                    "summary": "This document.",
                    "security": [],
                    "responses": {"200": {"description": "OpenAPI 3.1 JSON"}},
                }
            },
        },
    }
