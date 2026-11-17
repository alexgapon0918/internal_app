"""Translate Elementix payloads into the shapes our views and scoring consume.

THIS MODULE IS THE ONLY PLACE VENDOR FIELD NAMES APPEAR. That boundary is the
whole point: when a name below turns out to be wrong, this file changes and
nothing else does. The previous version of this module was written blind
against the marketing site and every constant in it was wrong, which is
exactly the failure this header exists to prevent from recurring.

CONFIDENCE, stated per layer so a reader knows what to distrust:

  CONFIRMED (live 200 on 2026-08-14)
      the {"data": [...], "nextPage": N} envelope -- handled in client.py.

  CONFIRMED (round-tripped against live payloads on 2026-08-14)
      the person list row, the person detail object, and the entity, mortgage
      and property rows. Key names below were read off real responses.

  CONFIRMED (live 200 on 2026-08-18)
      the POST /search result row. Note it is a THIRD person-shaped row with
      its own key names: personCurrentExposure, not currentExposure; state,
      not personState. Do not reuse the PERSON_* constants here.

  CONFIRMED (live 200 on 2026-08-18)
      the full lender-graduation family (firstBankDate, firstCreditUnionDate,
      firstMortgageBankerDate, firstPrivateMoneyDate, firstAgencyDate,
      firstInsuranceCompanyDate, firstDebtFundDate, firstServicerDate,
      firstGovernmentLenderDate, firstAnyLenderDate) and ownershipCount /
      ownershipRecordCount, both read off GET /person/{id}'s body, which is
      {"person": {...}} -- not the {"data": [...]} envelope the list
      endpoints use. A supplied design read "Private money only" off a null
      firstPrivateMoneyDate; lender_graduation() below exists because of that.

  CONFIRMED (live payload on 2026-08-18: George Kartozia's Bowie mortgage)
      the MLS block (mlsSalePrice, mlsSaleStatus, mlsSaleDom, mlsRentPrice,
      mlsRentStatus) on both mortgage and property rows, and satisfactionDate
      on the mortgage row. This is the only value proxy anywhere in the feed
      -- there is no assessed or market value -- and the only rate-free
      figures derivable from it are LTV and gross rental yield. There is no
      interest rate anywhere in the schema, so a payment and therefore a DSCR
      cannot be derived; do not add one.

  EVIDENCED (recon only -- docs/superpowers/specs/2026-08-11-elementix-platform-recon.md)
      the preforeclosure row. The live account returned an empty list for
      every person tried, so those four names are still transcription rather
      than observation. Marked VERIFY_FIRST.

  UNKNOWN
      the contact-unlock record, typed as a bare `object` in their spec. It is
      absent here on purpose: this prototype spends no credits.

TWO SHAPES THAT ARE NOT WHAT THEY LOOK LIKE, both found by round-tripping:
  * mortgage.propertyAddresses is a list of OBJECTS ({id, addressFull}), not
    a list of strings.
  * money fields arrive as strings ("230743.00", "293954867"), so every
    numeric read goes through _num.

Every accessor is total -- a missing or misnamed key yields None/[] rather
than raising -- so one wrong constant degrades a column instead of 500ing the
page. VERIFY_FIRST marks names carrying more inference than transcription.
"""

from __future__ import annotations

import math

# --- Person (§2.1 of the design doc) -----------------------------------------
PERSON_ID = "id"
PERSON_NAME = "name"
# The list row calls it personState; the detail object calls it state. Both are
# read, because a person reaches this function from either endpoint.
PERSON_STATE = "personState"
PERSON_DETAIL_STATE = "state"
PERSON_PRIMARY_STATE = "primaryState"
PERSON_LOAN_COUNT = "loanCount"
PERSON_TOTAL_VOLUME = "totalVolume"
PERSON_AVG_LOAN_SIZE = "averageLoanSize"
PERSON_CURRENT_EXPOSURE = "currentExposure"
PERSON_MORTGAGE_COUNT = "mortgageCount"
PERSON_PREFORECLOSURE_COUNT = "preforeclosureCount"
PERSON_YEARS_ACTIVE = "yearsActive"
PERSON_FIRST_LOAN_DATE = "firstLoanDate"
PERSON_RECENT_12MO = "linkedMortgageCount12Mo"
PERSON_RECENT_3MO = "linkedMortgageCount3Mo"
PERSON_PREVIOUS_EXITS_3Y = "previousExits3y"
PERSON_SHORT_TERM_PCT = "shortTermLoanPct"
PERSON_ENTITIES = "entities"
PERSON_TOP_LENDERS = "topLenders"
PERSON_REGION_NAME = "regionName"
PERSON_FREQUENT_CITY = "mostFrequentMortgageCity"
PERSON_FREQUENT_COUNTY = "mostFrequentMortgageCounty"
PERSON_NAME_COMMONNESS = "nameCommonnessScore"
PERSON_IS_ATTORNEY = "isAttorneyOrTitleAgent"
PERSON_IS_SUPPORT_STAFF = "isLikelySupportStaff"
PERSON_UNLOCKED_AT = "unlockedAt"

