"""The two sources, fact by fact -- the table in the 09-17 mock.

reconcile.py answers one hard question: WHICH deed loan is the bureau
talking about, and do the three loan fields agree. This module answers a
broader and shallower one -- for each of eight facts a rep reads aloud,
what does each source say, and in a word, do they agree?

It deliberately does NOT re-implement reconcile. The three loan rows come
straight from reconcile's findings, so the page can never show one verdict
here and a different one there. The other five are simple field-vs-field
comparisons that need no entity resolution.

The verdict column is back, in English. It was removed on 2026-09-17
(2bd0c42b) because the raw strings -- deed_wins, not_comparable -- read as
internal jargon next to the facts themselves. The complaint was the
vocabulary, not the column: two bare numbers side by side make a rep do the
comparison in their head on every row, and "9% apart" is the thing they
actually want to know. So the column returns saying what it means.

"Agree" and "only one source has this" stay strictly apart, as everywhere
else in this feature. Lender is comparable for 122 of 707 clients; showing
the other 585 as agreement would be a lie the page tells every day.
"""

from sales_app.property_timeline import display
from sales_app.property_timeline.reconcile import (
    DATE_TOLERANCE_DAYS,
    RATE_TOLERANCE,
    _number,
    parse_date,
)

# Below this the gap gets named ("9% apart"); at or above it the gap is
# large enough that naming it adds nothing a rep needs -- $56,000 against
# $362,051 is not "84% apart", it is a different loan. Set so the mock's own
# rows land where they do: home value 9% apart is named, balance owed 41%
# apart is not.
MATERIAL_GAP = 0.25

# What a rep calls each source. Not "bureau" and "deed": the mock's wording
# is what the sales floor says out loud.
CREDIT = "Credit file"
DEED = "Title & deed"

BLANK_TEXT = "(blank)"

# verdict key -> (English, dot class). Kept together so a new verdict cannot
# be added with no colour, or a colour with no words.
VERDICTS = {
    "agree": "Agree, exactly",
    "near": None,        # filled in with the gap, e.g. "Agree -- 22 days apart"
    "apart": None,       # filled in with the gap, e.g. "9% apart"
    "conflict": "Conflict",
    "credit_only": f"{CREDIT} only",
    "deed_only": "Deed only",
    "neither": "Neither source",
}


def _fact(label, credit, deed, kind, verdict, verdict_text):
    return {
        "label": label,
        "credit": credit,
        "deed": deed,
        "kind": kind,
        "credit_display": _show(credit, kind),
        "deed_display": _show(deed, kind),
        "verdict": verdict,
        "verdict_text": verdict_text,
    }


def _show(value, kind):
    """One cell, printed to suit its kind.

    An empty string is NOT the same as None and does not print as an em
    dash. The bureau's lender field being present and blank is a fact about
    our data -- the hole the book email fell through -- and a rep who sees
    "(blank)" knows to go looking, where an em dash reads as "not
    applicable here".
    """
    if value is None:
        return display.BLANK
    if isinstance(value, str) and not value.strip():
        return BLANK_TEXT
    if kind == "money":
        return display.money(value)
    if kind == "date":
        return display.pretty_date(value)
    if kind == "rate":
        return display.rate(value)
    return str(value)


def _present(value):
    """Present means "the source told us something", not "is truthy".

    A real $0 balance on a paid-off mortgage is a fact. An empty string is
    not -- the field exists and holds nothing.
    """
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return True


def _one_sided(label, credit, deed, kind):
    """The verdict when only one source has the fact, or neither."""
    has_credit, has_deed = _present(credit), _present(deed)
    if has_credit and has_deed:
        return None
    if has_credit:
        return _fact(label, credit, deed, kind, "credit_only", VERDICTS["credit_only"])
    if has_deed:
        return _fact(label, credit, deed, kind, "deed_only", VERDICTS["deed_only"])
    return _fact(label, credit, deed, kind, "neither", VERDICTS["neither"])


def _compare_money(label, credit, deed):
    one = _one_sided(label, credit, deed, "money")
    if one:
        return one
    a, b = _number(credit), _number(deed)
    if a is None or b is None:
        return _fact(label, credit, deed, "money", "neither", VERDICTS["neither"])
    # Exact to the cent, as reconcile does: 84.5% of the book matches
    # exactly, so a mismatch is real signal rather than noise.
    if round(a, 2) == round(b, 2):
        return _fact(label, credit, deed, "money", "agree", VERDICTS["agree"])
    # Relative to the LARGER figure, so the gap cannot exceed 100% and the
    # number means the same thing whichever source happens to be bigger.
    larger = max(abs(a), abs(b))
    gap = abs(a - b) / larger if larger else 1.0
    if gap < MATERIAL_GAP:
        return _fact(label, credit, deed, "money", "apart", f"{gap * 100:.0f}% apart")
    return _fact(label, credit, deed, "money", "conflict", VERDICTS["conflict"])


def _compare_date(label, credit, deed):
    one = _one_sided(label, credit, deed, "date")
    if one:
        return one
    a, b = parse_date(credit), parse_date(deed)
    if a is None or b is None:
        # Both sources spoke; we simply cannot read one of them. That is not
        # a conflict and must not be shown as one.
        return _fact(label, credit, deed, "date", "neither", "Cannot compare")
    days = abs((a - b).days)
    if days == 0:
        return _fact(label, credit, deed, "date", "agree", VERDICTS["agree"])
    if days <= DATE_TOLERANCE_DAYS:
        # The deed records the signing, the bureau the booking. Mean gap 18
        # days. This is agreement, and saying so in the same breath as the
        # number is what stops a rep treating it as a discrepancy.
        return _fact(
            label, credit, deed, "date", "near", f"Agree — {days} days apart"
        )
    return _fact(label, credit, deed, "date", "conflict", f"{days:,} days apart")


