"""Build a client's property timeline from one RealEstateAPI payload.

The whole idea in three rules:

  1. saleHistory is the PROPERTY's life, not the client's. It includes the
     owners before our client. Find where the client's ownership starts and
     mark everything older as not theirs.
  2. A mortgage recorded under the SAME documentNumber as a sale is the loan
     that bought the house. Any other mortgage is a refinance or a second.
  3. Sort what's left by date. That is the timeline.

Ported from scripts/property_timeline/timeline.py (2026-09-16), with two
changes: it reads the raw payload rather than a pre-adapted dict, and every
event carries the same keys so the template needs no per-kind branching.
"""

import re

# Every event has these keys, whatever kind it is. A sale has no term; a
# mortgage has no down payment. Rather than make the template ask, both
# carry both, None where the fact does not apply.
EVENT_KEYS = (
    "date",
    "kind",
    "amount",
    "down",
    "label",
    "arms_length",
    "counterparty",
    "term",
    "loan_type",
    "interest_rate",
    "open",
    "maturity",
    "mine",
)

SECOND_LIEN = ("heloc", "credit line", "revolving", "down payment", "2nd", "second")

# A conveyance that is not a purchase. "Changed hands" is not "bought": an
# intrafamily transfer has no price and no buyer in the ordinary sense, and
# an affidavit of death means a co-owner died. Showing either as a purchase
# date is the Aguilar mistake.
NOT_A_PURCHASE = (
    "intrafamily",
    "quit claim",
    "quitclaim",
    "affidavit",
    "death",
    "trustee",
    "foreclosure",
    "gift",
)

# Vendor event markers worth surfacing. A flag alone is NOT proof of anything
# about our client -- one recorded payload carries death: True for an
# affidavit dated three days AFTER the client bought, belonging to the
# seller's trust. These are shown to the rep as things to check, never used
# to draw a conclusion.
EVENT_FLAGS = (
    "death",
    "spousalDeath",
    "deathTransfer",
    "quitClaim",
    "preForeclosure",
    "trusteeSale",
    "sheriffsDeed",
    "deedInLieu",
    "inherited",
    "auction",
    "bankOwned",
    "lien",
    "judgment",
    "taxLien",
)


def _tokens(name):
    """Crude name normaliser: upper, letters only, as a token set."""
    letters = re.sub(r"[^A-Za-z ]", " ", (name or "")).upper()
    return {t for t in letters.split() if len(t) > 1}


def _names_overlap(names, first, last):
    """Does this deed name our client?

    Requires the surname; the first name is only checked when the deed name
    has MORE than three significant tokens (single-letter initials are
    dropped, so an ordinary "First Middle Last" deed name is three tokens or
    fewer). In practice that means: for most real names, this matches on
    surname alone.

    That is deliberate, not sloppy: it is what lets a spouse-only deed
    ("MARY SAMPLE") count as the household's purchase when the client is
    "QUINN SAMPLE". The accepted cost is that an unrelated prior owner who
    happens to share the surname ("JOHN ROBERT SAMPLE") also matches, and can
    be pulled into the client's timeline as `mine`. Nothing in a name alone
    can tell a spouse from a stranger with the same surname; tightening this
    to require the first name would fix the false match but break the spouse
    case, which is real. See NameMatchingTests for both sides of this
    tradeoff pinned as tests.
    """
    tokens = _tokens(names)
    if not tokens or not last:
        return False
    return last.upper() in tokens and ((first or "").upper() in tokens or len(tokens) <= 3)


def _date(value):
    return (value or "")[:10] or None


def _money(value):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _event(**values):
    """One event with the full key set, missing facts as None."""
    return {key: values.get(key) for key in EVENT_KEYS}


def _is_transfer(document_type):
    return any(word in (document_type or "").lower() for word in NOT_A_PURCHASE)