# The lender-graduation family: dates the borrower first used each lender
# category. Undocumented on the marketing site and the most interesting thing
# in the schema -- "has outgrown hard money" is firstBankDate being set while
# firstPrivateMoneyDate is older.
PERSON_FIRST_PRIVATE_MONEY = "firstPrivateMoneyDate"
PERSON_FIRST_BANK = "firstBankDate"
PERSON_FIRST_DEBT_FUND = "firstDebtFundDate"
PERSON_FIRST_AGENCY = "firstAgencyDate"

# The full graduation family, CONFIRMED on the detail object 2026-08-18.
# "Institutional" means anything that is not private money -- a bank, a credit
# union, a mortgage banker, an agency, an insurer, a debt fund, a servicer or
# a government lender.
PERSON_FIRST_CREDIT_UNION = "firstCreditUnionDate"
PERSON_FIRST_MORTGAGE_BANKER = "firstMortgageBankerDate"
PERSON_FIRST_INSURANCE = "firstInsuranceCompanyDate"
PERSON_FIRST_SERVICER = "firstServicerDate"
PERSON_FIRST_GOVERNMENT = "firstGovernmentLenderDate"

_INSTITUTIONAL_DATE_FIELDS = (
    PERSON_FIRST_BANK,
    PERSON_FIRST_CREDIT_UNION,
    PERSON_FIRST_MORTGAGE_BANKER,
    PERSON_FIRST_AGENCY,
    PERSON_FIRST_INSURANCE,
    PERSON_FIRST_DEBT_FUND,
    PERSON_FIRST_SERVICER,
    PERSON_FIRST_GOVERNMENT,
)

# The vendor VALUE for lenderType, not a field name -- kept alongside the
# other constants because it is still vendor vocabulary a caller must match
# exactly, the same reason SEARCH_TYPE_PERSON gets a comment below.
LENDER_TYPE_PRIVATE_MONEY = "Private Money"

# private_money_share() looks at the last N recorded loans, not "the last
# three" spelled out three times.
_RECENT_LOAN_WINDOW = 3

# CONFIRMED on the detail object 2026-08-18. ownershipCount is what the person
# holds; ownershipRecordCount includes records that have ended. George: 10 and
# 13. The stat row shows both, because the gap is the exit history.
PERSON_OWNERSHIP_COUNT = "ownershipCount"
PERSON_OWNERSHIP_RECORD_COUNT = "ownershipRecordCount"

# --- Entity (§2.2) — including the provenance triple -------------------------
ENTITY_ID = "id"
ENTITY_NAME = "name"
ENTITY_STATE = "state"
ENTITY_TYPE = "entityType"
ENTITY_REGION = "primaryRegionName"
ENTITY_LATEST_TXN = "latestTransactionDate"
ENTITY_MORTGAGE_COUNT = "mortgageCount"
ENTITY_IS_PRINCIPAL = "isPrincipal"
ENTITY_SIGNER = "elementixSigner"
ENTITY_SIGNER_COUNT = "elementixSignerCount"
ENTITY_SOS_OFFICER = "sosOfficer"
ENTITY_SOS_TITLE = "sosTitle"
ENTITY_RESEARCH_LINKED = "researchLinked"
ENTITY_RESEARCH_TITLE = "researchTitle"

