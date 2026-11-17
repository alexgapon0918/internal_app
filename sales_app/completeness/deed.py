"""Turning one RealEstateAPI PropertyDetail payload into stored columns.

VERIFIED 2026-08-18 against four recorded PropertyDetail responses, kept as
scrubbed fixtures under sales_app/tests/fixtures/ and asserted path by path
in sales_app/tests/test_property_deed.py::RecordedPayloadTests. Every entry
in DEED_PATHS resolves. One earlier guess did not and was corrected:
lastSale.grantee does not exist -- the vendor spells it lastSale.buyerNames,
and the mortgage block carries its own granteeName.

Two things the recording established that no guess would have:

* interestRate is a real key the vendor often leaves null -- null on all
  three properties recorded here, which looked damning until the 300-client
  probe measured it at 46.0% populated (32.7% after the name gate). Three
  samples were not enough to conclude anything; a deed rate is neither
  reliable nor useless, and coverage numbers come from the probe, not from
  the fixtures.
* currentMortgages[0] is not necessarily a first mortgage. One recorded
  property's entry is a revolving credit line reported at position "First".
  Anything presenting these values as the client's mortgage must check
  loanType, or a HELOC lender gets shown as their servicer.

A wrong path still does not raise or warn: read_path() returns None, and None
is reported by extract_deed() exactly the same way a genuinely absent vendor
value is reported. Re-reconcile against a fresh recording before adding a
path, and never conclude "the vendor has no data" from a None alone.

Paths in DEED_PATHS, OWNER_NAME_PATHS and MORTGAGES_PATH are all relative to
payload["data"], matching the deed_path convention documented in
sales_app/completeness/registry.py -- PropertyRecord wraps the vendor
response in a top-level "data" key, so every path here is written the same
way a registry.py Field.deed_path is, and the four registry CONFIRMED paths
are byte-identical to their DEED_PATHS counterparts below.
"""

import re
from decimal import Decimal, InvalidOperation

# Relative to payload["data"]. Missing/non-dict "data" is handled by
# _root_data, not by the path itself.
MORTGAGES_PATH = "currentMortgages"

# Column -> dotted path, relative to payload["data"]. Every path below is
# RECORDED: it resolves against sales_app/tests/fixtures/property_detail_*.json,
# which are real vendor responses with identifying values replaced. The paths
# that also appear in registry.py are spelled identically to their
# Field.deed_path counterparts there.
DEED_PATHS = {
    "lender_name": "currentMortgages.0.lenderName",
    # the key is present and the vendor's value was null on every property
    # recorded so far -- see the module docstring before relying on it
    "interest_rate": "currentMortgages.0.interestRate",
    "loan_amount": "currentMortgages.0.amount",
    "term_months": "currentMortgages.0.term",
    "maturity_date": "currentMortgages.0.maturityDate",
    "loan_type": "currentMortgages.0.loanType",
    "recording_date": "currentMortgages.0.recordingDate",
    # the origination date, a week before recording on one recorded property
    "document_date": "currentMortgages.0.documentDate",
    "estimated_value": "estimatedValue",
}

# Columns read from the credit-line entry rather than the first mortgage.
# heloc_amount is the LINE the deed records at origination, NOT the balance
# the client currently owes -- FinancialStatus.heloc_balance is that, and the
# two are different facts. registry.py's debts.heloc therefore has no
# deed_path: filling a balance gap with a credit limit would manufacture
# exactly the confidently-wrong figure this ticket exists to remove.
HELOC_PATHS = {
    "heloc_amount": "amount",
    "heloc_lender_name": "lenderName",
}

# Vendor markers for a revolving credit line. "LOC" is the only loanTypeCode
# observed and the vocabulary is not documented, so the label is checked too.
CREDIT_LINE_CODES = ("LOC",)
CREDIT_LINE_LABELS = ("credit line", "heloc")

# Candidate paths for the owner/grantee name, relative to payload["data"].
# Every one is tried, because the client is not always the first name on the
# deed -- both recorded hits carry a populated owner2FullName. All RECORDED
# except where noted; lastSale.grantee was a guess and does not exist.
OWNER_NAME_PATHS = (
    "ownerInfo.owner1FullName",
    "ownerInfo.owner2FullName",
    "lastSale.buyerNames",
    "currentMortgages.0.granteeName",
)


class Outcome:
    """Mirrors PropertyRecord.Outcome in sales_app/models.py -- keep in sync."""

    HIT = "hit"
    NOT_FOUND = "not_found"
    NO_MORTGAGE = "no_mortgage"
    ERROR = "error"


