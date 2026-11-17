"""Reconcile the title's lien history with the credit file, lien by lien.

The title (a RealEstateAPI PropertyDetail payload) says WHICH liens sit on the
house: position, loan type code, recording date, open, the amount recorded.
The credit file says HOW MUCH is owed and what is paid, but as bureau totals
(the sum and the largest of the mortgage trades, a home-equity balance hidden
in all_balances, revolving) or, after a soft pull, as itemized rows. Neither
alone is right: the bureau folds a HELOC into the mortgage total, carries
another property's mortgage in the same total, and files a credit-union line
as revolving; the title keeps refinanced liens "open" for years when the
release is never recorded, and is pulled later than the credit file.

reconcile() pairs them by deduction, every step testable on its own:

1. Title as of the credit file. Liens recorded after the file's date are set
   aside (no credit figure can hold them), and a first lien they replaced is
   put back: it was open on that date.
2. Balance bands. A closed-end loan owes between its amortized balance at
   the year's rate less RATE_BAND (YEAR_RATE, PMMS) and its recorded amount;
   a line owes between 0 and its recorded line. Nothing owes more than it
   was recorded for (LINE_SLACK covers accrued interest and fees).
3. The first lien. The title lien the credit file's largest trade IS (same
   loan date or original amount, and a balance the loan can physically
   have), else the open first-position lien, else the newest open first-type
   lien. A credit line is the first only when no mortgage is on the title.
4. Credit units to liens. The largest trade, the rest of the mortgage total
   (the gap), the bureau's home-equity balance, a line found in revolving by
   its payment, a second mortgage on file: each goes to the lien whose band
   holds it.
5. Leftovers. Title first: a bureau home-equity balance no title lien takes
   is not a lien on the subject but `unverified`, for a rep to confirm.
   Mortgage debt no title lien explains is another property's. A title line no credit unit explains is
   paid down or undrawn ($0); a closed-end title lien with none was repaid
   and never released (released, flagged for the rep).
6. Off the title (place_off_title, after reconcile). A mortgage trade no
   subject title lien explains goes to the non-primary Pre-Fi property whose
   title lien it is, else whose OpenLoan it is: positive evidence only. With
   neither, a missing or free-and-clear subject title is likelier stale than
   right (27 of 27 such trades on the soft-pull population were the client's
   own liens), so the trade stays on the subject, flagged title_may_be_stale.
   Only debt beyond what a title listing liens shows is UNASSIGNED: never on
   the subject's liens, CLTV or payoff, flagged unassigned_mortgage_debt with
   a hint for the rep (Product Lead rulings 2026-10-26).

reconcile() takes the first unit that fits in a fixed type order. A unit can
fit two liens (a gap that is either a junior's balance or another property's
loan), so interpretations() enumerates every feasible one-to-one reading, each
a Recon with its own deduced statuses (unverified = a line the title lacks,
other_property, undrawn, released = repaid and never released), and bound()
gives a borrower-facing figure's least favorable value over them and whether
they fall in different tiers (verify before release).

Pure: no database, no Django. The caller passes the stored credit fields and,
precomputed, the two derived units the engine already has (bureau home equity
and the revolving line split).
"""

import bisect
import dataclasses
import datetime
import re
from dataclasses import dataclass, field
from typing import List, Optional

# Freddie Mac PMMS 30-year fixed, annual average, percent. Only the band
# around it is used, to bound a balance; never as a loan's rate.
YEAR_RATE = {
    2000: 8.05,
    2001: 6.97,
    2002: 6.54,
    2003: 5.83,
    2004: 5.84,
    2005: 5.87,
    2006: 6.41,
    2007: 6.34,
    2008: 6.03,
    2009: 5.04,
    2010: 4.69,
    2011: 4.45,
    2012: 3.66,
    2013: 3.98,
    2014: 4.17,
    2015: 3.85,
    2016: 3.65,
    2017: 3.99,
    2018: 4.54,
    2019: 3.94,
    2020: 3.11,
    2021: 2.96,
    2022: 5.34,
    2023: 6.81,
    2024: 6.72,
    2025: 6.62,
    2026: 6.30,
}
RATE_BAND = 1.5  # points below the year's rate: the fastest plausible paydown
BAND_SLACK = 0.10  # on a band's low end: curtailments, recasts
SAME_LOAN_DAYS = 60  # credit loan date this close to the deed's = same loan
SAME_LOAN_AMOUNT = 0.02  # or its original amount this close
MIN_UNIT = 10000.0  # credit balances under this are rounding, not a lien
LINE_SLACK = 1.10  # nothing owes more than recorded, past accrued interest and fees
HELOC_PAYMENT_RATE = 0.0088
# A trade is a property's OpenLoan when the balances agree this closely.
OPEN_LOAN_BAND = 0.10
# Under this share of the subject's first, a loan opened after it reads as a junior
# on the same house (a new HELOC not yet recorded), not a whole other mortgage.
JUNIOR_SHARE = 0.35
JUNIOR_CATEGORIES = {"heloc", "second_mortgage"}  # home-equity, line, second
TITLE_MAY_BE_STALE = "title may be stale, re-pull title"
UNASSIGNED_HINTS = {
    "possible_subject_lien": "possible lien on this home, verify",
    "possible_other_property": "possible other property, add it",
}
DEFAULT_TERM = 360