# --- Loan (§2.3) -------------------------------------------------------------
LOAN_ID = "id"
LOAN_AMOUNT = "mortgageAmount"
LOAN_TERM_MONTHS = "loanTermMonths"
LOAN_MATURITY = "maturityDate"
LOAN_LENDER_NAME = "lenderName"
LOAN_LENDER_TYPE = "lenderType"
LOAN_STATUS = "loanStatus"  # open | satisfied | superseded | foreclosed
_CLOSED_LOAN_STATUSES = frozenset({"satisfied", "superseded", "foreclosed"})
LOAN_PURPOSE = "loanPurpose"  # purchase | refinance | extension
LOAN_IS_BUSINESS_PURPOSE = "isBusinessPurpose"
LOAN_USE_CATEGORY = "propertyUseCategory"
LOAN_CITY = "city"
LOAN_STATE = "countyState"
LOAN_COUNTY = "countyName"
# A list of {id, addressFull} objects, NOT a list of strings.
LOAN_ADDRESSES = "propertyAddresses"
LOAN_ADDRESS_FULL = "addressFull"
LOAN_RECORDING_DATE = "recordingDate"
LOAN_SATISFACTION_DATE = "satisfactionDate"

# MLS block, CONFIRMED live 2026-08-18 on both mortgage and property rows.
# This is the only value proxy in the whole feed -- Elementix returns no
# assessed and no market value.
MLS_SALE_PRICE = "mlsSalePrice"
MLS_SALE_STATUS = "mlsSaleStatus"
MLS_SALE_DOM = "mlsSaleDom"
MLS_RENT_PRICE = "mlsRentPrice"
MLS_RENT_STATUS = "mlsRentStatus"

# --- Property (§2.4) ---------------------------------------------------------
# CONFIRMED 2026-08-18 on George Kartozia's live rows: /person/{id}/properties
# returns ownership records linked to this person's TRANSACTIONS, not
# properties they own. His 1316 Pleasant Valley Rd holding (ended 2024-10-27,
# sold for $395,000) is followed by a SECOND row for the same address whose
# grantees are the buyers who purchased it from him. `grantees` is therefore
# the deeded owner(s) of THAT ROW, which is not always George -- see
# normalize_property's `is_own_holding` below, which tells the two apart.
PROPERTY_ADDRESS = "addressFull"
PROPERTY_GRANTEES = "grantees"  # list of names; the deeded owner(s) of this row
PROPERTY_ENTITY_GRANTEES = "entityGrantees"
PROPERTY_START = "startDate"
PROPERTY_END = "endDate"
PROPERTY_USE_CATEGORY = "propertyUseCategory"
PROPERTY_FINANCING_STATUS = "financingStatus"
# There is no assessed or market value. totalConsideration is what the deed
# recorded, which is a purchase price only when the transfer was arm's length.
PROPERTY_TOTAL_CONSIDERATION = "totalConsideration"
PROPERTY_SOLD_CONSIDERATION = "soldConsideration"

# --- Distress (§2.5) — VERIFY_FIRST ------------------------------------------
# Every person tried on the live account returned an empty preforeclosure list,
# so these four are still recon transcription, not observation.
DISTRESS_RECORDING_DATE = "recordingDate"
DISTRESS_FILING_TYPE = "filingType"  # "Lis Pendens", "Notice of Trustee Sale"
DISTRESS_AMOUNT = "mortgageAmount"
DISTRESS_LENDER = "currentLender"

# --- Global search (POST /search) --------------------------------------------
# CONFIRMED live 2026-08-18. This endpoint returns people, companies AND
# addresses in one list, so entityType is not decoration -- a company row has
# no /person/{id} page and linking to one 404s.
SEARCH_ID = "id"
SEARCH_NAME = "name"
SEARCH_ENTITY_TYPE = "entityType"
SEARCH_STATE = "state"
SEARCH_CURRENT_EXPOSURE = "personCurrentExposure"
SEARCH_MORTGAGE_COUNT = "mortgageCount"
SEARCH_OWNERSHIP_COUNT = "ownershipCount"
SEARCH_DEED_COUNT = "deedCount"

# The entityType VALUE, not a field name -- companies and addresses use others.
SEARCH_TYPE_PERSON = "person"

# Provenance strength, strongest first. The signature count IS the confidence:
# x218 is near-certain, x1 is a coin flip, so the count is rendered, never hidden.
_STRENGTH_STRONGEST = "strongest"
_STRENGTH_STRONG = "strong"
_STRENGTH_WEAK = "weak"


def _get(obj, key, default=None):
    """Total accessor: a non-dict or a missing key yields ``default``."""
    if not isinstance(obj, dict):
        return default
    value = obj.get(key)
    return default if value is None else value


def _num(obj, key):
    """Numeric accessor that never raises on a vendor string like "1,200"."""
    value = _get(obj, key)
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        try:
            return float(value.replace(",", "").replace("$", "").strip())
        except ValueError:
            return None
    return None