def read_path(payload, path):
    """Walk a dotted path through nested dicts/lists.

    A numeric segment is treated as a list index, never as a dict key -- a
    dict that happens to have a string key "0" is not a list and does not
    match. Returns None at the first break (missing key, index out of range,
    wrong container type) rather than raising, because a caller reading a
    vendor payload cannot assume any of it is shaped the way it expects.
    """
    node = payload
    for segment in path.split("."):
        if segment.isdigit():
            if not isinstance(node, list):
                return None
            index = int(segment)
            if index >= len(node) or index < 0:
                return None
            node = node[index]
        else:
            if not isinstance(node, dict):
                return None
            if segment not in node:
                return None
            node = node[segment]
    return node


def _root_data(payload):
    """The payload["data"] block that every path in this module is relative to.

    Returns None (not raises) when payload isn't a dict or has no usable
    "data" key -- callers treat that identically to "path not found".
    """
    if not isinstance(payload, dict):
        return None
    return payload.get("data")


def _mortgage_entries(payload):
    entries = read_path(_root_data(payload), MORTGAGES_PATH)
    if not isinstance(entries, list):
        return []
    return [entry for entry in entries if isinstance(entry, dict)]


def _is_credit_line(entry):
    code = str(entry.get("loanTypeCode") or "").strip().upper()
    if code in CREDIT_LINE_CODES:
        return True
    label = str(entry.get("loanType") or "").strip().lower()
    return any(marker in label for marker in CREDIT_LINE_LABELS)


def select_first_mortgage(payload):
    """The entry that is the client's mortgage, or None.

    Not currentMortgages[0]: one recorded property's [0] is a revolving
    credit line reported at position "First". A property whose only lien is
    a credit line has no first mortgage, and None is the honest answer --
    showing a HELOC lender as a servicer is worse than showing nothing.
    """
    candidates = [
        entry for entry in _mortgage_entries(payload) if not _is_credit_line(entry)
    ]
    if not candidates:
        return None
    for entry in candidates:
        if str(entry.get("position") or "").strip().lower() == "first":
            return entry
    return candidates[0]


def pinned_first_mortgage(payload):
    """The first mortgage only when the payload leaves no doubt which it is.

    select_first_mortgage() is right for display: when no entry is marked
    position "First" it falls back to the first non-credit-line entry, which
    is a reasonable guess for a label. Writing values into a client's loan
    needs more than a guess, so this requires exactly one non-credit-line
    entry explicitly at position "First". Zero or several is None.

    With exactly one, it is the entry select_first_mortgage() picks, so the
    columns extract_deed() reads describe this loan.
    """
    firsts = [
        entry
        for entry in _mortgage_entries(payload)
        if not _is_credit_line(entry)
        and str(entry.get("position") or "").strip().lower() == "first"
    ]
    return firsts[0] if len(firsts) == 1 else None


def select_heloc(payload):
    """The revolving credit line entry, or None."""
    for entry in _mortgage_entries(payload):
        if _is_credit_line(entry):
            return entry
    return None


def classify_outcome(payload):
    """Sort one PropertyDetail response into the four PropertyRecord outcomes.

    Order matters: a client error marker or 404 status wins even if the body
    also happens to have other keys, and a missing mortgages key (the vendor
    never even offered the field) is distinguished from an explicit empty
    list (the vendor offered it and it was empty).
    """
    if not isinstance(payload, dict):
        return Outcome.ERROR
    if payload.get("_error") == "not_found":
        return Outcome.NOT_FOUND
    if payload.get("statusCode") == 404:
        return Outcome.NOT_FOUND
    mortgages = read_path(_root_data(payload), MORTGAGES_PATH)
    if mortgages is None:
        return Outcome.NOT_FOUND
    if not mortgages:
        return Outcome.NO_MORTGAGE
    return Outcome.HIT