FIRST, HELOC, SECOND, OTHER = "first", "heloc", "second", "other_property"
PRIORITY = {1: "FirstLien", 2: "SecondLien", 3: "ThirdLien"}
# MISMO LienPriorityType for a lien on another property: no position on the subject.
NOT_SECURED = "Other"
POSITION = {"First": 1, "Second": 2, "Third": 3}
# loanTypeCode: lines (LOC; W = open-end mortgage with future advances, how credit
# unions record a HELOC) and closed-end seconds (stand-alone second, down-payment second).
LINE_CODES = {"LOC", "W"}
SECOND_CODES = {"SAS", "SDP"}


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0.0
    return f if f == f else 0.0


def _date(v):
    if not v:
        return None
    s = str(v).strip()
    if s.endswith(".0"):
        s = s[:-2]
    try:
        if len(s) == 8 and s.isdigit():
            return datetime.date(int(s[:4]), int(s[4:6]), int(s[6:8]))
        return datetime.date.fromisoformat(s[:10])
    except ValueError:
        return None


@dataclass(eq=False)
class TitleLien:
    mortgage_id: Optional[str]
    position: Optional[int]
    code: Optional[str]
    is_line: bool
    is_second: bool
    amount: float
    date: Optional[datetime.date]
    open: bool
    term_months: int
    lender: Optional[str]

    @classmethod
    def from_entry(cls, m):
        code = (m.get("loanTypeCode") or "").upper() or None
        kind = (m.get("loanType") or "").lower()
        term = (
            int(_num(m.get("term"))) if (m.get("termType") or "Month") == "Month" else 0
        )
        return cls(
            mortgage_id=(
                str(m.get("mortgageId")) if m.get("mortgageId") is not None else None
            ),
            position=POSITION.get(m.get("position")),
            code=code,
            is_line=code in LINE_CODES or "credit line" in kind or "heloc" in kind,
            is_second=code in SECOND_CODES,
            amount=_num(m.get("amount")),
            date=_date(m.get("documentDate")) or _date(m.get("recordingDate")),
            open=bool(m.get("open")),
            term_months=term or DEFAULT_TERM,
            lender=m.get("lenderName"),
        )

    @property
    def first_type(self):
        return not self.is_line and not self.is_second


@dataclass
class Lien:
    role: str  # first / heloc / second / other_property
    # MISMO LienPriorityType; NOT_SECURED off the subject, None when unverified
    priority: Optional[str]
    balance: Optional[float]  # None = owed but unknown
    payment: Optional[float]
    source: str  # where the balance came from
    title: Optional[TitleLien] = None
    confidence: float = 0.0
    evidence: List[str] = field(default_factory=list)
    lender: Optional[str] = None  # the credit file's name for it (soft-pull rows only)
    credit_limit: Optional[float] = None  # a line's limit on the soft pull
    property_ref: Optional[str] = None  # the other property it is on (place_off_title)
    category: Optional[str] = None  # the soft-pull row's category
    opened_year: Optional[int] = None  # the trade's year opened, when the row has it
    flag: Optional[str] = (
        None  # title_may_be_stale / unassigned_mortgage_debt (place_off_title)
    )
    hint: Optional[str] = None  # UNASSIGNED_HINTS key, for an unassigned lien

    @property
    def secured_by_subject(self):
        return self.role != OTHER


@dataclass
class Recon:
    liens: List[Lien]
    released: List[TitleLien]  # open on title, deduced paid or replaced
    later: List[TitleLien]  # recorded after the credit file
    flags: List[str]
    # Title first: second-lien debt the credit file shows with no open second
    # lien on the title. Not a lien on the subject; a rep verifies it.
    unverified: List[Lien] = field(default_factory=list)

    def total(self, *roles):
        return sum(l.balance or 0.0 for l in self.liens if l.role in roles)


def title_liens(payload):
    """Every lien the title records, newest first (mortgageHistory, else currentMortgages)."""
    data = (payload or {}).get("data", payload) or {}
    entries = data.get("mortgageHistory") or data.get("currentMortgages") or []
    liens = [TitleLien.from_entry(m) for m in entries if isinstance(m, dict)]
    return sorted(liens, key=lambda l: l.date or datetime.date.min, reverse=True)


