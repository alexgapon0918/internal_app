"""Map a Pre-Fi pre-qualification response onto soft-pull form rows.

TARGET CONTRACT -- what save_soft_pull_entry (views.py:5559) actually reads
from each entry in `new_entries`:

    category, balance_amount, payment_amount, account_name, flag_for_including

`account_name` is read into the model's `lender` field; the other three go
through SoftPullEntryForm. That form does `if form.is_valid()` with NO else
branch, so a row with an invalid category is dropped silently -- the rep sees
nothing. test_prefi_mapping guards both the key names and the category values.

SCOPE: two sources feed rows. The credit report inside ViabilityReportPDF
(parsed by report.py) is the primary tradeline source and the ONLY place
revolving/auto/student/second-lien accounts live -- the documented JSON has
no such array. Properties[].OpenLoans[] is county recording data and a
FALLBACK for mortgages only: when the report yields real-estate tradelines
they replace OpenLoans, because the report carries reported balances while
OpenLoans balance/payment are vendor estimates. Offers[] is an aggregate
decision, not a tradeline, and feeds only extract_fico / extract_score_range.

Import-all, filter-none: flag_for_including gates the totals, and
calculate_soft_pull_totals (views.py:5657) already sums only checked rows.
Student loans are the one exception -- they import UNTICKED, so the debt is
recorded against the client but never consolidated without a rep ticking it.

client_token is a stable per-account identity across re-pulls. As of
migration 0015 SoftPullEntry has the column and save_soft_pull_entry keys
its create branch off it, so a repeated Pre-Fi pull refreshes rows rather
than duplicating them.

Second-lien detection: report.py's REAL ESTATE section lists liens ordered
by AGE (year opened), so _classify_real_estate treats the oldest as the
first mortgage and the rest as seconds. Home-equity products are heloc
regardless of position. The legacy OpenLoans fallback still cannot derive
lien position and maps every lien to mortgage/heloc.
"""

import hashlib
import re

from .adverse import parse_collections
from .report import parse_tradelines

_TOKEN_PREFIX = "prefi_"
_TOKEN_HASH_LEN = 32  # prefix(6) + 32 = 38, comfortably under a 64-char cap

_HELOC_HINTS = ("HELOC", "HOME EQUITY", "LINE OF CREDIT")

# EXSTNGIMPL-357. A collection that has been settled is not money the client
# still owes, so it must not reach the totals.
#
# Checked against the lender text as well as the parsed `remark`, because the
# remark is often absent on real rows. adverse.py only recognises four exact
# closing sentences and keeps the whole prefix as the lender otherwise -- on
# client 302614 two of three rows read
#
#     'CITICARDS CBNA Charged off account. Account closed by credit grantor.'
#
# with remark=None, because the line ends with a fifth sentence the vocabulary
# does not carry. Reading only `remark` there would mean reading nothing.
_SETTLED_MARKERS = (
    "PAID COLLECTION",
    "PAID CHARGE OFF",
    "PAID FOR LESS THAN FULL BALANCE",
)


def _category(loan):
    loan_type = (loan.get("LoanType") or "").upper()
    if any(hint in loan_type for hint in _HELOC_HINTS):
        return "heloc"
    return "mortgage"


def _client_token(user_id, loan):
    """Stable across re-pulls.

    EstimatedBalance is excluded from the identity on purpose: a fresher pull
    describes the same lien, so it must produce the same token rather than
    minting a second one.
    """
    identity = "|".join(
        [
            str(user_id),
            (loan.get("LenderName") or "").strip().upper(),
            (loan.get("LoanType") or "").strip().upper(),
            str(loan.get("RecordingDate") or "").strip(),
            str(loan.get("Amount") or ""),
        ]
    )
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:_TOKEN_HASH_LEN]
    return f"{_TOKEN_PREFIX}{digest}"


def _open_loans(data):
    for prop in data.get("Properties") or []:
        for loan in prop.get("OpenLoans") or []:
            yield loan