def _classify(mortgage, sale_docnums, purchase_dates):
    """What kind of loan is this?

    loanType is checked BEFORE position, because the vendor labels
    down-payment-assistance seconds and HELOCs as position "First". Trusting
    position wrote $15,000 against a $201,699 balance for 44 clients.
    """
    loan_type = (mortgage.get("loanType") or "").lower()
    position = (mortgage.get("position") or "").lower()
    if any(word in loan_type for word in SECOND_LIEN) or position == "second":
        return "second"
    if mortgage.get("documentNumber") and mortgage["documentNumber"] in sale_docnums:
        return "purchase_loan"
    if _date(mortgage.get("documentDate")) in purchase_dates:
        return "purchase_loan"
    return "refinance"


def build_timeline(payload, first_name, last_name):
    """One vendor payload -> this client's property events, oldest first."""
    data = (payload or {}).get("data") or {}
    sales = data.get("saleHistory") or []
    mortgages = data.get("mortgageHistory") or []

    # Rule 1 -- where does OUR client's ownership begin?
    bought = [s for s in sales if _names_overlap(s.get("buyerNames"), first_name, last_name)]
    sold = [s for s in sales if _names_overlap(s.get("sellerNames"), first_name, last_name)]
    owned_from = min((_date(s.get("saleDate")) for s in bought if _date(s.get("saleDate"))), default=None)

    # Rule 2 -- which document numbers are sales, and when was a purchase?
    sale_docnums = {s.get("documentNumber") for s in sales if s.get("documentNumber")}
    purchase_dates = {_date(s.get("saleDate")) for s in bought}

    events = []
    for sale in sales:
        is_ours = sale in bought
        is_exit = sale in sold
        if is_ours:
            kind = "transfer_in" if _is_transfer(sale.get("documentType")) else "purchase"
        elif is_exit:
            kind = "sale_out"
        else:
            kind = "prior_owner"
        events.append(
            _event(
                date=_date(sale.get("saleDate")),
                kind=kind,
                amount=_money(sale.get("saleAmount")),
                down=_money(sale.get("downPayment")),
                label=sale.get("documentType"),
                arms_length=sale.get("armsLength"),
                counterparty=sale.get("sellerNames") if is_ours else sale.get("buyerNames"),
                mine=is_ours or is_exit,
            )
        )

    # The vendor sometimes records one loan twice under two document numbers.
    # Same day, same amount, same lender is one loan, not two.
    seen = set()
    for mortgage in mortgages:
        when = _date(mortgage.get("documentDate"))
        amount = _money(mortgage.get("amount"))
        fingerprint = (when, amount, (mortgage.get("lenderName") or "").upper())
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        events.append(
            _event(
                date=when,
                kind=_classify(mortgage, sale_docnums, purchase_dates),
                amount=amount,
                label=mortgage.get("lenderName"),
                term=mortgage.get("term"),
                loan_type=mortgage.get("loanType"),
                # reconcile() reads this. The vendor leaves it null often and
                # stores its unknown as 0.000 elsewhere -- neither is "free",
                # and reconcile() is what turns both into "unknown".
                interest_rate=mortgage.get("interestRate"),
                open=mortgage.get("open"),
                maturity=_date(mortgage.get("maturityDate")),
                # Rule 1 applied to loans: a loan older than the client's
                # purchase belonged to the previous owner.
                mine=bool(owned_from) and bool(when) and when >= owned_from,
            )
        )

    # An undated event cannot be placed on a timeline. Keep it, and never let
    # it sort to the front as if it were the oldest thing that happened.
    events.sort(key=lambda e: e["date"] or "9999-99-99")

    linked = data.get("linkedProperties") or {}
    return {
        "owned_from": owned_from,
        "properties_owned": _money(linked.get("totalOwned")) or 1,
        "linked_ids": linked.get("ids") or [],
        "flags": [flag for flag in EVENT_FLAGS if data.get(flag) is True],
        "value_now": _money(data.get("estimatedValue")),
        # NOTE: excludes second liens. reconcile() sums the open liens instead;
        # reading this alone understates real debt by six figures.
        "balance_now": _money(data.get("openMortgageBalance")),
        "events": events,
    }