def amortized_balance(amount, rate_pct, term_months, start, as_of):
    """Scheduled balance of a level-payment loan; the amount if not yet started."""
    if not start or not as_of or amount <= 0:
        return amount
    n = (as_of.year - start.year) * 12 + as_of.month - start.month
    if n <= 0:
        return amount
    if n >= term_months:
        return 0.0
    r = rate_pct / 1200.0
    if r <= 0:
        return amount * (1 - n / term_months)
    growth = (1 + r) ** n
    payment = amount * r / (1 - (1 + r) ** -term_months)
    return amount * growth - payment * (growth - 1) / r


def balance_band(lien, as_of):
    """(low, high) for what a title lien can owe on `as_of`."""
    high = lien.amount * LINE_SLACK
    if lien.is_line:
        return 0.0, high
    base = YEAR_RATE.get(lien.date.year if lien.date else 0, 5.0)
    # A lower rate pays down faster, so it bounds the balance from below.
    low = amortized_balance(
        lien.amount, max(base - RATE_BAND, 0.5), lien.term_months, lien.date, as_of
    )
    return low * (1 - BAND_SLACK), high


def _fits(balance, band):
    return band[0] <= balance <= band[1]


def _before(lien, as_of):
    return not (as_of and lien.date and lien.date > as_of)


def same_loan(lien, credit, as_of):
    """The credit file's largest trade is this deed's loan.

    Its loan date or original amount says so, and its balance is one the loan
    can have: the file's loan fields describe the NEWEST mortgage, which is not
    always the largest balance.
    """
    od, oa = _date(credit.get("original_loan_date")), _num(
        credit.get("original_loan_amount")
    )
    named = (lien.date and od and abs((lien.date - od).days) <= SAME_LOAN_DAYS) or (
        oa and lien.amount and abs(oa - lien.amount) <= SAME_LOAN_AMOUNT * lien.amount
    )
    H = _num(credit.get("mortgage_highest_balance"))
    return bool(named) and H > 0 and _fits(H, balance_band(lien, as_of))


def title_as_of(liens, as_of):
    """(open, later): the liens open on the credit file's date, and those recorded after it.

    A lien recorded after the date can close an earlier one (a refinance), so
    the newest first-type lien before the date, closed on today's title, is put
    back when a first-type lien recorded after the date is what closed it.
    """
    later = [l for l in liens if l.open and not _before(l, as_of)]
    before = [l for l in liens if _before(l, as_of)]
    open_ = [l for l in before if l.open]
    if any(l.first_type for l in later):
        prior = next(
            (l for l in before if l.first_type), None
        )  # liens are newest first
        if prior is not None and not prior.open:
            open_.append(prior)
    return open_, later


def _deduce_first(liens, open_, credit, as_of):
    """The first lien on the credit file's date (module docstring, step 3) and why.

    When the loan the credit file names was itself refinanced before the file's
    date (a first-type lien recorded after it, still before the date), the file
    predates the refinance: its largest trade is the paid-off loan, and the
    newer lien is the first.
    """
    hit = next(
        (
            l
            for l in liens
            if l.first_type and _before(l, as_of) and same_loan(l, credit, as_of)
        ),
        None,
    )
    if hit is not None:
        # A refinance of the first is itself in first position and of a size to repay it,
        # and the file's largest trade is not already its balance.
        H = _num(credit.get("mortgage_highest_balance"))
        newer = [
            l
            for l in open_
            if l.first_type
            and l.position in (None, 1)
            and hit.date
            and l.date
            and l.date > hit.date
            and l.amount >= 0.5 * hit.amount
            and (not hit.open or not _fits(H, balance_band(l, as_of)))
        ]
        if newer:
            return newer[0], "refinanced after the credit file's loan"
        return hit, "credit file names this loan"
    firsts = [l for l in open_ if l.first_type]
    pos1 = next((l for l in firsts if l.position == 1), None)
    if pos1 is not None:
        return pos1, "first position on title"
    if firsts:
        return firsts[0], "newest open first-type lien"
    line = next((l for l in open_ if l.is_line and l.position == 1), None)
    return line, "credit line in first position"


def expected_balance(lien, as_of):
    """The scheduled balance at the year's rate: the estimate when no credit figure holds the lien."""
    rate = YEAR_RATE.get(lien.date.year if lien.date else 0, 5.0)
    return amortized_balance(lien.amount, rate, lien.term_months, lien.date, as_of)


def reconcile(payload, credit, as_of, home_equity=0.0, revolving_line=0.0, rows=None):
    """Reconcile one subject property's title with the client's credit file.

    credit: the financial_status fields by name (mortgage_overall_balance,
            mortgage_highest_balance, mortgage_monthly_payment,
            mortgage_highest_payment, original_loan_amount, original_loan_date,
            second_mortgage_balance, second_mortgage_monthly_payment).
    as_of:  the credit file's date (financial_status.data_as_of).
    home_equity: the bureau's home-equity balance (services.bureau_home_equity).
    revolving_line: a line found in revolving by its payment
            (services.heloc_in_revolving_by_payment against the title's line).
    rows:   soft-pull rows [{category, balance, payment, credit_limit}] (real estate,
            and revolving: a line filed there is matched by its limit), which
            replace the bureau totals when present.
    """
    credit = credit or {}
    liens, later, first, why, juniors, stale = _as_of_set(payload, credit, as_of)
    if rows:
        recon = _reconcile_rows(first, juniors, stale, rows, as_of)
    else:
        recon = _reconcile_bureau(
            first, why, juniors, stale, credit, as_of, home_equity, revolving_line
        )
    return _stamp(recon, liens, later)