def to_soft_pull_rows(data, user_id, report_text=None):
    """Vendor response -> soft-pull rows.

    Mortgage precedence: when the credit report yields real-estate
    tradelines they REPLACE Properties[].OpenLoans[], because the credit
    report carries reported balances and payments while OpenLoans is county
    recording data where both are vendor estimates. OpenLoans survives when
    the report has no real-estate rows -- a mortgage the PDF missed must not
    disappear.
    """
    tradelines = parse_tradelines(report_text) if report_text else []
    rows = tradelines_to_rows(tradelines, user_id)

    # EXSTNGIMPL-357. Collections live in their own report section, not among
    # the tradelines, which is why they never became rows: everything above
    # reads `tradelines` and nothing read the collections block. They were
    # parsed and stored as adverse facts and displayed read-only, so the page
    # showed the balances while every total ignored them.
    if report_text:
        rows.extend(collections_to_rows(parse_collections(report_text), user_id))

    has_reported_mortgage = any(t.get("section") == "real_estate" for t in tradelines)

    if not has_reported_mortgage:
        for loan in _open_loans(data):
            balance = loan.get("EstimatedBalance") or 0
            rows.append(
                {
                    "account_name": loan.get("LenderName") or "Unknown Lender",
                    "balance_amount": balance,
                    "payment_amount": loan.get("EstimatedPayment") or 0,
                    "category": _category(loan),
                    "subcategory": None,
                    "credit_limit": None,
                    "account_responsibility": None,
                    "account_mask": None,
                    "source": "prefi_property",
                    "flag_for_including": balance > 0,
                    "client_token": _client_token(user_id, loan),
                }
            )

    return rows


def _first_int(value):
    """Leading integer of a score string.

    Production sends a RANGE ("680-700") where the vendor doc promises a
    single value ("800"). Both forms are accepted; the low end is used
    because understating a qualifying score is the safe direction to be
    wrong in when a rep is quoting a borrower.
    """
    match = re.match(r"\s*(\d+)", str(value or ""))
    return int(match.group(1)) if match else None


def extract_fico(data):
    """Highest low-end Score across Offers[], or None if absent/unparseable."""
    scores = [_first_int(offer.get("Score")) for offer in data.get("Offers") or []]
    scores = [s for s in scores if s is not None]
    return max(scores) if scores else None


def extract_score_range(data):
    """The vendor Score string verbatim, e.g. "680-700". None if absent."""
    for offer in data.get("Offers") or []:
        raw = (offer.get("Score") or "").strip()
        if raw:
            return raw
    return None


# Keyword matching, not exact strings. We have never seen how Pre-Fi spells
# installment subtypes -- the test subject had no installment accounts -- so
# AUTO matches both "Automobile" and "Auto Loan", and STUDENT/EDUCATION
# matches both "Student Loan" and "Educational". Kept narrow on purpose: a
# broader token like "VEHICLE" would swallow "Recreational Vehicle", which is
# a distinct installment type, not an auto loan. Tighten or widen when a real
# sample with installment rows lands; nothing else needs to change.
_AUTO_HINTS = ("AUTO",)
_STUDENT_HINTS = ("STUDENT", "EDUCATION")


def _slug(value):
    """Lowercase, non-alphanumeric runs to underscore, capped at the column."""
    slug = re.sub(r"[^a-z0-9]+", "_", (value or "").lower()).strip("_")
    return slug[:30] or None


def _is_home_equity(subtype):
    return any(hint in (subtype or "").upper() for hint in _HELOC_HINTS)


def _classify(section, subtype):
    """(category, subcategory) for everything except real estate.

    category must stay inside SoftPullEntry.Category: save_soft_pull_entry
    drops invalid rows silently.
    """
    upper = (subtype or "").upper()

    if section == "revolving":
        return "revolving", _slug(subtype)

    if section == "line_of_credit":
        if _is_home_equity(subtype):
            return "heloc", "line_of_credit"
        return "revolving", "line_of_credit"

    if section == "installment":
        if any(hint in upper for hint in _AUTO_HINTS):
            return "auto_loan", "auto"
        if any(hint in upper for hint in _STUDENT_HINTS):
            return "student_loan", "student"
        return "installment", _slug(subtype)

    if section == "miscellaneous":
        return "installment", "miscellaneous"

    return "installment", _slug(subtype)