def entity_provenance(entity: dict) -> list[dict]:
    """The provenance triple as renderable chips, strongest mechanism first.

    Returns [] when a link has no stated mechanism -- which is itself worth
    seeing, because it means we are being asked to trust an unexplained edge.
    """
    chips = []

    signer_count = _num(entity, ENTITY_SIGNER_COUNT)
    if _get(entity, ENTITY_SIGNER) or signer_count:
        count = int(signer_count) if signer_count else None
        chips.append(
            {
                "kind": "signature",
                "label": f"Signature x{count}" if count else "Signature",
                "count": count,
                "strength": _STRENGTH_STRONGEST,
            }
        )

    if _get(entity, ENTITY_SOS_OFFICER):
        title = _get(entity, ENTITY_SOS_TITLE)
        chips.append(
            {
                "kind": "sos",
                "label": f"SOS {title}" if title else "SOS Officer",
                "count": None,
                "strength": _STRENGTH_STRONG,
            }
        )

    if _get(entity, ENTITY_RESEARCH_LINKED):
        title = _get(entity, ENTITY_RESEARCH_TITLE)
        chips.append(
            {
                "kind": "research",
                "label": f"Research {title}" if title else "Research",
                "count": None,
                "strength": _STRENGTH_WEAK,
            }
        )

    return chips


def normalize_person(row: dict) -> dict:
    """One row of GET /people, or the body of GET /person/{id}."""
    entities = _get(row, PERSON_ENTITIES, []) or []
    lenders = _get(row, PERSON_TOP_LENDERS, []) or []

    return {
        "id": _get(row, PERSON_ID),
        "name": _get(row, PERSON_NAME) or "(unnamed)",
        "state": (
            _get(row, PERSON_STATE)
            or _get(row, PERSON_DETAIL_STATE)
            or _get(row, PERSON_PRIMARY_STATE)
            or ""
        ),
        "loan_count": _num(row, PERSON_LOAN_COUNT) or 0,
        # Deliberately NOT `or 0` on the three dollar figures below: a
        # missing volume/exposure fabricated as $0 reads as "no debt
        # outstanding", the same false-good-news shape _ratio() exists to
        # prevent for LTV. None reaches the template and renders an em dash.
        "total_volume": _num(row, PERSON_TOTAL_VOLUME),
        "average_loan_size": _num(row, PERSON_AVG_LOAN_SIZE),
        "current_exposure": _num(row, PERSON_CURRENT_EXPOSURE),
        "mortgage_count": _num(row, PERSON_MORTGAGE_COUNT) or 0,
        "preforeclosure_count": _num(row, PERSON_PREFORECLOSURE_COUNT) or 0,
        "years_active": _num(row, PERSON_YEARS_ACTIVE),
        "first_loan_date": _get(row, PERSON_FIRST_LOAN_DATE),
        "recent_12mo": _num(row, PERSON_RECENT_12MO) or 0,
        "recent_3mo": _num(row, PERSON_RECENT_3MO) or 0,
        "previous_exits_3y": _num(row, PERSON_PREVIOUS_EXITS_3Y) or 0,
        "short_term_pct": _num(row, PERSON_SHORT_TERM_PCT),
        "entity_count": len(entities) if isinstance(entities, list) else 0,
        "entity_names": [
            _get(e, ENTITY_NAME) for e in entities if _get(e, ENTITY_NAME)
        ]
        if isinstance(entities, list)
        else [],
        "top_lenders": [
            {"name": _get(l, "name"), "volume": _num(l, "totalVolume")}
            for l in lenders
            if isinstance(l, dict) and _get(l, "name")
        ],
        "region": _get(row, PERSON_REGION_NAME),
        "frequent_city": _get(row, PERSON_FREQUENT_CITY),
        "frequent_county": _get(row, PERSON_FREQUENT_COUNTY),
        # Data-quality flags. Rendered rather than filtered on: an attorney or
        # title agent looks like a prolific investor and is not one, and we
        # want that visible in the prototype instead of silently dropped.
        "is_attorney_or_title": bool(_get(row, PERSON_IS_ATTORNEY, False)),
        "is_likely_support_staff": bool(_get(row, PERSON_IS_SUPPORT_STAFF, False)),
        "name_commonness": _num(row, PERSON_NAME_COMMONNESS),
        # graduated_to_bank -- a bare bool(firstBankDate) -- used to live here,
        # answering the same question lender_graduation() answers correctly,
        # sitting unused on the same dict as "graduation" once both templates
        # stopped reading it. Deleted rather than left as a loaded gun.
        "first_private_money_date": _get(row, PERSON_FIRST_PRIVATE_MONEY),
        "first_bank_date": _get(row, PERSON_FIRST_BANK),
        "unlocked_at": _get(row, PERSON_UNLOCKED_AT),
        "ownership_count": _num(row, PERSON_OWNERSHIP_COUNT) or 0,
        "ownership_record_count": _num(row, PERSON_OWNERSHIP_RECORD_COUNT) or 0,
        "graduation": lender_graduation(row),
    }