def _as_of_set(payload, credit, as_of):
    """(liens, later, first, why, juniors, stale): the title as of the credit file, steps 1 and 3."""
    liens = title_liens(payload)
    open_, later = title_as_of(liens, as_of)
    first, why = _deduce_first(liens, open_, credit, as_of)
    # An older first-type lien still "open" was likely repaid by the first and never
    # released; a later one in a junior position is a subordinate lien (partial claim,
    # piggyback) and is owed.
    stale = [
        l
        for l in open_
        if l.first_type
        and l is not first
        and not (
            first
            and first.date
            and l.date
            and l.date > first.date
            and (l.position or 1) > 1
        )
    ]
    juniors = [l for l in open_ if l is not first and l not in stale]
    return liens, later, first, why, juniors, stale


def _stamp(recon, liens, later):
    recon.later = later
    if later:
        recon.flags.insert(0, "title_lien_recorded_after_credit_file")
    if not liens:
        recon.flags.insert(0, "no_title_record")
    return recon


def interpretations(
    payload, credit, as_of, home_equity=0.0, revolving_line=0.0, rows=None
):
    """Every feasible reading of the credit file against the title, as Recons (reconcile()'s arguments).

    Units (the gap, bureau home equity, a line in revolving, a second on file)
    and the first lien's junior and stale liens form a graph, an edge where a
    unit fits a lien's band; each connected component is enumerated on its own
    and the readings are their cross product. A reading is dropped when an
    item left over has no admissible status (_may_go_unassigned), and
    unverified debt is read both ways (_with_untitled_lines). The greedy
    reconcile() is one of them, unless a typed second's absorption made a unit
    fit only after it was taken (see _assign). [] = no feasible reading: verify.
    """
    credit = credit or {}
    liens, later, first, why, juniors, stale = _as_of_set(payload, credit, as_of)
    if rows:
        # shortcut: itemized rows are matched one way (each row is one account);
        # enumerate them too if two rows ever fit one lien on the soft-pull population.
        return _with_untitled_lines(
            [_stamp(_reconcile_rows(first, juniors, stale, rows, as_of), liens, later)]
        )
    setup = _bureau_units(
        first, why, juniors, stale, credit, as_of, home_equity, revolving_line
    )
    pools, ordered = setup[2], setup[3]
    edges = {
        l: [
            src
            for src in _unit_order(l)
            if pools[src][0] > MIN_UNIT and _fits(pools[src][0], balance_band(l, as_of))
        ]
        for l in ordered
    }
    picks = [{}]
    for comp in _components(ordered, edges):
        picks = [{**p, **q} for p in picks for q in _matchings(comp, edges, set())]
    readings = (_assign(*setup, as_of, pick=p) for p in picks)
    return _with_untitled_lines(
        [_stamp(r, liens, later) for r in readings if r is not None]
    )


def _with_untitled_lines(readings):
    """Each reading with unverified second-lien debt, and its twin where that debt is a
    line on the subject the title does not show yet (claim 1(g)(i)), so a bound never
    leaves it out. The export (reconcile()) keeps it unverified until a rep confirms."""
    out = []
    for r in readings:
        out.append(r)
        if r.unverified:
            owed = [
                dataclasses.replace(
                    l,
                    priority=PRIORITY[2],
                    evidence=l.evidence + ["read as a line on the subject"],
                )
                for l in r.unverified
            ]
            out.append(
                dataclasses.replace(
                    r, liens=r.liens + owed, unverified=[], flags=list(r.flags)
                )
            )
    return out


def _components(liens, edges):
    """The liens grouped by connected component of the unit-lien graph (shared units, transitively)."""
    comps = []
    for l in liens:
        touching = [c for c in comps if any(set(edges[l]) & set(edges[m]) for m in c)]
        comps = [c for c in comps if not any(c is t for t in touching)]
        comps.append([m for c in touching for m in c] + [l])
    return comps


def _may_go_unassigned(lien):
    """A lien no unit takes has a deduced status: a line is undrawn, a closed-end lien
    open on the title was repaid and never released. One the title shows closed (put
    back by title_as_of) has its release recorded after the file's date: it was owed."""
    return lien.is_line or lien.open