def _classify_real_estate(tradelines):
    """Oldest lien is the first mortgage, the rest are seconds.

    The credit report carries no lien position, but AGE (year opened) orders
    them. Home-equity products are heloc regardless of position. Note the
    report lists real-estate accounts flat, NOT grouped by property, so this
    orders across all of them.
    """
    ordered = sorted(tradelines, key=lambda t: t.get("opened_year") or 9999)
    out = []
    first_taken = False
    for tradeline in ordered:
        subtype = tradeline.get("subtype")
        if _is_home_equity(subtype):
            out.append((tradeline, "heloc", "home_equity"))
        elif not first_taken:
            out.append((tradeline, "mortgage", _slug(subtype)))
            first_taken = True
        else:
            out.append((tradeline, "second_mortgage", _slug(subtype)))
    return out


def _tradeline_token(user_id, tradeline):
    """Stable across re-pulls. Includes the mask so two cards from the same
    issuer cannot collide into one token."""
    identity = "|".join(
        [
            str(user_id),
            (tradeline.get("lender") or "").strip().upper(),
            (tradeline.get("subtype") or "").strip().upper(),
            str(tradeline.get("mask") or ""),
            str(tradeline.get("opened_year") or ""),
        ]
    )
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:_TOKEN_HASH_LEN]
    return f"{_TOKEN_PREFIX}{digest}"


def _row_from_tradeline(tradeline, category, subcategory, user_id):
    balance = tradeline.get("balance") or 0
    return {
        "account_name": tradeline.get("lender") or "Unknown Lender",
        "balance_amount": balance,
        "payment_amount": tradeline.get("payment") or 0,
        "category": category,
        "subcategory": subcategory,
        "credit_limit": tradeline.get("limit"),
        "account_responsibility": tradeline.get("resp"),
        "account_mask": tradeline.get("mask"),
        "source": "prefi",
        # Student loans import unticked: recorded against the client, but not
        # rolled into the consolidation until a rep deliberately ticks them.
        # save_soft_pull_entry (views.py:5604) encodes the same rule as the
        # default when the key is absent -- keep the two in step.
        "flag_for_including": balance > 0 and category != "student_loan",
        "client_token": _tradeline_token(user_id, tradeline),
        "opened_year": tradeline.get("opened_year"),
    }


def collection_is_settled(collection):
    """Has this collection already been paid off?

    A settled collection is history, not debt: counting it would overstate
    what the client owes, which is the mirror of the bug this ticket fixes.
    """
    haystack = " ".join(
        part for part in (collection.get("lender"), collection.get("remark")) if part
    ).upper()
    return any(marker in haystack for marker in _SETTLED_MARKERS)


def _collection_token(user_id, collection, ordinal=0):
    """Stable across re-pulls, like _tradeline_token.

    Without one every pull files the same collection again -- the duplicate-row
    defect EXSTNGIMPL-341 fixed for manual rows.

    Only what cannot change about the account is in the key. Of the five
    fields a collections line carries, three move over its life:

        account_status   OPEN -> CLOSED
        balance_amount   paid down
        remark           "Charged off account." -> "Paid charge off."

    The remark is the trap. It looks like a descriptor and behaves like a
    status: two of adverse.py's four recognised remarks are the PAID forms of
    the other two, and collection_is_settled exists precisely because that
    transition happens. Keying on it meant a collection getting paid off
    produced a new token, so the upsert filed a second row -- and since this
    path never deletes, the stale row stayed ticked at its old balance. Paying
    a collection off would have INCREASED the client's counted debt, forever.

    So the identity is lender and year opened, and nothing else. A collections
    line carries no account mask -- the field _tradeline_token includes
    precisely "so two cards from the same issuer cannot collide into one
    token" -- which leaves two collections from one issuer opened the same year
    indistinguishable. `ordinal` separates those by position among their own
    duplicates.

    Order-dependent, and deliberately so. If the report reorders two such rows
    their balances swap between two rows that both still exist; if one of them
    drops off the report the survivor may take the other's token and orphan a
    row. Both are smaller harms than merging two debts into one and losing a
    balance, which is the bug this ticket exists to fix.
    """
    identity = "|".join(
        [
            "collection",
            str(user_id),
            (collection.get("lender") or "").strip().upper(),
            str(collection.get("opened_year") or ""),
            str(ordinal),
        ]
    )
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:_TOKEN_HASH_LEN]
    return f"{_TOKEN_PREFIX}{digest}"