_GRADUATION_LABELS = {
    "graduated": "Graduated to institutional debt",
    "institutional_from_start": "Institutional from the start",
    "private_only": "Private money only",
    "no_history": "No lender history on file",
}


def lender_graduation(person: dict) -> dict:
    """Has this borrower moved off private money onto institutional debt?

    ``person`` is the RAW vendor object -- GET /person/{id}'s body (or a
    /people list row), BEFORE normalize_person. It is read here off the
    first*Date family using the raw firstPrivateMoneyDate / firstBankDate /
    etc. keys, not any normalized key. Passing a normalize_person() output
    silently returns "no_history" for everyone, because none of those raw
    keys survive normalization.

    Four states, read off the first*Date family rather than guessed. The
    supplied design showed "Private money only" for a borrower who had never
    taken private money at all, which is what this function exists to
    prevent.

    Non-string or empty-string dates are treated as absent, not compared --
    the vendor's own contract is YYYY-MM-DD strings, and a malformed value is
    grounds for distrust, not for a TypeError on the page.

    Equal first-institutional and first-private-money dates count as
    "institutional_from_start", not "graduated": "graduated" is a claim about
    movement (institutional came LATER), and an equal date does not support
    that claim -- it is at best a same-day data artifact, so the function
    declines to call it a graduation.
    """
    raw_private = _get(person, PERSON_FIRST_PRIVATE_MONEY)
    private = raw_private if isinstance(raw_private, str) and raw_private else None

    institutional_dates = sorted(
        d
        for f in _INSTITUTIONAL_DATE_FIELDS
        for d in [_get(person, f)]
        if isinstance(d, str) and d
    )
    first_institutional = institutional_dates[0] if institutional_dates else None

    if private and first_institutional:
        status = (
            "graduated"
            if first_institutional > private
            else "institutional_from_start"
        )
    elif private:
        status = "private_only"
    elif first_institutional:
        status = "institutional_from_start"
    else:
        status = "no_history"

    return {
        "status": status,
        "label": _GRADUATION_LABELS[status],
        "first_private_money_date": private,
        "first_institutional_date": first_institutional,
    }


def private_money_share(loans: list[dict] | None) -> float | None:
    """Share of the last three RECORDED loans taken from private money.

    ``loans`` is the OUTPUT of normalize_loans() -- normalized rows with
    "date" and "lender_type" keys -- NOT raw vendor mortgage rows. Raw rows
    have neither key, so this silently returns 0.0 for everyone (every "in"
    check fails, which looks exactly like "no private money" -- precisely the
    flattering false negative this function exists to prevent), rather than
    raising, which is why the contract has to be stated rather than trusted.

    None -- not 0.0 -- when there are fewer than three loans. A 0% that
    really means "not enough history" renders as "no private money", which is
    a different and more flattering claim than the data supports.
    """
    rows = [l for l in (loans or []) if isinstance(l, dict)]
    if len(rows) < _RECENT_LOAN_WINDOW:
        return None
    recent = sorted(rows, key=lambda l: str(l.get("date") or ""), reverse=True)[
        :_RECENT_LOAN_WINDOW
    ]
    private = sum(
        1 for l in recent if (l.get("lender_type") or "") == LENDER_TYPE_PRIVATE_MONEY
    )
    return private / len(recent)


def normalize_entity(row: dict) -> dict:
    return {
        "id": _get(row, ENTITY_ID),
        "name": _get(row, ENTITY_NAME) or "(unnamed entity)",
        "state": _get(row, ENTITY_STATE) or "",
        "entity_type": _get(row, ENTITY_TYPE) or "",
        "region": _get(row, ENTITY_REGION),
        "latest_transaction": _get(row, ENTITY_LATEST_TXN),
        "mortgage_count": _num(row, ENTITY_MORTGAGE_COUNT) or 0,
        "is_principal": bool(_get(row, ENTITY_IS_PRINCIPAL, False)),
        "provenance": entity_provenance(row),
    }