def _clean_text(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _clean_decimal(value):
    text = _clean_text(value)
    if text is None:
        return None
    try:
        amount = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    if not amount.is_finite():
        return None
    return amount


def _clean_int(value):
    text = _clean_text(value)
    if text is None:
        return None
    try:
        return int(Decimal(text))
    except (InvalidOperation, ValueError):
        return None


# Coercion to apply per column. Dates are left as stripped text -- the
# vendor's date format is unknown, so parsing it would be a guess stacked on
# a guess.
_COERCERS = {
    "lender_name": _clean_text,
    "interest_rate": _clean_decimal,
    "loan_type": _clean_text,
    "loan_amount": _clean_decimal,
    "term_months": _clean_int,
    "recording_date": _clean_text,
    "document_date": _clean_text,
    "maturity_date": _clean_text,
    "estimated_value": _clean_decimal,
    "heloc_amount": _clean_decimal,
    "heloc_lender_name": _clean_text,
}

# The prefix in DEED_PATHS meaning "read this from one mortgage entry". The
# index in the path documents the payload's shape; extraction SELECTS the
# entry rather than trusting position 0.
_MORTGAGE_PREFIX = f"{MORTGAGES_PATH}.0."


def extract_deed(payload):
    """Read every declared column out of one PropertyDetail payload.

    Always returns every declared key, even when the path resolves to
    nothing -- a caller must never be able to mistake "this key was never
    attempted" for "the vendor had no value here". Coercion failures produce
    None rather than raising, matching read_path's fail-closed behaviour.

    Mortgage columns come from the SELECTED first mortgage and the HELOC
    columns from the selected credit line, so a property carrying both fills
    both sets and a property carrying only a credit line fills only the
    HELOC ones.
    """
    data = _root_data(payload)
    first_mortgage = select_first_mortgage(payload)
    heloc = select_heloc(payload)

    result = {}
    for column, path in DEED_PATHS.items():
        if path.startswith(_MORTGAGE_PREFIX):
            key = path[len(_MORTGAGE_PREFIX) :]
            raw = first_mortgage.get(key) if first_mortgage else None
        else:
            raw = read_path(data, path)
        result[column] = _COERCERS[column](raw)

    for column, key in HELOC_PATHS.items():
        raw = heloc.get(key) if heloc else None
        result[column] = _COERCERS[column](raw)

    return result


def _owner_names(payload):
    """Every name the payload offers for this property, in path order.

    All of them, not the first non-empty one: a jointly owned property names
    both spouses, and the client can be either.
    """
    data = _root_data(payload)
    names = []
    for path in OWNER_NAME_PATHS:
        value = _clean_text(read_path(data, path))
        if value:
            names.append(value)
    return names


def name_matches(payload, first_name, last_name):
    """Does the vendor's owner/grantee name plausibly belong to this client?

    This is the gate that stops one household's deed data from being written
    onto another household's profile at the same address (e.g. a prior
    owner, a landlord, a relative). It fails closed: any ambiguity -- a
    missing client name, a missing owner block, a name that doesn't clearly
    contain both parts -- returns False rather than guessing yes.

    Matching is deliberately loose on formatting (case, whitespace, a
    comma between last/first, a compound surname written as one word or
    two) but strict on content: the last name must appear as whole tokens,
    and the first name must appear as a whole
    token or be matched by its leading initial (to tolerate "JOHN Q SMITH"
    style records), but a same-last-name different-first-name owner (e.g. a
    relative) does not match.
    """
    first = (first_name or "").strip().lower()
    last = (last_name or "").strip().lower()
    if not first or not last:
        return False

    return any(_one_name_matches(owner, first, last) for owner in _owner_names(payload))


def _one_name_matches(owner, first, last):
    """Does this single vendor name belong to the client? Fails closed."""
    normalized = owner.lower().replace(",", " ")
    tokens = [tok for tok in normalized.split() if tok]
    if not tokens:
        return False

    surname = _surname_run(tokens, last)
    if surname is None:
        return False

    first_initial = first[0]
    for index, token in enumerate(tokens):
        if index in surname:
            continue
        if token == first or token == first_initial:
            return True
    return False


_NOT_ALNUM = re.compile(r"[^a-z0-9]+")


def _surname_run(tokens, last):
    """Indices of the run of `tokens` that spell `last`, or None.

    Compared with spaces and punctuation removed, so a compound surname
    matches however either side splits it: the client's "JUSTBOURGEOIS"
    against the deed's "Just Bourgeois", "Just Bourgeois" against
    "JUSTBOURGEOIS", "Smith Jones" against "Smith-Jones". Only whole tokens
    count, so "SMITH" still does not match "GOLDSMITH".
    """
    wanted = _NOT_ALNUM.sub("", last)
    if not wanted:
        return None
    compact = [_NOT_ALNUM.sub("", token) for token in tokens]
    for start in range(len(compact)):
        joined = ""
        for end in range(start, len(compact)):
            joined += compact[end]
            if joined == wanted:
                return set(range(start, end + 1))
            if not wanted.startswith(joined):
                break
    return None