def _matchings(liens, edges, used):
    """Depth-first: every one-to-one pick {lien: unit} for these liens, pruned where a lien left over has no status."""
    if not liens:
        yield {}
        return
    lien, rest = liens[0], liens[1:]
    for src in edges[lien]:
        if src not in used:
            for m in _matchings(rest, edges, used | {src}):
                yield {lien: src, **m}
    if _may_go_unassigned(lien):
        yield from _matchings(rest, edges, used)


# Patent only (claims 11, 23): monthly savings bands no offer / $0-249 / $250-499 / $500+,
# for bound(). Salvador 2026-10-26: not wired into any workflow yet.
SAVINGS_TIERS = [0, 250, 500]


def bound(readings, figure, tiers=SAVINGS_TIERS):
    """(least favorable value, verify) of a borrower-facing figure over every reading.

    figure(recon) -> number, higher = better for the borrower (savings, cash
    available; negate a payment). tiers: the tier schedule's ascending cut
    points (SAVINGS_TIERS: below $0, $0-249, $250-499, $500+). verify is True when the
    readings put the figure in different tiers, or there is no reading.
    """
    values = [figure(r) for r in readings]
    if not values:
        return None, True
    return min(values), len({bisect.bisect_right(tiers, v) for v in values}) > 1


def _same_debt_in_bureau(pools, balance):
    """A second on file is a trade the bureau already counts: take it out there.

    Typed on Edit Profile, it usually sits in the mortgage total (the gap over
    the largest trade) or the bureau's home-equity balance, and left there it
    would come back as "other property" or unverified debt: the same loan twice.
    Up to its balance leaves those pools, gap first, its payment in step.
    services._absorb_stated_second applies the same rule to the profile.
    """
    left = balance
    for src in ("credit_gap", "credit_home_equity"):
        bal, pmt = pools[src]
        taken = min(bal, left)
        if taken <= 0:
            continue
        rest = bal - taken
        pools[src] = [rest, pmt * rest / bal if pmt is not None else None]
        left -= taken


def _unit_order(lien):
    """The units a lien can take, in the order the greedy pick offers them."""
    if lien.is_line:
        return ["credit_home_equity", "credit_revolving", "credit_gap", "file_second"]
    if lien.is_second:  # a stand-alone second is a home-equity loan to the bureau
        return ["file_second", "credit_home_equity", "credit_gap"]
    return [
        "file_second",
        "credit_gap",
        "credit_home_equity",
    ]  # a VA / conventional junior is a mortgage trade


def _reconcile_bureau(
    first, why, juniors, stale, credit, as_of, home_equity, revolving_line
):
    return _assign(
        *_bureau_units(
            first, why, juniors, stale, credit, as_of, home_equity, revolving_line
        ),
        as_of,
    )


def _bureau_units(
    first, why, juniors, stale, credit, as_of, home_equity, revolving_line
):
    """(out, flags, pools, ordered, stale, MP): the first lien placed, and the units and liens left to pair."""
    out, flags = [], []
    H = _num(credit.get("mortgage_highest_balance"))
    O = max(_num(credit.get("mortgage_overall_balance")), H)
    MP, HP = _num(credit.get("mortgage_monthly_payment")), _num(
        credit.get("mortgage_highest_payment")
    )
    gap, gap_pmt = O - H, (MP - HP if HP > 0 else None)

    if first is not None and first.is_line and H > first.amount * LINE_SLACK:
        # The largest trade cannot be this line: an unrecorded (or wrongly released) mortgage is first.
        juniors, first = [first] + juniors, None
        flags.append("first_mortgage_not_on_title")
    if first is None:
        if H > MIN_UNIT:
            out.append(
                Lien(
                    FIRST,
                    PRIORITY[1],
                    H,
                    HP or MP or None,
                    "credit_highest",
                    None,
                    0.5,
                    ["no first lien on title on the credit file's date"],
                )
            )
    elif why == "refinanced after the credit file's loan":
        est = expected_balance(first, as_of)
        out.append(
            Lien(
                FIRST,
                PRIORITY[1],
                est,
                None,
                "amortized",
                first,
                0.6,
                [
                    why,
                    f"scheduled balance of the {first.amount:,.0f} recorded {first.date}",
                ],
            )
        )
        out.append(
            Lien(
                OTHER,
                NOT_SECURED,
                0.0,
                0.0,
                "credit_highest",
                None,
                0.6,
                [f"largest trade {H:,.0f} is the loan the refinance paid off"],
            )
        )
        flags.append("credit_file_predates_refinance")
        gap = gap if gap > MIN_UNIT else 0.0
    else:
        band = balance_band(first, as_of)
        if H > 0 and _fits(H, band):
            conf = 0.95 if why == "credit file names this loan" else 0.8
            out.append(
                Lien(
                    FIRST,
                    PRIORITY[1],
                    H,
                    HP or None,
                    "credit_highest",
                    first,
                    conf,
                    [
                        why,
                        f"largest trade {H:,.0f} within {band[0]:,.0f}-{band[1]:,.0f}",
                    ],
                )
            )
        elif gap > MIN_UNIT and _fits(gap, band):
            out.append(
                Lien(
                    FIRST,
                    PRIORITY[1],
                    gap,
                    gap_pmt,
                    "credit_gap",
                    first,
                    0.7,
                    [
                        "largest trade is another loan; the rest of the total fits the deed"
                    ],
                )
            )
            out.append(
                Lien(
                    OTHER,
                    NOT_SECURED,
                    H,
                    HP or None,
                    "credit_highest",
                    None,
                    0.7,
                    [f"largest trade {H:,.0f} outside the first's band"],
                )
            )
            gap, gap_pmt = 0.0, None
        elif H > 0:
            out.append(
                Lien(
                    FIRST,
                    PRIORITY[1],
                    H,
                    HP or None,
                    "credit_highest",
                    first,
                    0.4,
                    [
                        f"largest trade {H:,.0f} outside the band {band[0]:,.0f}-{band[1]:,.0f}"
                    ],
                )
            )
            flags.append("first_lien_balance_unconfirmed")
        else:
            out.append(
                Lien(
                    FIRST,
                    PRIORITY[1],
                    None,
                    None,
                    "unknown",
                    first,
                    0.3,
                    ["no mortgage trade on the credit file"],
                )
            )
            flags.append("title_lien_without_credit_balance")

    pools = {
        "credit_home_equity": [max(_num(home_equity), 0.0), None],
        "credit_gap": [gap if gap > MIN_UNIT else 0.0, gap_pmt],
        "credit_revolving": [max(_num(revolving_line), 0.0), None],
        "file_second": [
            _num(credit.get("second_mortgage_balance")),
            _num(credit.get("second_mortgage_monthly_payment")) or None,
        ],
    }
    ordered = (
        sorted(
            juniors,
            key=lambda l: (l.position or 9, -(l.date or datetime.date.min).toordinal()),
        )
        + stale
    )
    return out, flags, pools, ordered, stale, MP