def _ratio(numerator, denominator) -> float | None:
    """None unless both sides are real, finite, and strictly positive.

    Deliberately not `or 0`. A missing input rendering as 0% LTV reads as good
    news rather than as missing data. Total, like every other accessor in this
    module: a stray vendor string, a negative number, the string "0" (truthy,
    so it would otherwise slip a falsy check), or a NaN all degrade to None
    rather than raising or fabricating a figure.

    A ZERO NUMERATOR IS ALSO None, not 0.0, and that is the point rather than
    an oversight. Both callers divide a quantity that cannot legitimately be
    zero: a mortgage of $0 is not a loan at 0% LTV, and a rent of $0 is not a
    property yielding 0% -- each means the vendor gave us nothing. Returning
    0.0 would put the most flattering possible number on screen for the case
    where we know the least.
    """
    try:
        numerator = float(numerator)
        denominator = float(denominator)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(numerator) or not math.isfinite(denominator):
        return None
    if numerator <= 0 or denominator <= 0:
        return None
    return numerator / denominator


def _mls_block(row: dict) -> dict:
    sale_price = _num(row, MLS_SALE_PRICE)
    rent_price = _num(row, MLS_RENT_PRICE)
    return {
        "mls_sale_price": sale_price,
        "mls_sale_status": _get(row, MLS_SALE_STATUS) or "",
        "mls_sale_dom": _num(row, MLS_SALE_DOM),
        "mls_rent_price": rent_price,
        "mls_rent_status": _get(row, MLS_RENT_STATUS) or "",
        # Annualised gross rent over sale price. A cap-rate proxy, not a cap
        # rate: there are no expenses in this feed.
        "gross_yield": _ratio(
            rent_price * 12 if rent_price else None, sale_price
        ),
    }


def normalize_loan(row: dict) -> dict:
    mls = _mls_block(row)
    satisfied = _get(row, LOAN_SATISFACTION_DATE)
    status = _get(row, LOAN_STATUS) or ""

    return {
        "id": _get(row, LOAN_ID),
        "amount": _num(row, LOAN_AMOUNT) or 0,
        "date": _get(row, LOAN_RECORDING_DATE),
        "maturity": _get(row, LOAN_MATURITY),
        "term_months": _num(row, LOAN_TERM_MONTHS),
        "lender_name": _get(row, LOAN_LENDER_NAME) or "",
        # No loan-program field exists anywhere in their schema -- no DSCR,
        # bridge, or fix-and-flip classification. lenderType == "Private Money"
        # is the vendor's own stated proxy ("DSCR, RTL, Hard Money, etc.").
        "lender_type": _get(row, LOAN_LENDER_TYPE) or "",
        "status": status,
        "purpose": _get(row, LOAN_PURPOSE) or "",
        "is_business_purpose": bool(_get(row, LOAN_IS_BUSINESS_PURPOSE, False)),
        "use_category": _get(row, LOAN_USE_CATEGORY) or "",
        "city": _get(row, LOAN_CITY) or "",
        "state": _get(row, LOAN_STATE) or "",
        "county": _get(row, LOAN_COUNTY) or "",
        "addresses": _address_strings(_get(row, LOAN_ADDRESSES, []) or []),
        "satisfaction_date": satisfied,
        # Two independent signals of closure, both consulted, so neither can
        # contradict the other on the same row: satisfactionDate is the
        # strongest signal when present, and loanStatus covers the rows that
        # never got a satisfaction date but were superseded or foreclosed.
        "is_open": not satisfied and status.lower() not in _CLOSED_LOAN_STATUSES,
        # LTV against the MLS sale price. There is no DSCR here and there must
        # not be: the feed carries no interest rate, so no payment can be
        # derived without inventing one.
        "ltv": _ratio(_num(row, LOAN_AMOUNT), mls["mls_sale_price"]),
        **mls,
    }


def _address_strings(addresses) -> list[str]:
    """propertyAddresses is a list of {id, addressFull} objects. An earlier
    version of this file assumed strings and silently dropped every address --
    so plain strings are tolerated too rather than assumed away."""
    out = []
    for item in addresses or []:
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict):
            full = item.get(LOAN_ADDRESS_FULL)
            if full:
                out.append(full)
    return out