def collections_to_rows(collections, user_id):
    """COLLECTIONS / CHARGE OFFS lines -> soft-pull rows.

    EXSTNGIMPL-357. These were parsed and stored as adverse facts, and shown
    in the read-only ADVERSE CREDIT panel, but nothing ever carried them into
    the debt table -- so they contributed $0 to every total and to every figure
    built on one. On client 302614 that hid $15,085 + $6,000 of open balances
    beneath a page that looked complete. Book-wide: 10 clients, $335,274, and
    not one `collections` row in production.

    EXSTNGIMPL-340 already added the category and taught
    calculate_soft_pull_totals to fold it into the installment fields. This is
    the mapping that was never written.

    Import-all, filter-none, as the module header describes: every parsed
    collection becomes a row so the rep can see it, and flag_for_including
    decides whether it counts. A settled or zero-balance collection therefore
    appears on the page and contributes nothing, which is what the acceptance
    criteria ask for in both directions -- excluded from the totals, but not
    silently dropped.

    Payment is 0 because the report states none. That is a real zero, not a
    missing value: a collection has a balance and no monthly payment. The
    weight column (balance / payment) is guarded everywhere it renders.

    LATE PAYS ARE NOT HERE, deliberately. A late payment is a fact about an
    account that already has its own tradeline row; turning one into a debt row
    would invent a balance and double-count the account.
    """
    rows = []
    seen = {}
    for collection in collections or []:
        # float, not Decimal. adverse._decimal returns Decimal where
        # report._money returns float, and these rows travel back to the
        # browser beside tradeline rows in the same JsonResponse -- where
        # DjangoJSONEncoder renders a Decimal as the STRING "15085" and a float
        # as the number 15085. One list, two types, is a trap for every
        # consumer downstream.
        balance = float(collection.get("balance_amount") or 0)
        settled = collection_is_settled(collection)
        # Grouped on exactly the fields the token is keyed on. Including the
        # remark here would re-introduce the same defect by the back door: a
        # collection changing remark would move to a different group, take
        # ordinal 0 there, and change its token after all.
        key = (
            (collection.get("lender") or "").strip().upper(),
            collection.get("opened_year"),
        )
        ordinal = seen.get(key, 0)
        seen[key] = ordinal + 1
        rows.append(
            {
                # As printed. adverse.py refuses to guess where an unrecognised
                # remark begins, on the grounds that guessing corrupts the
                # lender, so some names carry a trailing sentence. Reproducing
                # that verbatim is better than inventing a cleaner name.
                "account_name": collection.get("lender") or "Unknown Collection",
                "balance_amount": balance,
                "payment_amount": 0,
                "category": "collections",
                "subcategory": _slug(collection.get("remark")) or "collection",
                "credit_limit": None,
                "account_responsibility": None,
                "account_mask": None,
                "source": "prefi",
                "flag_for_including": balance > 0 and not settled,
                "client_token": _collection_token(user_id, collection, ordinal),
            }
        )
    return rows


def tradelines_to_rows(tradelines, user_id):
    """Vendor tradelines -> soft-pull rows."""
    rows = []
    real_estate = [t for t in tradelines if t.get("section") == "real_estate"]
    others = [t for t in tradelines if t.get("section") != "real_estate"]

    for tradeline, category, subcategory in _classify_real_estate(real_estate):
        rows.append(_row_from_tradeline(tradeline, category, subcategory, user_id))

    for tradeline in others:
        category, subcategory = _classify(
            tradeline.get("section"), tradeline.get("subtype")
        )
        rows.append(_row_from_tradeline(tradeline, category, subcategory, user_id))

    return rows