def _compare_rate(label, credit, deed):
    # 0.000 is the vendor's unknown, not a free mortgage -- 315 of 707 rows
    # hold it. Normalise before deciding whether the source spoke at all.
    credit = credit if _number(credit) else None
    deed = deed if _number(deed) else None
    one = _one_sided(label, credit, deed, "rate")
    if one:
        return one
    a, b = _number(credit), _number(deed)
    if abs(a - b) <= RATE_TOLERANCE:
        return _fact(label, credit, deed, "rate", "agree", VERDICTS["agree"])
    return _fact(label, credit, deed, "rate", "conflict", VERDICTS["conflict"])


def _compare_text(label, credit, deed):
    one = _one_sided(label, credit, deed, "text")
    if one:
        return one
    if str(credit).strip().upper() == str(deed).strip().upper():
        return _fact(label, credit, deed, "text", "agree", VERDICTS["agree"])
    return _fact(label, credit, deed, "text", "conflict", VERDICTS["conflict"])


# reconcile's verdict vocabulary -> this table's. deed_wins/bureau_wins are
# still conflicts to a reader: the two sources disagree and an arbiter broke
# the tie. WHICH one won is detail for the row's own figures to show.
_FROM_RECONCILE = {
    "agree": ("agree", VERDICTS["agree"]),
    "differ": ("conflict", VERDICTS["conflict"]),
    "deed_wins": ("conflict", VERDICTS["conflict"]),
    "bureau_wins": ("conflict", VERDICTS["conflict"]),
    "unresolved": ("conflict", VERDICTS["conflict"]),
    "not_comparable": (None, None),
}


def _from_reconcile(label, finding, kind):
    """Reuse a reconcile finding rather than comparing the field twice.

    Two comparisons of the same fact can disagree. One cannot.
    """
    if finding is None:
        return None
    credit, deed = finding["bureau"], finding["deed"]
    verdict, text = _FROM_RECONCILE.get(finding["verdict"], (None, None))
    if verdict is None:
        # not_comparable, or a verdict this map has not been taught: fall
        # back to the one-sided reading rather than inventing agreement.
        return _one_sided(label, credit, deed, kind) or _fact(
            label, credit, deed, kind, "neither", "Cannot compare"
        )
    if verdict == "agree" and kind == "date":
        # reconcile calls anything inside 45 days agreement. Say how close.
        a, b = parse_date(credit), parse_date(deed)
        if a and b and abs((a - b).days):
            days = abs((a - b).days)
            return _fact(label, credit, deed, kind, "near", f"Agree — {days} days apart")
    return _fact(label, credit, deed, kind, verdict, text)


def _finding(findings, field):
    return next((f for f in findings.get("findings") or [] if f["field"] == field), None)


def _purchase(timeline):
    """The deed's purchase of this home by this client, if there is one."""
    return next(
        (e for e in timeline.get("events") or [] if e["mine"] and e["kind"] == "purchase"),
        None,
    )


def build_facts(timeline, bureau, findings):
    """Eight facts, each as both sources tell it, with a verdict in English.

    `findings` is reconcile()'s output; the three loan rows are taken from it
    rather than recomputed.
    """
    purchase = _purchase(timeline)
    deed_loan = findings.get("deed_loan") or {}

    # Eight rows, matching the 09-17 mock. The loan DATE is deliberately not
    # a ninth: reconcile still compares it to resolve which loan is which,
    # and surfacing it here as well would give a rep two date rows to
    # reconcile in their head with no extra fact in either.
    facts = [
        _compare_money(
            "Purchase price",
            bureau.get("purchase_price"),
            purchase.get("amount") if purchase else None,
        ),
        _compare_date(
            "Purchase date",
            bureau.get("purchase_date"),
            purchase.get("date") if purchase else None,
        ),
        _from_reconcile("Original loan", _finding(findings, "original_loan_amount"), "money")
        or _compare_money("Original loan", bureau.get("original_loan_amount"),
                          deed_loan.get("amount")),
        _compare_money(
            "Balance owed",
            bureau.get("mortgage_overall_balance"),
            # NOTE: openMortgageBalance excludes second liens. That is the
            # deed's own answer to "what is still owed on the mortgage", and
            # it is what the mock compares; reconcile's open-lien total is a
            # different question and is not substituted here.
            timeline.get("balance_now"),
        ),
        _compare_money(
            "Home value", bureau.get("home_market_value"), timeline.get("value_now")
        ),
        _from_reconcile("Interest rate", _finding(findings, "mortgage_rate"), "rate")
        or _compare_rate("Interest rate", bureau.get("mortgage_current_rate"),
                         deed_loan.get("interest_rate")),
        _compare_money(
            # The deed carries no payment. This row exists to show that, not
            # to compare -- it is one of the four figures only the credit
            # file has, and a rep quoting it should know that.
            "Monthly payment", bureau.get("mortgage_monthly_payment"), None
        ),
        _compare_text("Lender", bureau.get("lender"), deed_loan.get("label")),
    ]

    conflicts = sum(1 for f in facts if f["verdict"] in ("conflict", "apart"))
    return {"facts": facts, "conflicts": conflicts, "count": len(facts)}