def _assign(out, flags, pools, ordered, stale, MP, as_of, pick=None):
    """Pair the units with the liens and deduce what is left (steps 4 and 5) as a Recon.

    pick=None: each lien takes the first unit in _unit_order that fits (the
    greedy reading). pick={lien: unit}: that reading, None when a unit no longer
    fits once a second on file has taken its share of it.
    """
    out = [dataclasses.replace(l, evidence=list(l.evidence)) for l in out]
    flags, pools, released = list(flags), {k: list(v) for k, v in pools.items()}, []
    for lien in ordered:
        band = balance_band(lien, as_of)
        fits = lambda src: pools[src][0] > MIN_UNIT and _fits(pools[src][0], band)
        if pick is None:
            src = next((s for s in _unit_order(lien) if fits(s)), None)
        else:
            src = pick.get(lien)
            if src is not None and not fits(src):
                return None
        taken = None
        if src is not None:
            taken = (src, *pools[src])
            pools[src] = [0.0, None]
        role = HELOC if lien.is_line else SECOND
        prio = PRIORITY[lien.position if lien.position in (2, 3) else 2]
        if taken:
            src, bal, pmt = taken
            if src == "file_second":
                _same_debt_in_bureau(pools, bal)
            if pmt is None and lien.is_line:
                pmt = HELOC_PAYMENT_RATE * bal
            out.append(
                Lien(
                    role,
                    prio,
                    bal,
                    pmt,
                    src,
                    lien,
                    0.75 if src == "credit_gap" else 0.85,
                    [f"{src} {bal:,.0f} within 0-{band[1]:,.0f}"],
                )
            )
        elif lien.is_line:
            out.append(
                Lien(
                    role,
                    prio,
                    0.0,
                    0.0,
                    "undrawn",
                    lien,
                    0.6,
                    ["no credit balance fits the line"],
                )
            )
        elif not lien.open:
            # Closed on today's title, put back as of the file's date: its release was
            # recorded after that date, so it was owed then, at a balance no unit holds.
            out.append(
                Lien(
                    role,
                    prio,
                    None,
                    None,
                    "unknown",
                    lien,
                    0.3,
                    ["released on the title after the credit file's date: owed then"],
                )
            )
            flags.append("title_lien_without_credit_balance")
        else:
            # A closed-end loan the credit file does not carry is, 14 times in 18 on the
            # soft-pull population, one the title never released: paid.
            released.append(lien)
            if lien not in stale:
                flags.append("title_lien_without_credit_balance")

    unverified = []
    he = pools["credit_home_equity"][0]
    if he > MIN_UNIT:
        # On the soft-pull population about half of these are real lines the
        # title does not show yet, and half are not this house's: a rep decides.
        unverified.append(
            Lien(
                HELOC,
                None,
                he,
                HELOC_PAYMENT_RATE * he,
                "credit_home_equity",
                None,
                0.5,
                ["bureau home-equity debt, but no open second lien on the title"],
            )
        )
        flags.append("home_equity_without_title_lien")
    if pools["credit_gap"][0] > MIN_UNIT:
        out.append(
            Lien(
                OTHER,
                NOT_SECURED,
                pools["credit_gap"][0],
                pools["credit_gap"][1],
                "credit_gap",
                None,
                0.6,
                ["mortgage debt beyond the title's liens"],
            )
        )
    # Without the largest trade's own payment, the first pays what is left of the
    # mortgage payment once the liens carved out of the total take theirs.
    first_lien = next(
        (l for l in out if l.role == FIRST and l.source == "credit_highest"), None
    )
    if first_lien is not None and first_lien.payment is None and MP > 0:
        carved = sum(l.payment or 0.0 for l in out if l.source == "credit_gap")
        first_lien.payment = max(MP - carved, 0.0)
    return Recon(out, released, [], flags, unverified)


