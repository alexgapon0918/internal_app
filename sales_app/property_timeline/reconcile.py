"""Deed records vs the credit bureau: where they agree, where they don't.

Measured on 2026-09-16 against 794 stored payloads. Three findings shaped
every rule below:

  * There is NO source of truth. Where the two describe different loans, the
    deed is newer 26 times and the bureau 24. A fixed vendor ranking is a
    coin flip, so nothing here ranks vendors. The tiebreak is an ARBITER --
    the balance still owed, a number NEITHER vendor supplied.
  * Disagreement is ENTITY-level, not field-level. Amount and date fail
    together 50 times and apart once. Resolve WHICH loan before comparing any
    field, or you manufacture conflicts by comparing a refinance against a
    purchase loan.
  * Dates almost never match exactly (20 of 342 same-day) but 68% land inside
    45 days -- the deed records the signing, the bureau the booking, mean gap
    18 days. Money is the opposite: 84.5% exact. So dates get a tolerance and
    money does not.

"Agree" and "nothing to compare" are kept strictly apart. Lender is
comparable for only 122 of 707 clients; rendering the other 585 as agreement
would be a lie the page tells every day.
"""

import re
from datetime import date, datetime

# Days between a deed's signing date and the bureau's booking date that still
# describe one event. 68% of comparable pairs land inside this.
DATE_TOLERANCE_DAYS = 45

# A deed carries eighths (6.375); mortgage_current_rate is Decimal(15,2) and
# can only hold 6.38. Equality would call every eighth a conflict.
RATE_TOLERANCE = 0.01

# An original loan cannot sit far below the balance still owed. The guard
# that generalises: it took below-half-balance from 44 to 0.
BALANCE_PLAUSIBILITY = 0.5

# Beyond a year apart these are different loans, not one loan recorded twice.
# Past this, fall back to the purchase-loan heuristic rather than forcing a
# match onto whatever happens to be nearest.
MAX_ENTITY_MATCH_DAYS = 365

PURCHASE_KINDS = ("purchase_loan",)
LIEN_KINDS = ("purchase_loan", "refinance", "second")


def parse_date(value):
    """A date from either source, or None. Never raises.

    THE single date parser for this feature -- display.py imports it rather
    than keeping its own. That is deliberate: if the page could read a date
    this function could not, it would print two tidy dates side by side for
    a pair the system never actually compared.

    original_loan_date is a CharField and really does hold things like
    "20190702.0" -- a YYYYMMDD integer that went through a float on the way
    in. That is a format, not a corruption, so it is read rather than
    discarded. An unparseable date is NOT a conflict -- it is a fact we
    cannot compare, and saying otherwise flags clients for a formatting bug.
    """
    if isinstance(value, (date, datetime)):
        return value.date() if isinstance(value, datetime) else value
    text = (str(value) if value is not None else "").strip()[:10]
    # The float artifact only. A bare trailing "." or any other suffix is
    # left alone so this cannot quietly truncate something it misread.
    compact = re.sub(r"\.0+$", "", text)
    # %m/%d/%Y before %d/%m/%Y deliberately: this is US county deed data, so
    # an ambiguous "03/04/2012" is March 4th, not April 3rd. %Y%m%d is tried
    # last and only against the de-floated text; strptime still rejects an
    # impossible day, so an 8-digit number that is not a date stays unread.
    for text_in, pattern in (
        (text, "%Y-%m-%d"),
        (text, "%m/%d/%Y"),
        (text, "%d/%m/%Y"),
        (compact, "%Y%m%d"),
    ):
        try:
            return datetime.strptime(text_in, pattern).date()
        except ValueError:
            continue
    return None


def _number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _finding(field, deed, bureau_value, verdict, why):
    return {
        "field": field,
        "deed": deed,
        "bureau": bureau_value,
        "verdict": verdict,
        "why": why,
    }


