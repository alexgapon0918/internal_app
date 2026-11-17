"""Three sources on one house: the credit file, the county title and Pre-Fi.

The title (RealEstateAPI PropertyDetail) and Pre-Fi's Properties[] are both
county recordings, pulled by different vendors; the credit file is the bureau.
With two sources a disagreement says only that one is wrong. With three, two
that agree name the outlier: "2 of 3 agree".

Two tools, both pure (no database, no Django):

* three_way() -- one figure from each source, a closeness rule, and which one
  is the outlier, if any.
* pair_liens() -- the liens each source sees, paired into obligations. One
  loan seen by the title, by Pre-Fi's OpenLoans and by the credit file is ONE
  lien (MISMO: one obligation = one LIABILITY). Counts are taken over the
  pairs, never by adding the sources up.

Overlap: PR #609 (lien_recon.place_off_title) and the engine branch
fix/other-property-mortgage-payoff (lien_property.py) pair credit trades with
Pre-Fi OpenLoans by the same rule as credit_is_prefi() below (balance within
10%, lender first word). This copy is self-contained on purpose so the three
can be merged into one helper later.
"""

import datetime
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Optional, Tuple

FILE, TITLE, PREFI = "file", "title", "prefi"
SOURCES = (FILE, TITLE, PREFI)
LABELS = {FILE: "credit file", TITLE: "title", PREFI: "Pre-Fi"}

# The title check's tolerances (title_check.py), repeated so this module needs
# nothing from it.
AMOUNT_TOLERANCE_PCT = Decimal("0.01")
AMOUNT_TOLERANCE_MIN = Decimal("1000")
DATE_TOLERANCE_DAYS = 31
# A credit trade is a Pre-Fi OpenLoan when the balances agree this closely
# (PR #609's OPEN_LOAN_BAND).
OPEN_LOAN_BAND = Decimal("0.10")

FIRST, SECOND, HELOC = "first", "second", "heloc"


@dataclass(frozen=True)
class Agreement:
    """How three sources line up on one fact."""

    agree: Tuple[str, ...]  # the sources that agree (all three, two, or none)
    outlier: Optional[str]  # the one source the other two outvote, if any

    @property
    def all_agree(self):
        return len(self.agree) == 3

    @property
    def evidence(self):
        if self.all_agree:
            return "3 of 3 agree"
        if self.outlier:
            pair = " and ".join(LABELS[s] for s in self.agree)
            return f"2 of 3 agree ({pair}); the {LABELS[self.outlier]} differs"
        if self.agree:
            # Closeness isn't transitive: the middle source is near both ends,
            # which are far from each other. No outlier to name.
            return f"the {LABELS[self.agree[0]]} sits between the other two"
        return "no two of the credit file, title and Pre-Fi agree"


def three_way(file, title, prefi, close):
    """The Agreement of three values under `close(a, b)`, or None.

    None when any source has no value: two sources are the plain title-vs-file
    check, and nothing here should change it.
    """
    values = {FILE: file, TITLE: title, PREFI: prefi}
    if any(v is None for v in values.values()):
        return None
    pairs = {
        frozenset((a, b)): close(values[a], values[b])
        for a, b in ((FILE, TITLE), (FILE, PREFI), (TITLE, PREFI))
    }
    agreeing = [p for p, ok in pairs.items() if ok]
    if len(agreeing) == 3:
        return Agreement(SOURCES, None)
    if len(agreeing) == 1:
        pair = agreeing[0]
        (outlier,) = set(SOURCES) - pair
        return Agreement(tuple(s for s in SOURCES if s in pair), outlier)
    if len(agreeing) == 2:
        middle = set.intersection(*(set(p) for p in agreeing))
        return Agreement(tuple(middle), None)
    return Agreement((), None)


# ----------------------------------------------------------- closeness rules