def _reconcile_rows(first, juniors, stale, rows, as_of):
    """Itemized soft-pull rows: each row is one account, so only who-is-who is deduced."""
    out, released, flags = [], [], []
    rows = sorted(
        (
            {**r, "balance": _num(r.get("balance")), "payment": _num(r.get("payment"))}
            for r in rows
            if _num(r.get("balance")) > 0
        ),
        key=lambda r: -r["balance"],
    )
    limit = lambda r: _num(r.get("credit_limit"))
    title_lines = [l for l in juniors + ([first] if first else []) if l.is_line]
    # A line the bureau files as revolving is the title's line when its limit is the line's.
    lines = [
        r
        for r in rows
        if r.get("category") == "heloc"
        or (
            r.get("category") == "revolving"
            and any(
                limit(r) and abs(limit(r) - l.amount) <= SAME_LOAN_AMOUNT * l.amount
                for l in title_lines
            )
        )
    ]
    seconds = [r for r in rows if r.get("category") == "second_mortgage"]
    mortgages = [r for r in rows if r.get("category") == "mortgage"]
    if first is not None and first.is_line and mortgages:
        juniors, first = [first] + juniors, None
    if mortgages:
        # The subject's first is the largest row the deed can be (its lender, or a
        # balance in its band); a bigger row is another property's mortgage.
        r = next((m for m in mortgages if _is_deed(first, m, as_of)), mortgages[0])
        mortgages.remove(r)
        out.append(
            Lien(
                FIRST,
                PRIORITY[1],
                r["balance"],
                r["payment"],
                "soft_pull",
                first,
                0.95 if first else 0.6,
                **_row_ids(r),
            )
        )
    for lien in sorted(juniors, key=lambda l: l.position or 9) + stale:
        band = balance_band(lien, as_of)
        pool = (
            (lines + seconds + mortgages)
            if lien.is_line
            else (seconds + mortgages + lines)
        )
        pick = next(
            (
                r
                for r in pool
                if lien.is_line
                and limit(r)
                and abs(limit(r) - lien.amount) <= 0.02 * lien.amount
            ),
            None,
        )
        pick = pick or next((r for r in pool if _fits(r["balance"], band)), None)
        role = HELOC if lien.is_line else SECOND
        prio = PRIORITY[lien.position if lien.position in (2, 3) else 2]
        if pick:
            for p in (lines, seconds, mortgages):
                if pick in p:
                    p.remove(pick)
            out.append(
                Lien(
                    role,
                    prio,
                    pick["balance"],
                    pick["payment"],
                    "soft_pull",
                    lien,
                    0.9,
                    **_row_ids(pick),
                )
            )
        elif lien in stale and lien.open:
            released.append(lien)
        else:
            out.append(
                Lien(
                    role,
                    prio,
                    0.0 if lien.is_line else None,
                    0.0 if lien.is_line else None,
                    "undrawn" if lien.is_line else "unknown",
                    lien,
                    0.5,
                )
            )
    unverified = [
        Lien(
            HELOC if r.get("category") == "heloc" else SECOND,
            None,
            r["balance"],
            r["payment"],
            "soft_pull",
            None,
            0.5,
            ["soft-pull second-lien row, but no open second lien on the title"],
            **_row_ids(r),
        )
        for r in lines + seconds
    ]
    if unverified:
        flags.append("soft_pull_junior_without_title_lien")
    for r in mortgages:
        out.append(
            Lien(
                OTHER,
                NOT_SECURED,
                r["balance"],
                r["payment"],
                "soft_pull",
                None,
                0.7,
                ["mortgage row beyond the title's liens"],
                **_row_ids(r),
            )
        )
    return Recon(out, released, [], flags, unverified)


def _row_ids(r):
    return {
        "lender": r.get("lender"),
        "credit_limit": _num(r.get("credit_limit")) or None,
        "category": r.get("category"),
        "opened_year": r.get("opened_year"),
    }


def _is_deed(lien, row, as_of):
    if lien is None:
        return False
    a, b = _lender_word(lien.lender), _lender_word(row.get("lender"))
    return (a is not None and a == b) or _fits(
        row["balance"], balance_band(lien, as_of)
    )