def _name_key(value) -> str:
    """Collapse a name to a comparable key: upper-cased, whitespace-squashed.

    Total -- a non-string, None, or empty value yields "" rather than
    raising, so a malformed grantee entry degrades the match instead of
    500ing the page.
    """
    return " ".join(str(value or "").split()).upper()


def normalize_property(row: dict, owner_name_keys: set[str] | None = None) -> dict:
    """``owner_name_keys`` must already be run through ``_name_key`` -- this
    function does not re-key it. Pass raw names here (e.g. "George Kartozia")
    and every match silently fails, because the grantees on the row are keyed
    but the set being compared against is not. Callers normally get this set
    from ``normalize_properties``, which does the keying; call this function
    directly with pre-keyed names only.
    """
    owners = _get(row, PROPERTY_GRANTEES, []) or []
    entity_owners = _get(row, PROPERTY_ENTITY_GRANTEES, []) or []
    names = [n for n in list(owners) + list(entity_owners) if isinstance(n, str)]

    # /person/{id}/properties returns ownership records linked to this person's
    # TRANSACTIONS, not properties they own -- the row created by the buyer who
    # purchased from them appears here too. None when we have no names to
    # compare against: "we cannot tell" is not the same claim as "not theirs".
    if owner_name_keys:
        is_own_holding = any(_name_key(n) in owner_name_keys for n in names)
    else:
        is_own_holding = None

    return {
        "address": _get(row, PROPERTY_ADDRESS) or "",
        "owner": ", ".join(names),
        "start_date": _get(row, PROPERTY_START),
        "end_date": _get(row, PROPERTY_END),
        "use_category": _get(row, PROPERTY_USE_CATEGORY) or "",
        "financing_status": _get(row, PROPERTY_FINANCING_STATUS) or "",
        "is_own_holding": is_own_holding,
        # Recorded consideration, not an appraisal. Labelled as such on the
        # page so nobody reads it as market value -- Elementix returns none.
        "consideration": (
            _num(row, PROPERTY_TOTAL_CONSIDERATION)
            or _num(row, PROPERTY_SOLD_CONSIDERATION)
        ),
        **_mls_block(row),
    }


def normalize_distress(row: dict) -> dict:
    return {
        "date": _get(row, DISTRESS_RECORDING_DATE),
        "filing_type": _get(row, DISTRESS_FILING_TYPE) or "",
        "amount": _num(row, DISTRESS_AMOUNT),
        "lender": _get(row, DISTRESS_LENDER) or "",
    }


def normalize_search_result(row: dict) -> dict:
    """One row of POST /search.

    highlightedName is deliberately NOT read. It carries vendor-supplied
    <mark> markup, and the only safe thing to do with third-party HTML is not
    to render it.
    """
    return {
        "id": _get(row, SEARCH_ID),
        "name": _get(row, SEARCH_NAME) or "(unnamed)",
        "state": _get(row, SEARCH_STATE) or "",
        # Not `or 0`: a missing exposure would otherwise read as "no debt
        # outstanding" instead of "not returned".
        "current_exposure": _num(row, SEARCH_CURRENT_EXPOSURE),
        "mortgage_count": _num(row, SEARCH_MORTGAGE_COUNT) or 0,
        "ownership_count": _num(row, SEARCH_OWNERSHIP_COUNT) or 0,
        "deed_count": _num(row, SEARCH_DEED_COUNT) or 0,
    }


def normalize_people(rows) -> list[dict]:
    return [normalize_person(r) for r in (rows or []) if isinstance(r, dict)]


def normalize_entities(rows) -> list[dict]:
    return [normalize_entity(r) for r in (rows or []) if isinstance(r, dict)]


def normalize_loans(rows) -> list[dict]:
    return [normalize_loan(r) for r in (rows or []) if isinstance(r, dict)]


def normalize_properties(rows, owner_names=None) -> list[dict]:
    # Filtered AFTER keying, not before: a whitespace-only name is truthy
    # going in but keys to "", and an unfiltered "" would match a malformed
    # "" grantee on the row -- a false "his holding" out of two absences.
    keys = {key for n in (owner_names or []) if (key := _name_key(n))}
    return [
        normalize_property(r, keys or None) for r in (rows or []) if isinstance(r, dict)
    ]