def num(value):
    """A positive Decimal, or None. Commas, "$" and zero read as nothing."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value).replace(",", "").replace("$", "").strip())
    except (InvalidOperation, ValueError):
        return None
    return number if number > 0 else None


def vendor_date(value):
    """'2025-11-25T00:00:00.000Z', '2025-11-25' or '20251125' -> date, else None."""
    text = str(value or "").strip()
    try:
        if len(text) == 8 and text.isdigit():
            return datetime.date(int(text[:4]), int(text[4:6]), int(text[6:]))
        return datetime.date.fromisoformat(text[:10]) if text else None
    except ValueError:
        return None


def amount_close(a, b):
    return abs(a - b) <= max(AMOUNT_TOLERANCE_MIN, max(a, b) * AMOUNT_TOLERANCE_PCT)


def date_close(a, b):
    return abs((a - b).days) <= DATE_TOLERANCE_DAYS


def pct_close(tolerance):
    return lambda a, b: abs(a - b) / max(a, b) <= tolerance


def lender_word(name):
    """'WELLS FARGO BANK NA' -> 'WELLS'.

    shortcut: lenders compare by their first word, since bureau and county
    spell names differently; upgrade to a lender alias table if two lenders
    sharing a first word ever collide (same shortcut as PR #609).
    """
    words = re.findall(r"[A-Z0-9]+", str(name or "").upper().replace(".", ""))
    return words[0] if words else None


def prefi_rate(loan):
    """Pre-Fi's Rate as a percent: it sends 0.036 for 3.6%."""
    rate = num((loan or {}).get("Rate"))
    if rate is None:
        return None
    return rate * 100 if rate < 1 else rate


# ------------------------------------------------------------------ pairing


@dataclass
class LienGroup:
    """One obligation, as each source that sees it describes it."""

    title: Optional[dict] = None  # a currentMortgages entry
    prefi: Optional[dict] = None  # an OpenLoans entry
    credit: Optional[dict] = None  # {"balance", "lender", "role"}

    @property
    def sources(self):
        return tuple(
            s
            for s, side in (
                (FILE, self.credit),
                (TITLE, self.title),
                (PREFI, self.prefi),
            )
            if side is not None
        )

    @property
    def evidence(self):
        seen = " and ".join(LABELS[s] for s in self.sources)
        missing = [LABELS[s] for s in SOURCES if s not in self.sources]
        if not missing:
            return f"seen by {seen} (3 of 3)"
        return f"seen by {seen} only; not on the {' or '.join(missing)}"


def title_role(entry):
    """first / second / heloc for a currentMortgages entry."""
    code = str(entry.get("loanTypeCode") or "").strip().upper()
    label = str(entry.get("loanType") or "").strip().lower()
    if code == "LOC" or "credit line" in label or "heloc" in label:
        return HELOC
    if str(entry.get("position") or "").strip().lower() == "first":
        return FIRST
    return SECOND


def same_recorded_loan(title_entry, loan):
    """A title lien and a Pre-Fi OpenLoan are one loan: both are county
    recordings, so the recorded amount or the recording date matches."""
    a, b = num(title_entry.get("amount")), num(loan.get("Amount"))
    if a and b and amount_close(a, b):
        return True
    d1 = vendor_date(title_entry.get("recordingDate")) or vendor_date(
        title_entry.get("documentDate")
    )
    d2 = vendor_date(loan.get("RecordingDate"))
    return bool(d1 and d2 and date_close(d1, d2))


def credit_is_prefi(credit, loan):
    """A credit trade is this OpenLoan: balances within OPEN_LOAN_BAND and, when
    both names are known, the same lender first word (PR #609's rule)."""
    est, balance = num(loan.get("EstimatedBalance")), num(credit.get("balance"))
    if est is None or balance is None or abs(balance - est) > OPEN_LOAN_BAND * est:
        return False
    a, b = lender_word(credit.get("lender")), lender_word(loan.get("LenderName"))
    return a is None or b is None or a == b


def _take(items, test):
    for item in items:
        if test(item):
            items.remove(item)
            return item
    return None


def pair_liens(title_entries, prefi_loans, credit_trades):
    """Pair the three sources' liens into obligations, each counted once.

    1. Title lien <-> Pre-Fi OpenLoan: same recorded amount or date.
    2. Credit trade <-> Pre-Fi OpenLoan: credit_is_prefi.
    3. A credit trade still unpaired <-> a title lien still without credit, of
       the same role (first / second / heloc). The title carries no balance,
       so role is all there is to go on.
    Anything left is its own group: a lien only one source sees.
    """
    prefi_left = [loan for loan in prefi_loans or [] if isinstance(loan, dict)]
    groups = []
    for entry in title_entries or []:
        loan = _take(prefi_left, lambda l, e=entry: same_recorded_loan(e, l))
        groups.append(LienGroup(title=entry, prefi=loan))
    groups += [LienGroup(prefi=loan) for loan in prefi_left]

    credit_left = [c for c in credit_trades or [] if num(c.get("balance"))]
    for group in groups:
        if group.prefi is not None:
            group.credit = _take(
                credit_left, lambda c, g=group: credit_is_prefi(c, g.prefi)
            )
    for group in groups:
        if group.credit is None and group.title is not None:
            role = title_role(group.title)
            group.credit = _take(credit_left, lambda c, r=role: c.get("role") == r)
    groups += [LienGroup(credit=c) for c in credit_left]
    return groups


def lien_counts(groups):
    """(credit, title, Pre-Fi) open-lien counts over the paired groups."""
    return tuple(sum(1 for g in groups if s in g.sources) for s in SOURCES)