def _pick_deed_loan(events, bureau_data):
    """Which deed loan is the bureau talking about?

    MONEY FIRST, THEN DATE. That order is the whole point, and it follows
    from this module's own measurements: money matches exactly 84.5% of the
    time, dates only 20 of 342 same-day. An exact amount match is therefore
    the strongest entity evidence available, and a date is the weakest.

    Getting this backwards picks the wrong loan and then reports a conflict
    that does not exist. Client 157683 is the case that forced the order:
    a $100,000 HELOC dated the very day the bureau names, against a
    $249,158 purchase loan matching the bureau's amount TO THE DOLLAR. On
    date alone the HELOC wins, and the arbiter then announces that $100,000
    cannot support a $219,865 balance -- a manufactured conflict, on the
    right client, for the wrong loan.

    Order:
      1. Liens whose amount matches the bureau's to the cent. One -> done;
         several -> the nearest of those by date.
      2. Otherwise nearest by date, if inside MAX_ENTITY_MATCH_DAYS.
      3. Otherwise the purchase loan, because original_loan_amount is what
         the bureau calls it.
      4. Otherwise liens[0] -- the first in event order, which is the OLDEST
         only because build_timeline guarantees events arrive oldest-first;
         this function does not sort them itself.
    """
    liens = [e for e in events if e["kind"] in LIEN_KINDS and e["mine"]]
    if not liens:
        return None

    wanted = parse_date(bureau_data.get("original_loan_date"))

    def nearest_of(candidates):
        dated = [e for e in candidates if parse_date(e["date"])]
        if not (wanted and dated):
            return None
        return min(dated, key=lambda e: abs((parse_date(e["date"]) - wanted).days))

    # 1. Exact money. Not a tolerance: a near-miss is a different loan, and
    # rounding to the cent is the same comparison _compare_amount makes.
    amount = _number(bureau_data.get("original_loan_amount"))
    if amount is not None:
        exact = [
            e for e in liens
            if _number(e["amount"]) is not None
            and round(_number(e["amount"]), 2) == round(amount, 2)
        ]
        if len(exact) == 1:
            return exact[0]
        if exact:
            return nearest_of(exact) or exact[0]

    # 2. Date, but only if it lands close enough to be one event.
    nearest = nearest_of(liens)
    if nearest and abs((parse_date(nearest["date"]) - wanted).days) <= MAX_ENTITY_MATCH_DAYS:
        return nearest

    purchase = [e for e in liens if e["kind"] in PURCHASE_KINDS]
    return (purchase or liens)[0]


def _compare_amount(deed_loan, bureau_data):
    deed_amount = _number(deed_loan["amount"]) if deed_loan else None
    bureau_amount = _number(bureau_data.get("original_loan_amount"))
    if deed_amount is None or bureau_amount is None:
        return _finding(
            "original_loan_amount",
            deed_amount,
            bureau_amount,
            "not_comparable",
            "only one source has an original loan amount",
        )
    # Exact to the cent, deliberately -- 84.5% of the book matches exactly,
    # so a mismatch is real signal. int() truncation used to hide sub-dollar
    # gaps (362051.90 and 362051.10 both floor to 362051); round() does not.
    if round(deed_amount, 2) == round(bureau_amount, 2):
        return _finding(
            "original_loan_amount", deed_amount, bureau_amount, "agree", "identical"
        )

    # The arbiter: a figure neither vendor supplied.
    balance = _number(bureau_data.get("mortgage_overall_balance"))
    # is not None, not truthiness: a real $0 balance (a paid-off mortgage) is
    # falsy but still a legitimate arbiter -- floor would just be $0.
    if balance is not None:
        floor = balance * BALANCE_PLAUSIBILITY
        deed_ok = deed_amount >= floor
        bureau_ok = bureau_amount >= floor
        if deed_ok and not bureau_ok:
            return _finding(
                "original_loan_amount",
                deed_amount,
                bureau_amount,
                "deed_wins",
                f"${bureau_amount:,.0f} cannot support a ${balance:,.0f} balance",
            )
        if bureau_ok and not deed_ok:
            return _finding(
                "original_loan_amount",
                deed_amount,
                bureau_amount,
                "bureau_wins",
                f"${deed_amount:,.0f} cannot support a ${balance:,.0f} balance",
            )
    return _finding(
        "original_loan_amount",
        deed_amount,
        bureau_amount,
        "unresolved",
        "both figures are possible; no arbiter separates them",
    )