def owner_names_for(person: dict, entities) -> list[str]:
    """Every name that would legitimately grant this person's OWN holdings:
    their own name plus every entity they are linked to.

    Exists so callers outside this module (source.py) never need to reach
    into PERSON_NAME / ENTITY_NAME directly -- those are vendor field names,
    and this module is the only place vendor field names appear.
    """
    names = [_get(person, PERSON_NAME)]
    names += [_get(e, ENTITY_NAME) for e in (entities or []) if isinstance(e, dict)]
    return [n for n in names if n]


def normalize_distresses(rows) -> list[dict]:
    return [normalize_distress(r) for r in (rows or []) if isinstance(r, dict)]


def normalize_search_results(rows) -> tuple[list[dict], int]:
    """Returns (people, hidden_count).

    Non-person matches are reported rather than silently dropped: the page
    renders "N company or address match(es) hidden", which is information,
    where an unexplained short list is not. entityType DOES distinguish a
    company from an address -- a single int deliberately does not carry that
    split, because the copy above is honest for both and the only caller
    would destructure a breakdown it never uses.

    The entityType comparison is case-normalized as cheap insurance, not
    because a casing change has been observed. /search returns "person"
    lowercase on the one live 200 we have; no other casing has been seen, and
    the entity endpoint's values are unverified (our fixtures invent "LLC" and
    "Corporation"; the recon records the field name only). Normalizing costs
    nothing, and the downside if the vendor ever shifts is not a degraded
    column but "0 results" on a page that looks like it worked.

    A row that fails isinstance(dict) is not a person either, so it is counted
    as hidden too: hidden + len(people) always equals len(rows).
    """
    people, hidden = [], 0
    for row in rows or []:
        if not isinstance(row, dict):
            hidden += 1
            continue
        if str(_get(row, SEARCH_ENTITY_TYPE, "")).strip().lower() != SEARCH_TYPE_PERSON:
            hidden += 1
            continue
        people.append(normalize_search_result(row))
    return people, hidden


# --- QUARANTINE: the superseded CSV-handoff trial harness ---------------------
# Everything below belongs to the original vendor-trial design, where we would
# export a cohort as a file and score a returned file. That is not how the API
# works -- matching is POST /match/person, one person per call, no batch
# variant -- so this path is superseded by the live client above.
#
# It is kept, rather than deleted, because run_elementix_trial.py and
# test_elementix_mapping.py still import it. THE FOUR CONSTANTS BELOW ARE
# UNVERIFIED GUESSES from before the platform recon and are very likely wrong;
# do not copy them into new code, and do not trust a score produced through
# this path until they have been checked against a real payload.
_TRIAL_RESULTS_PATH = ("results",)
_TRIAL_REF_FIELD = "ref"
_TRIAL_MATCHED_PATH = ("match", "found")
_TRIAL_ENTITIES_PATH = ("entities",)
_TRIAL_EMAILS_PATH = ("contact", "emails")
_TRIAL_PHONES_PATH = ("contact", "phones")


def _dig(obj, path, default=None):
    """Walk a nested dict path, returning ``default`` the moment it breaks."""
    current = obj
    for key in path:
        if not isinstance(current, dict) or key not in current:
            return default
        current = current[key]
    return current if current is not None else default


def _trial_entity_names(record) -> list[str]:
    """Accept either [{"name": "X"}] or a plain ["X"]."""
    names = []
    for entity in _dig(record, _TRIAL_ENTITIES_PATH, []) or []:
        if isinstance(entity, dict):
            name = entity.get(ENTITY_NAME)
        else:
            name = entity
        if name:
            names.append(name)
    return names


def normalize_responses(payload: dict, ref_map: dict[str, int]) -> dict[int, dict]:
    """SUPERSEDED. Map a raw trial payload to ``{our_user_id: normalized_match}``.

    Refs we did not submit are dropped rather than trusted -- a response we
    cannot tie back to a submitted user is not gradable.
    """
    normalized: dict[int, dict] = {}

    for record in _dig(payload, _TRIAL_RESULTS_PATH, []) or []:
        if not isinstance(record, dict):
            continue
        user_id = ref_map.get(record.get(_TRIAL_REF_FIELD))
        if user_id is None:
            continue

        normalized[user_id] = {
            "matched": bool(_dig(record, _TRIAL_MATCHED_PATH, False)),
            "entities": _trial_entity_names(record),
            "emails": list(_dig(record, _TRIAL_EMAILS_PATH, []) or []),
            "phones": list(_dig(record, _TRIAL_PHONES_PATH, []) or []),
        }

    return normalized