def _lender_word(name):
    words = re.findall(r"[A-Z0-9]+", str(name or "").upper().replace(".", ""))
    return words[0] if words else None


def _is_open_loan(lien, loan):
    """The trade is this county OpenLoan: balances within OPEN_LOAN_BAND and, when both
    names are known, the same lender.

    shortcut: lenders compare by their first word ("WELLS FARGO BANK NA" = "Wells
    Fargo Home Mtg"), since bureau and county spell names differently; upgrade to a
    lender alias table if two lenders sharing a first word ever collide.
    """
    est = _num(loan.get("EstimatedBalance"))
    if est <= 0 or abs(lien.balance - est) > OPEN_LOAN_BAND * est:
        return False
    a, b = _lender_word(lien.lender), _lender_word(loan.get("LenderName"))
    return a is None or b is None or a == b


def _is_title_lien(lien, title_lien, as_of):
    """The trade is this open title lien: its lender, or a balance it can owe."""
    a, b = _lender_word(lien.lender), _lender_word(title_lien.lender)
    return (a is not None and a == b) or _fits(
        lien.balance, balance_band(title_lien, as_of)
    )


def unassigned_hint(lien, first):
    """possible_subject_lien for a junior-looking loan, else possible_other_property.

    Junior-looking: a home-equity / line / second type, or under JUNIOR_SHARE of
    the subject's first and opened after it. Anything else (a mortgage-sized
    loan, or nothing to go on) is likelier a property Pre-Fi did not list.
    """
    first_date = first.title.date if first and first.title else None
    later_and_small = (
        first_date is not None
        and first.balance
        and lien.opened_year
        and int(lien.opened_year) > first_date.year
        and lien.balance < JUNIOR_SHARE * first.balance
    )
    if lien.category in JUNIOR_CATEGORIES or later_and_small:
        return "possible_subject_lien"
    return "possible_other_property"


def place_off_title(recon, properties, as_of, title_lists_liens):
    """Place each mortgage trade no subject title lien explains (module docstring, step 6).

    properties: the client's NON-primary properties, [{"ref", "title_liens":
                [TitleLien open on as_of] (that property's own title, when on
                file), "open_loans": [{"LenderName", "EstimatedBalance"}]
                (Pre-Fi OpenLoans[])}].
    title_lists_liens: the subject's title is on file and shows open liens on as_of.
    Mutates recon: a trade another property's title, else its OpenLoan, shows
    becomes OTHER on that property; the rest stay on the subject flagged
    title_may_be_stale, or, when the title lists liens, are unassigned with a hint.
    """
    title_liens = [
        (p["ref"], t) for p in properties for t in p.get("title_liens") or []
    ]
    open_loans = [(p["ref"], l) for p in properties for l in p.get("open_loans") or []]
    steps = [
        (title_liens, lambda lien, t: _is_title_lien(lien, t, as_of), "title"),
        (open_loans, _is_open_loan, "Pre-Fi OpenLoan"),
    ]
    unexplained = []
    for lien in recon.liens:
        if lien.title is not None or not lien.balance:
            continue
        for candidates, matches, what in steps:
            hit = next((x for x in candidates if matches(lien, x[1])), None)
            if hit is not None:
                candidates.remove(hit)
                lien.role, lien.priority, lien.property_ref = OTHER, None, hit[0]
                lien.evidence.append(f"{what} lien on property {hit[0]}")
                break
        else:
            unexplained.append(lien)
    if not unexplained:
        return
    if not title_lists_liens:
        # Ruling 2026-10-26: unless a title-matched first exists, the first is the
        # largest closed-end mortgage; a HELOC is first only as the one loan kept.
        titled_first = any(l.role == FIRST and l.title is not None for l in recon.liens)
        is_line = lambda l: l.role == HELOC or l.category == "heloc"
        closed = [l for l in unexplained if not is_line(l)]
        first = None
        if not titled_first and closed:
            first = max(closed, key=lambda l: l.balance)
        elif not titled_first and len(unexplained) == 1:
            first = unexplained[0]
        for lien in unexplained:
            lien.role = HELOC if is_line(lien) else FIRST if lien is first else SECOND
            lien.priority = PRIORITY[1] if lien is first else PRIORITY[2]
            lien.flag = "title_may_be_stale"
            lien.evidence.append("no or free-and-clear title: kept on the subject")
        recon.flags.append("title_may_be_stale")
        return
    for lien in unexplained:
        lien.role, lien.priority = OTHER, None
    first = next((l for l in recon.liens if l.role == FIRST), None)
    for lien in unexplained:
        lien.flag = "unassigned_mortgage_debt"
        lien.hint = unassigned_hint(lien, first)
        lien.evidence.append("no title lien or other property explains it")
    recon.flags.append("unassigned_mortgage_debt")