def _compare_date(deed_loan, bureau_data):
    deed_date = parse_date(deed_loan["date"]) if deed_loan else None
    bureau_date = parse_date(bureau_data.get("original_loan_date"))
    if deed_date is None or bureau_date is None:
        return _finding(
            "original_loan_date",
            deed_loan["date"] if deed_loan else None,
            bureau_data.get("original_loan_date"),
            "not_comparable",
            "one of the two dates is missing or unreadable",
        )
    gap = abs((deed_date - bureau_date).days)
    if gap <= DATE_TOLERANCE_DAYS:
        return _finding(
            "original_loan_date",
            deed_date.isoformat(),
            bureau_date.isoformat(),
            "agree",
            f"{gap} days apart -- signing vs booking, not a conflict",
        )
    return _finding(
        "original_loan_date",
        deed_date.isoformat(),
        bureau_date.isoformat(),
        "differ",
        f"{gap} days apart -- too far to be the same event",
    )


def _compare_rate(deed_loan, bureau_data):
    """0.000 is the vendor's unknown, not a free mortgage.

    315 of 707 stored rows hold it. Rendering "0.00%" to a client is the bug
    this guard exists to stop.
    """
    deed_rate = _number(deed_loan.get("interest_rate")) if deed_loan else None
    if not deed_rate:
        deed_rate = None
    bureau_rate = _number(bureau_data.get("mortgage_current_rate"))
    if not bureau_rate:
        bureau_rate = None
    if deed_rate is None or bureau_rate is None:
        return _finding(
            "mortgage_rate",
            deed_rate,
            bureau_rate,
            "not_comparable",
            "a rate of zero means the vendor does not know it",
        )
    if abs(deed_rate - bureau_rate) <= RATE_TOLERANCE:
        return _finding(
            "mortgage_rate",
            deed_rate,
            bureau_rate,
            "agree",
            "within rounding -- the bureau stores two decimals, deeds carry eighths",
        )
    return _finding("mortgage_rate", deed_rate, bureau_rate, "differ", "different rates")


def reconcile(timeline, bureau_data):
    """Compare a built timeline against the bureau's figures.

    bureau_data is a plain dict of FinancialStatus fields, not the model, so
    this stays pure and testable without a database.
    """
    events = timeline.get("events") or []
    mine = [e for e in events if e["mine"]]
    has_bureau = any(
        bureau_data.get(key) is not None
        for key in ("original_loan_amount", "original_loan_date", "mortgage_overall_balance")
    )

    open_liens = [e for e in mine if e["kind"] in LIEN_KINDS and e.get("open")]
    # int, always -- including a genuine $0. A client whose deed liens sum to
    # nothing is a real fact ("no lien on the deed explains this balance"),
    # not the same thing as having no deed data at all (see the no_data
    # return below, where this is deliberately overridden back to None).
    open_liens_total = int(sum(_number(e["amount"]) or 0 for e in open_liens))
    balance = _number(bureau_data.get("mortgage_overall_balance"))
    # Can go negative when deed liens exceed the bureau's balance -- a stale
    # bureau balance, or a deed lien already paid down. Reported as-is, not
    # clamped: the sign itself is the signal.
    residue = int(balance - open_liens_total) if balance is not None else None

    if not mine:
        return {
            "status": "no_data",
            "findings": [],
            "open_liens_total": None,
            "residue": None,
            "deed_loan": None,
        }
    if not has_bureau:
        return {
            "status": "not_comparable",
            "findings": [],
            "open_liens_total": open_liens_total,
            "residue": None,
            "deed_loan": None,
        }

    # Entity first, fields second.
    deed_loan = _pick_deed_loan(mine, bureau_data)
    findings = [
        _compare_amount(deed_loan, bureau_data),
        _compare_date(deed_loan, bureau_data),
        _compare_rate(deed_loan, bureau_data),
    ]

    verdicts = {f["verdict"] for f in findings}
    if verdicts & {"differ", "deed_wins", "bureau_wins", "unresolved"}:
        status = "differ"
    elif "agree" in verdicts:
        status = "agree"
    else:
        status = "not_comparable"

    return {
        "status": status,
        "findings": findings,
        "open_liens_total": open_liens_total,
        "residue": residue,
        "deed_loan": deed_loan,
    }
