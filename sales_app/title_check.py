"""Cross-check a client's file against their title record.

Runs every time a rep opens the client page. The title record (PropertyRecord,
a RealEstateAPI PropertyDetail payload) and the file (financial_status, mostly
credit-bureau data) describe the same house and loan from two directions, so
a disagreement means one of them is wrong -- or the client is not who, or
where, the file says.

Each disagreement is a Finding:

* ERROR    -- the file cannot be trusted for a quote until a rep looks:
              the client is not on the title, or the loan type the program
              depends on is not the one recorded. The client page disables
              Email, Generate and Marketing while any error is open.
* WARNING  -- a figure that disagrees past its tolerance. Shown, resolvable,
              never blocking.
* INFO     -- context (a stale record, a blank the title could fill).

A conflict between two figures (or two dates) also carries a match: how close
the file's value is to the title's, 0 to 1. It decides who acts:

* 90% or closer  -- the title's value is written to the file automatically on
                    the next open of the client page (AUTO_APPLIED).
* 70% to 90%     -- the title's value is offered as a suggestion; the rep
                    approves it or keeps the file's.
* under 70%      -- a plain conflict: the two describe different things often
                    enough that neither side is presumed right.

Only conflicts the tolerances below already flag are scored. A difference
inside a tolerance is rounding and the file keeps its value. Errors, new
loans, blanks and acknowledge-only rows have no match. A deed term off the
five-year grid is never written automatically (STANDARD_TERM_MONTHS).

A rep resolves a finding by taking the title's value (written to the file),
keeping the file's, or acknowledging it with a note. TitleCheckResolution
records the choice against the finding's fingerprint -- the two values it
compared -- so the same disagreement stays quiet and a NEW one reopens it.

Things this deliberately does NOT flag, because they legitimately differ:

* Lender name. The deed names the ORIGINATING lender; the bureau names the
  SERVICER (see PropertyRecord). They differ on most sold-on loans.
* HELOC balance against the deed's line amount. The deed records the line
  set at origination, not what is owed (see completeness/registry.py).

Pre-Fi is the third source (realestate_crossval.py). When the client's
primary Pre-Fi property is passed in, each figure check also reads Pre-Fi's
value for it, and the row says which "2 of 3 agree". Where Pre-Fi backs the
file against the title, the title's value is no longer suggested or written
automatically; where Pre-Fi backs the title against the file, "Use Pre-Fi" is
offered beside "Use title". A Pre-Fi value that disagrees with a title and file
that agree is a note (INFO), never a write. Lien counts are taken over paired
liens: one loan the three sources each see is one lien, not three.

Pure: run_checks() reads what it is handed and touches no database, so every
rule is testable without fixtures.
"""

import datetime
import hashlib
import operator
import re
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from typing import List, Optional, Sequence, Tuple

from sales_app.client_types import (
    LEVEL_CASHOUT_GENERAL,
    LEVEL_CONVENTIONAL,
    LEVEL_FHA,
    LEVEL_IRRRL,
    LEVEL_TO_DISPLAY,
    LEVEL_TO_TYPE_FIELD,
    LEVEL_VA_CASHOUT,
)
from sales_app.completeness.deed import (
    _is_credit_line,
    _mortgage_entries,
    pinned_first_mortgage,
)
from sales_app.completeness.fetch import COOLDOWN_DAYS
from sales_app import realestate_crossval as rx
from sales_app.date_formats import parse_date, parse_purchase_date
from sales_app.property_sold import client_has_sold, person_is_named_in, sale_summary

ERROR = "error"
WARNING = "warning"
INFO = "info"
SEVERITY_ORDER = {ERROR: 0, WARNING: 1, INFO: 2}

USE_TITLE = "use_title"
USE_PREFI = "use_prefi"
KEEP_FILE = "keep_file"
ACKNOWLEDGE = "acknowledged"
# Written by the page, not a rep: a match at or past AUTO_APPLY_MATCH.
AUTO_APPLIED = "auto_applied"

# Match bands (see the module docstring).
AUTO_APPLY_MATCH = 0.90
SUGGEST_MATCH = 0.70
# Dates score by days apart over a year: 36 days ~ 90%, 110 days ~ 70%.
DATE_MATCH_SPAN_DAYS = 365
# Program terms come in whole multiples of five years. A deed term that isn't
# one (350 months on a 30-year loan) is counted from signing to maturity and
# is short by the first-payment gap: never written without a rep. On the
# soft-pull benchmark, 60 of 86 term rows a 90% band would have written were
# 360 -> 350.
STANDARD_TERM_MONTHS = 60

# Tolerances. A difference inside these is formatting or rounding, not a
# conflict worth a rep's time.
AMOUNT_TOLERANCE_PCT = Decimal("0.01")  # original loan amount
AMOUNT_TOLERANCE_MIN = Decimal("1000")
LOAN_DATE_TOLERANCE_DAYS = 31  # deed signing vs bureau open date
RATE_TOLERANCE = Decimal("0.125")  # one eighth: deeds carry eighths, the file 2dp
BALANCE_TOLERANCE_PCT = Decimal("0.15")  # the vendor's balance is an estimate
VALUE_TOLERANCE_PCT = Decimal("0.15")  # two AVMs rarely agree closer than this
TAX_TOLERANCE_PCT = Decimal("0.25")
PRICE_TOLERANCE_PCT = Decimal("0.02")
PURCHASE_DATE_TOLERANCE_DAYS = 31

# Levels whose program depends on the loan the client holds now
# (client_types.LEVEL_TO_CURRENT_LOAN_TYPE).
EXPECTED_LOAN_TYPE = {1: "VA", 2: "VA", 3: "FHA", 6: "Conventional"}

# Level 8 is Cash-Out for clients WITHOUT VA entitlement (EXSTNGIMPL-339). A
# VA loan on the title means they have it, and VA Cash-Out may fit better.
LEVEL_CASHOUT_NO_VA = 8

# The file types that fit the loan the title records, best first. "Use title"
# on a loan-type row changes the file to one of these; the rep picks when
# there is more than one (a VA loan: cash-out or IRRRL).
TITLE_TYPE_LEVELS = {
    "VA": (LEVEL_VA_CASHOUT, LEVEL_IRRRL),
    "FHA": (LEVEL_FHA,),
    "Conventional": (LEVEL_CONVENTIONAL, LEVEL_CASHOUT_GENERAL),
}

# The input a loan-type row writes: the Edit page's Type picker.
TYPE_INPUT = "type"

# The file's way of saying "no date": purchase_date 01/01/1900.
_PLACEHOLDER_YEARS = (1900,)

# Findings that exist only because Pre-Fi was read: Pre-Fi is the outlier, or
# the check needs all three sources. Their fingerprint covers Pre-Fi's value.
PREFI_KEY_PREFIX = "prefi_"


@dataclass(frozen=True)
class Finding:
    key: str
    severity: str
    label: str
    message: str
    title_display: str = ""
    file_display: str = ""
    # When set, "Use title value" writes `title_input` through the Edit
    # form's parsing (extract_financial_status_data) under this input name.
    input_name: Optional[str] = None
    title_input: Optional[str] = None
    # More (input name, title value) pairs written with it, for a finding that
    # covers several fields at once (a new loan: its amount and its date).
    also: Tuple[Tuple[str, str], ...] = ()
    # When set, the values "Use title value" may write instead of
    # `title_input`, as (value, label); the rep picks one (a file type).
    options: Tuple[Tuple[str, str], ...] = ()
    # Errors need a reason on file before they stop blocking.
    note_required: bool = False
    # How close the file is to the title, 0-1, for a figure or date conflict
    # (see the module docstring). None: not scored, a rep decides.
    match: Optional[float] = None
    # False when the title's value is known to be unreliable enough that even
    # a close match is only a suggestion (a deed term off the program grid).
    can_auto_apply: bool = True
    # Pre-Fi, the third source: its value, and which sources agree.
    prefi_display: str = ""
    evidence: str = ""
    # When set, "Use Pre-Fi" writes this under `input_name` (Pre-Fi and the
    # title agree; the file is the outlier).
    prefi_input: Optional[str] = None

    @property
    def fingerprint(self):
        raw = f"{self.key}|{self.title_display}|{self.file_display}"
        # Only Pre-Fi findings carry Pre-Fi's value in the fingerprint, so an
        # answer given before Pre-Fi was read still silences the same values.
        if self.key.startswith(PREFI_KEY_PREFIX):
            raw += f"|{self.prefi_display}"
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]

    @property
    def title_inputs(self):
        """Every Edit-form input "Use title value" writes, by name."""
        inputs = (
            {self.input_name: self.title_input}
            if self.input_name and self.title_input
            else {}
        )
        inputs.update(dict(self.also))
        return inputs

    @property
    def actions(self):
        if self.input_name and self.title_input:
            # An error the file keeps needs a reason, so "keep" is the
            # acknowledgement with its note, not a bare Keep file.
            keep = ACKNOWLEDGE if self.note_required else KEEP_FILE
            if self.prefi_input:
                return (USE_TITLE, USE_PREFI, keep)
            return (USE_TITLE, keep)
        return (ACKNOWLEDGE,)

    def option_label(self, value):
        """The label of one of `options`, or None when it isn't one."""
        return dict(self.options).get(value)

    @property
    def blocking(self):
        return self.severity == ERROR

    @property
    def auto_apply(self):
        """Close enough that the title's value is written without asking."""
        return (
            self.can_auto_apply
            and self.match is not None
            and self.match >= AUTO_APPLY_MATCH
            and USE_TITLE in self.actions
            and not self.note_required
        )

    @property
    def suggested(self):
        """Close enough to offer the title's value for a rep to approve."""
        return (
            self.match is not None
            and SUGGEST_MATCH <= self.match
            and (self.match < AUTO_APPLY_MATCH or not self.can_auto_apply)
            and USE_TITLE in self.actions
        )

    @property
    def match_display(self):
        """'96% match', or "" when unscored. Floored so 89.6% never reads 90%."""
        return f"{int(self.match * 100)}% match" if self.match is not None else ""


@dataclass
class TitleCheck:
    """Everything the page needs: open findings, resolved ones, and context."""

    status: str  # "checked" | "no_record" | "unusable"
    summary: str = ""
    fetched_on: Optional[datetime.datetime] = None
    open: List[Finding] = field(default_factory=list)
    resolved: List[tuple] = field(default_factory=list)  # (Finding, resolution)
    # Title values a rep applied. Once applied the two sides agree, so there
    # is no finding left to pair them with -- they are kept here instead, so
    # the panel still says who changed the file and when.
    applied: List[tuple] = field(default_factory=list)  # (label, resolution)
    # False when answers can't be saved (the resolutions table is missing).
    # The findings still show; the buttons and the lock don't, because a lock
    # nobody can lift would freeze Email, Generate and Marketing for good.
    can_resolve: bool = True
    notice: str = ""
    # The original loan amount and date on both sides, shown on every open
    # whether or not they disagree (loan_facts).
    loan: Optional["LoanFacts"] = None

    @property
    def blocking(self):
        return self.can_resolve and any(finding.blocking for finding in self.open)

    @property
    def resolved_count(self):
        return len(self.resolved) + len(self.applied)

    @property
    def error_count(self):
        return sum(1 for finding in self.open if finding.severity == ERROR)

    @property
    def warning_count(self):
        return sum(1 for finding in self.open if finding.severity == WARNING)


# ---------------------------------------------------------------- parsing


def _num(value):
    """A Decimal from a vendor or file value, or None. Zero is None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value).replace(",", "").replace("$", "").strip())
    except (InvalidOperation, ValueError):
        return None
    return number if number > 0 else None


def _vendor_date(value):
    """'2025-11-25T00:00:00.000Z' or '2025-11-25' -> date, else None."""
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _file_date(value, parse=parse_date):
    """A financial_status date -> date. Placeholders read as None."""
    parsed = parse(value)
    return None if parsed is None or parsed.year in _PLACEHOLDER_YEARS else parsed


def _loan_type(entry):
    """Normalise a deed mortgage entry's type to VA / FHA / Conventional."""
    code = str(entry.get("loanTypeCode") or "").strip().upper()
    label = str(entry.get("loanType") or "").strip().lower()
    if code == "VA" or label == "va":
        return "VA"
    if code == "FHA" or label == "fha":
        return "FHA"
    if code in ("CNV", "CONV") or label.startswith("conv"):
        return "Conventional"
    return None


def _level(level, fs):
    try:
        return int(level if level is not None else fs.level)
    except (TypeError, ValueError):
        return None


def _money(value):
    return f"${value:,.0f}" if value is not None else "blank"


def _plain(value):
    """A Decimal as the plain text the Edit form parses."""
    return format(value.normalize(), "f") if value is not None else None


def _us(date):
    return date.strftime("%m/%d/%Y") if date else "blank"


def _pct_apart(a, b):
    return abs(a - b) / max(a, b)


def _ratio_match(a, b):
    """Smaller over larger: $270,000 vs $300,000 is a 90% match."""
    return float(min(a, b) / max(a, b))


def _date_match(a, b):
    """1 - days apart / DATE_MATCH_SPAN_DAYS, floored at 0."""
    return max(0.0, 1 - abs((a - b).days) / DATE_MATCH_SPAN_DAYS)


def _type_options(title_type):
    """(Type picker value, label) for each file type the title's loan fits."""
    return tuple(
        (LEVEL_TO_TYPE_FIELD[level], LEVEL_TO_DISPLAY[level])
        for level in TITLE_TYPE_LEVELS[title_type]
    )


def _is_new_loan(title_date, file_date):
    """The title's loan was signed after the file's, past the date tolerance."""
    return bool(
        title_date
        and file_date
        and (title_date - file_date).days > LOAN_DATE_TOLERANCE_DAYS
    )


def _amount_and_date(amount, date):
    """'$303,000 · 12/02/2013', for a row that shows both on one line."""
    if amount is None and date is None:
        return "blank"
    return f"{_money(amount)} · {_us(date)}"


_NOT_ALNUM = re.compile(r"[^A-Z0-9]+")


def _street_key(address):
    """'9606 Portal Ct, Summerville SC' -> '9606PORTALCT', for comparing."""
    street = str(address or "").split(",")[0]
    return _NOT_ALNUM.sub("", street.upper())


# ----------------------------------------------------------------- checks


def run_checks(user, financial_status, record, level=None, now=None, prefi=None):
    """Every finding for this client, worst first. Pure; see module docstring.

    `record` is the client's PropertyRecord (any outcome) or None.
    `level` is financial_status.level, passed separately so a caller can
    check a level it is about to save.
    `prefi` is the client's primary Pre-Fi property (PropertyEntry) or None.
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    payload = getattr(record, "payload", None)
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return []

    findings = []

    # The record was pulled for an address. If the client's address has
    # changed since, every other comparison is against the wrong house.
    if _street_key(getattr(record, "address_used", "")) != _street_key(user.address):
        return [
            Finding(
                key="address",
                severity=WARNING,
                label="Address",
                message=(
                    "The title record is for a different address than the client's. "
                    "Re-pull the title from Property Data before trusting it."
                ),
                title_display=str(getattr(record, "address_used", "") or ""),
                file_display=str(user.address or ""),
            )
        ]

    findings += _ownership(user, data)
    if financial_status is not None:
        findings += _loan_checks(user, financial_status, payload, level)
        findings += _property_checks(user, financial_status, data)
        if prefi is not None:
            _prefi_checks(user, financial_status, payload, data, prefi, findings)

    fetched_at = getattr(record, "fetched_at", None)
    if fetched_at and fetched_at < now - datetime.timedelta(days=COOLDOWN_DAYS):
        findings.append(
            Finding(
                key="stale",
                severity=INFO,
                label="Title record age",
                message=(
                    f"The title record is more than {COOLDOWN_DAYS} days old. "
                    "A refinance or sale since then would not show here."
                ),
                title_display=_us(fetched_at.date()),
            )
        )

    return sorted(findings, key=lambda f: SEVERITY_ORDER[f.severity])


def _ownership(user, data):
    owner_info = data.get("ownerInfo") or {}
    owners = [
        str(owner_info.get(field) or "").strip()
        for field in ("owner1FullName", "owner2FullName")
    ]
    owners = [name for name in owners if name]
    named = any(
        person_is_named_in(user.first_name, user.last_name, name) for name in owners
    )

    findings = []
    if not named:
        if client_has_sold(data, user.first_name, user.last_name):
            sale = sale_summary(data)
            sold_on = _vendor_date(sale.get("sale_date"))
            message = (
                f"The title shows the client sold this home"
                f"{' on ' + _us(sold_on) if sold_on else ''}"
                f"{' to ' + sale['buyers'] if sale.get('buyers') else ''}."
            )
        else:
            message = (
                "The client isn't named as an owner on the title. Check the name "
                "on the file, or whether the home is held in a trust or by a spouse."
            )
        findings.append(
            Finding(
                key="ownership",
                severity=ERROR,
                label="Ownership",
                message=message,
                title_display="; ".join(owners) or "no owner listed",
                file_display=f"{user.first_name or ''} {user.last_name or ''}".strip(),
                note_required=True,
            )
        )

    if owner_info.get("ownerOccupied") is False or data.get("ownerOccupied") is False:
        findings.append(
            Finding(
                key="owner_occupied",
                severity=WARNING,
                label="Occupancy",
                message=(
                    "The title marks this home as not owner-occupied. An investment "
                    "property changes which programs the client qualifies for."
                ),
                title_display="Not owner-occupied",
            )
        )
    return findings


def _loan_checks(user, fs, payload, level):
    findings = []
    loan = pinned_first_mortgage(payload)
    entries = _mortgage_entries(payload)
    file_balance = _num(fs.mortgage_highest_balance) or _num(
        fs.mortgage_overall_balance
    )

    if loan is None:
        if entries:
            # Mortgages on record but none pinned as the first: comparing
            # loan figures would be a guess about which loan is which.
            return findings
        if file_balance:
            findings.append(
                Finding(
                    key="no_mortgage",
                    severity=WARNING,
                    label="Mortgage",
                    message=(
                        "The credit file shows a mortgage, but the title records no "
                        "open mortgage on this home. It may be on another property."
                    ),
                    title_display="No mortgage",
                    file_display=_money(file_balance),
                )
            )
        return findings

    # Loan type -- the program depends on it.
    title_type = _loan_type(loan)
    expected = EXPECTED_LOAN_TYPE.get(_level(level, fs))
    if title_type and expected and title_type != expected:
        options = _type_options(title_type)
        findings.append(
            Finding(
                key="loan_type",
                severity=ERROR,
                label="Loan type",
                message=(
                    f"The client is set up as {expected}, but the title records a "
                    f"{title_type} first mortgage. If the title is right, change the "
                    "file's type here; if the file is, say why."
                ),
                title_display=title_type,
                file_display=expected,
                note_required=True,
                input_name=TYPE_INPUT,
                title_input=options[0][0],
                options=options,
            )
        )

    if title_type == "VA" and _level(level, fs) == LEVEL_CASHOUT_NO_VA:
        options = _type_options("VA")
        findings.append(
            Finding(
                key="va_entitlement",
                severity=WARNING,
                label="Loan type",
                message=(
                    "The client is set up as Cash-Out (no VA entitlement), but the "
                    "title records a VA first mortgage. They may qualify for VA Cash-Out."
                ),
                title_display="VA",
                file_display="Cash-Out",
                input_name=TYPE_INPUT,
                title_input=options[0][0],
                options=options,
            )
        )

    title_amount = _num(loan.get("amount"))
    file_amount = _num(fs.original_loan_amount)
    title_date = _vendor_date(loan.get("documentDate"))
    file_date = _file_date(fs.original_loan_date)

    # A newer loan on the title: the client refinanced after the credit data
    # was pulled, so the file's amount and date both describe the old loan.
    # One row carries both, on one line, and "Use title" writes both.
    if _is_new_loan(title_date, file_date):
        also = (("original_loan_date", _us(title_date)),)
        findings.append(
            Finding(
                key="new_loan",
                severity=WARNING,
                label="New loan",
                message=(
                    f"The title records a newer loan, signed {_us(title_date)}. The client "
                    "appears to have refinanced since the credit data was pulled, so the "
                    "file's original loan amount and date describe the old loan."
                ),
                title_display=_amount_and_date(title_amount, title_date),
                file_display=_amount_and_date(file_amount, file_date),
                input_name=(
                    "original_loan_amount" if title_amount else "original_loan_date"
                ),
                title_input=_plain(title_amount) if title_amount else _us(title_date),
                also=also if title_amount else (),
            )
        )
        title_amount = title_date = None  # covered above

    # Original loan amount.
    if title_amount:
        if file_amount is None:
            findings.append(
                _fill(
                    "original_loan_amount",
                    "Original loan amount",
                    _money(title_amount),
                    _plain(title_amount),
                )
            )
        elif abs(title_amount - file_amount) > max(
            AMOUNT_TOLERANCE_MIN, title_amount * AMOUNT_TOLERANCE_PCT
        ):
            findings.append(
                _conflict(
                    "original_loan_amount",
                    "Original loan amount",
                    "The title records a different original loan amount.",
                    _money(title_amount),
                    _money(file_amount),
                    _plain(title_amount),
                    match=_ratio_match(title_amount, file_amount),
                )
            )

    # Original loan date: deed signing date vs the file's.
    if title_date:
        if file_date is None:
            findings.append(
                _fill(
                    "original_loan_date",
                    "Original loan date",
                    _us(title_date),
                    _us(title_date),
                )
            )
        elif abs((title_date - file_date).days) > LOAN_DATE_TOLERANCE_DAYS:
            findings.append(
                _conflict(
                    "original_loan_date",
                    "Original loan date",
                    # A later title date is a new loan (above), so the title's is the older.
                    "The title records the loan being signed earlier than the file says. "
                    "A recent refinance may not be recorded on the title yet.",
                    _us(title_date),
                    _us(file_date),
                    _us(title_date),
                    match=_date_match(title_date, file_date),
                )
            )

    # Term.
    try:
        title_term = int(str(loan.get("term") or "").strip() or 0) or None
    except ValueError:
        title_term = None
    file_term = fs.mortgage_term_length or None
    if title_term and file_term and title_term != file_term:
        findings.append(
            _conflict(
                "mortgage_term_length",
                "Mortgage term",
                "The title records a different loan term.",
                f"{title_term} months",
                f"{file_term} months",
                str(title_term),
                input_name="mortgage_current_term_length",
                match=_ratio_match(title_term, file_term),
                can_auto_apply=title_term % STANDARD_TERM_MONTHS == 0,
            )
        )

    # Rate. The vendor leaves it null on roughly half of records.
    title_rate = _num(loan.get("interestRate"))
    file_rate = _num(fs.mortgage_current_rate)
    if title_rate and file_rate and abs(title_rate - file_rate) > RATE_TOLERANCE:
        findings.append(
            _conflict(
                "mortgage_current_rate",
                "Mortgage rate",
                "The title records a different interest rate. Every savings figure "
                "on this file is built on the rate.",
                f"{title_rate}%",
                f"{file_rate}%",
                _plain(title_rate),
                match=_ratio_match(title_rate, file_rate),
            )
        )

    # Current balance: the vendor's estimate against the bureau's figure.
    # Acknowledge only -- the bureau is the better source for what is owed.
    title_balance = _num((payload.get("data") or {}).get("estimatedMortgageBalance"))
    if (
        title_balance
        and file_balance
        and _pct_apart(title_balance, file_balance) > BALANCE_TOLERANCE_PCT
    ):
        findings.append(
            Finding(
                key="mortgage_balance",
                severity=WARNING,
                label="Mortgage balance",
                message=(
                    "The title's estimated balance is more than "
                    f"{BALANCE_TOLERANCE_PCT:.0%} away from the credit file's. One of "
                    "them may be a different loan."
                ),
                title_display=_money(title_balance),
                file_display=_money(file_balance),
            )
        )

    # Other liens on the title the file doesn't carry.
    others = [entry for entry in entries if entry is not loan]
    has_line = any(_is_credit_line(entry) for entry in others)
    second_loans = [entry for entry in others if not _is_credit_line(entry)]
    file_has_second = bool(fs.mortgage_secondary_number) or _num(
        fs.second_mortgage_balance
    )
    if second_loans and not file_has_second:
        findings.append(_second_mortgage(fs, payload, second_loans))
    if has_line and not _num(fs.heloc_balance):
        findings.append(
            _heloc_in_revolving(fs, [e for e in others if _is_credit_line(e)])
        )

    escrow = _escrow(user, fs, payload, loan)
    if escrow is not None:
        findings.append(escrow)
    return findings


def _escrow(user, fs, payload, loan):
    """A government loan whose payment can't hold P&I, tax and insurance.

    VA and FHA payments are escrowed almost without exception, so rebuilding
    P&I + tax + a believable premium from the title's loan and the file's tax
    bill should land on the reported payment (escrow_check.py). When it
    doesn't, this lists the explanations the numbers support, so a rep can
    confirm one on the Soft Pull page.
    """
    from sales_app.escrow_check import check_escrow

    data = payload.get("data") or {}
    rate = _num(getattr(fs, "mortgage_current_rate", None))
    term = None
    try:
        term = int(str(loan.get("term") or "").strip() or 0) or None
    except ValueError:
        pass
    term = term or getattr(fs, "mortgage_term_length", None) or 360
    sale = _vendor_date((data.get("lastSale") or {}).get("saleDate")) or _vendor_date(
        data.get("lastSaleDate")
    )
    result = check_escrow(
        loan_type=_loan_type(loan),
        state=getattr(user, "state", None),
        payment=_num(getattr(fs, "mortgage_monthly_payment", None)),
        amount=_num(loan.get("amount")),
        term=term,
        rate=float(rate) if rate is not None else None,
        origination=_vendor_date(loan.get("documentDate") or loan.get("recordingDate")),
        purchase_date=sale
        or _file_date(getattr(fs, "purchase_date", None), parse_purchase_date),
        tax_annual=_num(getattr(fs, "property_taxes", None)),
        home_value=_num(getattr(fs, "home_market_value", None)),
        improvement_value=_num(
            (data.get("taxInfo") or {}).get("marketImprovementValue")
        ),
        current_balance=_num(getattr(fs, "mortgage_highest_balance", None))
        or _num(getattr(fs, "mortgage_overall_balance", None)),
        tax_exempt_confirmed=getattr(fs, "property_tax_exempt", None),
        insurance_escrowed_confirmed=getattr(fs, "insurance_escrowed", None),
    )
    if result is None or result.consistent:
        return None
    kind = _loan_type(loan)
    built = (
        f"P&I of {_money(Decimal(round(result.principal_interest)))} at {result.rate:.3f}% ({result.rate_basis})"
        f" plus {_money(Decimal(round(result.tax_monthly)))} of tax"
        + (
            f" and {_money(Decimal(round(result.mip_monthly)))} of MIP"
            if result.mip_monthly
            else ""
        )
    )
    if result.explanations:
        reasons = " ".join(f"{e.label}: {e.detail}" for e in result.explanations)
    else:
        reasons = "None of the usual explanations fits the numbers; check the mortgage statement."
    return Finding(
        key="escrow",
        severity=WARNING,
        label="Escrow",
        message=(
            f"{kind} payments are escrowed, but the {_money(Decimal(round(result.payment)))} payment doesn't "
            f"fit the loan on record: {built} leaves {_money(Decimal(round(result.room_monthly)))} a month "
            f"for insurance. {reasons} Record the answer on the Soft Pull page "
            "(Property tax exempt, Insurance in escrow)."
        ),
        title_display="; ".join(e.label for e in result.explanations) or "unexplained",
        file_display=f"{_money(Decimal(round(result.payment)))} a month",
    )


def _second_mortgage(fs, payload, entries):
    """A second mortgage on the title the file doesn't carry, and what the file does now.

    The profile replaces the modeled debt by, and up to, its balance and
    prices it from the deed (title_second_mortgage.py). This shows those
    figures. The title column holds only the recorded facts, so the finding's
    fingerprint doesn't change as the balance amortizes.
    """
    from sales_app.services import installment_debt_excluding_student
    from sales_app.title_second_mortgage import (
        in_mortgage_total,
        replace_modeled_debt,
        title_second_mortgage,
    )

    biggest = max(entries, key=lambda e: _num(e.get("amount")) or 0)
    amount = _num(biggest.get("amount"))
    signed = _vendor_date(biggest.get("documentDate") or biggest.get("recordingDate"))
    title_display = (
        f"{_money(amount)} signed {_us(signed)}"
        if amount and signed
        else _money(amount) if amount else f"{len(entries)} more loan(s)"
    )
    if len(entries) > 1:
        title_display += f" (+{len(entries) - 1} more)"

    second = title_second_mortgage(
        payload,
        file_date=getattr(fs, "data_as_of", None) or getattr(fs, "created_at", None),
    )
    if second is not None and in_mortgage_total(
        second.balance,
        getattr(fs, "mortgage_overall_balance", None),
        getattr(fs, "mortgage_highest_balance", None),
    ):
        second = None
    if second is None:
        message = (
            "The title records another loan the file doesn't show as a second mortgage. "
            "It isn't one the file can hold (a refinance, recorded after the file, or "
            "already in its mortgage total), or its amount or term isn't on record, so "
            "the file is unchanged."
        )
    else:
        installment = installment_debt_excluding_student(
            {
                "installmentDebt": getattr(fs, "installment_debt", None),
                "installmentDebtWoStudentDebt": getattr(
                    fs, "installment_debt_wo_student_loan", None
                ),
                "studentLoanBalance": getattr(fs, "student_loan_balance", None),
            }
        )
        moved = replace_modeled_debt(
            second.balance,
            second.payment,
            installment,
            0,
            getattr(fs, "resolving_debt", None),
            0,
            getattr(fs, "bankcard_balance", None),
        )
        lender = f" from {second.lender}" if second.lender else ""
        rate = f"{second.rate:g}%" + (
            ""
            if second.rate_from_title
            else " (the deed has no rate; home-equity rate assumed)"
        )
        message = (
            f"The title records a {_money(Decimal(round(second.amount)))} second mortgage{lender} the "
            f"file doesn't show. At {rate} over {second.term_months} months it pays "
            f"{_money(Decimal(round(second.payment)))} a month, with about "
            f"{_money(Decimal(round(second.balance)))} still owed. The file now counts it as a second "
            "mortgage and takes up to that balance back out of the debt it modeled for it"
            + (
                f": about {_money(Decimal(round(moved.from_installment)))} of installment"
                if moved.from_installment
                else ""
            )
            + (
                f" and {_money(Decimal(round(moved.from_revolving)))} of revolving"
                if moved.from_revolving
                else ""
            )
            + ". Confirm the balance and payment on a soft pull."
        )
    return Finding(
        key="second_mortgage",
        severity=WARNING,
        label="Second mortgage",
        message=message,
        title_display=title_display,
        file_display="none",
    )


def _heloc_in_revolving(fs, lines):
    """The title's credit line, and how much of revolving its payment says it is.

    A credit-union or bank HELOC often reports to the bureau as revolving, so
    the file carries it as card debt at card interest. When the revolving
    payment is too low for cards alone, the profile already splits the line
    out (services.heloc_in_revolving_by_payment); this says so, with the
    figures. A line revolving doesn't hide (likely undrawn) stays a note.
    """
    from sales_app.services import heloc_in_revolving_by_payment

    line = max(lines, key=lambda e: _num(e.get("amount")) or 0)
    line_amount = _num(line.get("amount"))
    revolving = _num(getattr(fs, "resolving_debt", None)) or Decimal(0)
    payment = _num(getattr(fs, "resolving_debt_monthly_payment", None)) or Decimal(0)
    drawn = heloc_in_revolving_by_payment(
        revolving, payment, line_amount, getattr(fs, "bankcard_balance", None)
    )
    lender = str(line.get("lenderName") or "").strip()
    recorded = _vendor_date(line.get("documentDate") or line.get("recordingDate"))
    about = (
        (f"{_money(line_amount)} credit line" if line_amount else "credit line")
        + (f" from {lender}" if lender else "")
        + (f", recorded {_us(recorded)}" if recorded else "")
    )
    if not drawn:
        return Finding(
            key="heloc",
            severity=INFO,
            label="HELOC",
            message=(
                f"The title records a {about}, and the file has no HELOC balance. The "
                "revolving payment looks like cards alone, so the line may be undrawn. "
                "Check the credit report for what is owed on it."
            ),
            title_display="Credit line on record",
            file_display="blank",
        )
    share = drawn / float(revolving) if revolving else 0
    return Finding(
        key="heloc_in_revolving",
        severity=WARNING,
        label="HELOC",
        message=(
            f"The title records a {about}, but the credit file reports no home-equity "
            f"balance. Its {_money(payment)} revolving payment is {float(payment) / float(revolving):.2%} of the "
            f"{_money(revolving)} balance, too low for cards alone (about 3%), so about "
            f"{_money(Decimal(round(drawn)))} ({share:.0%}) of it is this HELOC. The file now counts that as a "
            "HELOC, priced at the HELOC rate, instead of card debt. Confirm the draw on a soft pull."
        ),
        title_display=(
            f"{_money(line_amount)} line, about {_money(Decimal(round(drawn)))} drawn"
            if line_amount
            else f"about {_money(Decimal(round(drawn)))} drawn"
        ),
        file_display=f"{_money(revolving)} revolving, no HELOC",
    )


def _property_checks(user, fs, data):
    findings = []

    # Home value.
    title_value = _num(data.get("estimatedValue"))
    file_value = _num(fs.home_market_value)
    if (
        title_value
        and file_value
        and _pct_apart(title_value, file_value) > VALUE_TOLERANCE_PCT
    ):
        findings.append(
            _conflict(
                "home_market_value",
                "Home value",
                f"The title's estimated value is more than {VALUE_TOLERANCE_PCT:.0%} "
                "away from the file's.",
                _money(title_value),
                _money(file_value),
                _plain(title_value),
                severity=WARNING,
                match=_ratio_match(title_value, file_value),
            )
        )

    # Purchase price and date -- only when the client bought it in the last
    # sale. A transfer or a later buyer's sale says nothing about their purchase.
    last_sale = data.get("lastSale") or {}
    if person_is_named_in(user.first_name, user.last_name, last_sale.get("buyerNames")):
        sale_date = _vendor_date(last_sale.get("saleDate"))
        file_purchase = _file_date(fs.purchase_date, parse_purchase_date)
        if sale_date:
            if file_purchase is None:
                findings.append(
                    _fill(
                        "purchase_date", "Purchase date", _us(sale_date), _us(sale_date)
                    )
                )
            elif abs((sale_date - file_purchase).days) > PURCHASE_DATE_TOLERANCE_DAYS:
                findings.append(
                    _conflict(
                        "purchase_date",
                        "Purchase date",
                        "The title records a different purchase date.",
                        _us(sale_date),
                        _us(file_purchase),
                        _us(sale_date),
                        match=_date_match(sale_date, file_purchase),
                    )
                )
        sale_amount = _num(last_sale.get("saleAmount"))
        file_price = _num(fs.purchase_price)
        if sale_amount:
            if file_price is None:
                findings.append(
                    _fill(
                        "purchase_price",
                        "Purchase price",
                        _money(sale_amount),
                        _plain(sale_amount),
                    )
                )
            elif _pct_apart(sale_amount, file_price) > PRICE_TOLERANCE_PCT:
                findings.append(
                    _conflict(
                        "purchase_price",
                        "Purchase price",
                        "The title records a different sale price.",
                        _money(sale_amount),
                        _money(file_price),
                        _plain(sale_amount),
                        match=_ratio_match(sale_amount, file_price),
                    )
                )

    # Property taxes: the county bill is annual, and so is the column.
    title_tax = _num((data.get("taxInfo") or {}).get("taxAmount"))
    file_tax = _num(fs.property_taxes)
    if title_tax and file_tax and _pct_apart(title_tax, file_tax) > TAX_TOLERANCE_PCT:
        monthly = _pct_apart(title_tax, file_tax * 12) <= TAX_TOLERANCE_PCT
        findings.append(
            _conflict(
                "property_taxes",
                "Property taxes",
                (
                    "The file's figure looks monthly; the column holds the annual amount."
                    if monthly
                    else "The county's tax bill differs from the file's annual figure."
                ),
                f"{_money(title_tax)}/yr",
                f"{_money(file_tax)}/yr",
                _plain(title_tax),
                match=_ratio_match(title_tax, file_tax),
            )
        )
    return findings


# --------------------------------------------------------- Pre-Fi, three-way


def _pct(value):
    return f"{value.normalize():f}%"


def _credit_units(fs):
    """The file's liens on the subject, as pair_liens() reads credit trades.

    The largest trade is the first; the bureau's second-mortgage and HELOC
    balances are the others. The rest of mortgage_overall_balance is left out:
    it is as likely another property's mortgage as this one's.
    """
    units = (
        (
            _num(fs.mortgage_highest_balance) or _num(fs.mortgage_overall_balance),
            getattr(fs, "lender", None),
            rx.FIRST,
        ),
        (_num(getattr(fs, "second_mortgage_balance", None)), None, rx.SECOND),
        (_num(getattr(fs, "heloc_balance", None)), None, rx.HELOC),
    )
    return [
        {"balance": balance, "lender": lender, "role": role}
        for balance, lender, role in units
        if balance
    ]


def _people(names):
    """Pre-Fi's "John Smith / Jane Smith" in the comma form person_is_named_in splits."""
    return re.sub(r"\s*[/&;]\s*", ", ", str(names or "").strip())


def _prefi_checks(user, fs, payload, data, prefi, findings):
    """Read Pre-Fi as the third source on each check; edits `findings` in place.

    A check that already disagrees (title vs file) gains Pre-Fi's value and
    which sources agree. A check where the title and file agree but Pre-Fi
    doesn't gains a note. A check with any source missing is left alone.
    """
    raw = getattr(prefi, "raw_payload", None)
    raw = raw if isinstance(raw, dict) else {}
    groups = rx.pair_liens(
        _mortgage_entries(payload), raw.get("OpenLoans"), _credit_units(fs)
    )
    loan = pinned_first_mortgage(payload)
    # Pre-Fi's view of the title's first mortgage: the OpenLoan paired with it.
    first = next(
        (g.prefi for g in groups if loan is not None and g.title is loan), None
    )
    by_key = {finding.key: i for i, finding in enumerate(findings)}

    rows = [
        (
            "home_market_value",
            "Home value",
            _num(fs.home_market_value),
            _num(data.get("estimatedValue")),
            _num(getattr(prefi, "estimated_value", None)),
            rx.pct_close(VALUE_TOLERANCE_PCT),
            _money,
            True,
        )
    ]
    if loan is not None and first is not None:
        file_date = _file_date(fs.original_loan_date)
        title_date = _vendor_date(loan.get("documentDate"))
        prefi_date = rx.vendor_date(first.get("RecordingDate"))
        if "new_loan" in by_key:
            # The title's loan is newer than the file's: is Pre-Fi's too?
            rows.append(
                ("new_loan", "New loan", file_date, title_date, prefi_date)
                + (rx.date_close, _us, False)
            )
        else:
            rows += [
                (
                    "original_loan_amount",
                    "Original loan amount",
                    _num(fs.original_loan_amount),
                    _num(loan.get("amount")),
                    _num(first.get("Amount")),
                    rx.amount_close,
                    _money,
                    True,
                ),
                # Pre-Fi has the recording date, not the signing date: compared
                # within the same 31 days, never written to the file.
                (
                    "original_loan_date",
                    "Original loan date",
                    file_date,
                    title_date,
                    prefi_date,
                    rx.date_close,
                    _us,
                    False,
                ),
            ]
        rows += [
            (
                "mortgage_current_rate",
                "Mortgage rate",
                _num(fs.mortgage_current_rate),
                _num(loan.get("interestRate")),
                rx.prefi_rate(first),
                lambda a, b: abs(a - b) <= RATE_TOLERANCE,
                _pct,
                True,
            ),
            (
                "mortgage_balance",
                "Mortgage balance",
                _num(fs.mortgage_highest_balance) or _num(fs.mortgage_overall_balance),
                _num(data.get("estimatedMortgageBalance")),
                _num(first.get("EstimatedBalance")),
                rx.pct_close(BALANCE_TOLERANCE_PCT),
                _money,
                False,
            ),
        ]

    for key, label, file_v, title_v, prefi_v, close, show, writable in rows:
        agreement = rx.three_way(file_v, title_v, prefi_v, close)
        if agreement is None:
            continue
        if key in by_key:
            i = by_key[key]
            findings[i] = _with_prefi(
                findings[i],
                agreement,
                show(prefi_v),
                _plain(prefi_v) if writable else None,
            )
        elif agreement.outlier == rx.PREFI:
            findings.append(
                _prefi_note(
                    key, label, show(file_v), show(title_v), show(prefi_v), agreement
                )
            )

    _prefi_ownership(user, data, prefi, findings, by_key)

    # Lender: the title and Pre-Fi both name the ORIGINATING lender, the bureau
    # the servicer. Only the two county sources disagreeing is worth a note.
    if loan is not None and first is not None:
        agreement = rx.three_way(
            rx.lender_word(getattr(fs, "lender", None)),
            rx.lender_word(loan.get("lenderName")),
            rx.lender_word(first.get("LenderName")),
            operator.eq,
        )
        if agreement and not agreement.all_agree and agreement.outlier != rx.FILE:
            findings.append(
                Finding(
                    key="prefi_lender",
                    severity=INFO,
                    label="Lender",
                    message=(
                        "The title and Pre-Fi name different lenders for the first "
                        "mortgage, so they may describe different loans. The bureau "
                        "names the servicer, which often differs; that alone is not flagged."
                    ),
                    title_display=str(loan.get("lenderName") or ""),
                    file_display=str(getattr(fs, "lender", "") or ""),
                    prefi_display=str(first.get("LenderName") or ""),
                    evidence=agreement.evidence,
                )
            )

    # Open liens, counted over paired liens so one loan is never three.
    counts = rx.lien_counts(groups)
    agreement = rx.three_way(*counts, operator.eq)
    if not agreement.all_agree:
        file_n, title_n, prefi_n = counts
        findings.append(
            Finding(
                key="prefi_open_liens",
                severity=INFO,
                label="Open liens",
                message=(
                    f"The three sources describe {len(groups)} lien(s) on this home: "
                    + "; ".join(
                        f"{i}. {group.evidence}" for i, group in enumerate(groups, 1)
                    )
                    + "."
                ),
                title_display=f"{title_n} open",
                file_display=f"{file_n} open",
                prefi_display=f"{prefi_n} open",
                evidence=agreement.evidence,
            )
        )


def _with_prefi(finding, agreement, prefi_display, prefi_plain):
    """A title-vs-file finding with Pre-Fi's value and verdict added."""
    changes = dict(prefi_display=prefi_display, evidence=agreement.evidence)
    if agreement.outlier == rx.TITLE:
        # Pre-Fi backs the file: the title's value is not suggested, and never
        # written automatically. "Use title" stays for a rep who knows better.
        changes.update(match=None, can_auto_apply=False)
    if (
        agreement.outlier == rx.FILE
        and prefi_plain
        and finding.input_name
        and finding.title_input
        and not finding.options
    ):
        changes["prefi_input"] = prefi_plain
    return replace(finding, **changes)


def _prefi_note(key, label, file_display, title_display, prefi_display, agreement):
    return Finding(
        key=PREFI_KEY_PREFIX + key,
        severity=INFO,
        label=label,
        message=(
            "Pre-Fi's figure is past tolerance from the title's and the credit "
            "file's, which agree. Nothing on the file changes."
        ),
        title_display=title_display,
        file_display=file_display,
        prefi_display=prefi_display,
        evidence=agreement.evidence,
    )


def _prefi_ownership(user, data, prefi, findings, by_key):
    """Does Pre-Fi name the client as an owner, beside the title's answer."""
    prefi_owners = str(getattr(prefi, "owner_names", "") or "").strip()
    if not prefi_owners:
        return
    owner_info = data.get("ownerInfo") or {}
    title_owners = ", ".join(
        str(owner_info.get(f) or "").strip()
        for f in ("owner1FullName", "owner2FullName")
        if str(owner_info.get(f) or "").strip()
    )
    agreement = rx.three_way(
        True,  # the file names the client by definition
        person_is_named_in(user.first_name, user.last_name, title_owners),
        person_is_named_in(user.first_name, user.last_name, _people(prefi_owners)),
        operator.eq,
    )
    if "ownership" in by_key:
        i = by_key["ownership"]
        findings[i] = replace(
            findings[i], prefi_display=prefi_owners, evidence=agreement.evidence
        )
    elif agreement.outlier == rx.PREFI:
        findings.append(
            Finding(
                key="prefi_ownership",
                severity=INFO,
                label="Ownership",
                message=(
                    "Pre-Fi's owner names don't include the client; the title does. "
                    "Nothing on the file changes."
                ),
                title_display=title_owners,
                file_display=f"{user.first_name or ''} {user.last_name or ''}".strip(),
                prefi_display=prefi_owners,
                evidence=agreement.evidence,
            )
        )


def _fill(input_name, label, title_display, title_input):
    return Finding(
        key=input_name,
        severity=INFO,
        label=label,
        message="Blank on the file. The title has a value.",
        title_display=title_display,
        file_display="blank",
        input_name=input_name,
        title_input=title_input,
    )


def _conflict(
    key,
    label,
    message,
    title_display,
    file_display,
    title_input,
    input_name=None,
    severity=WARNING,
    match=None,
    can_auto_apply=True,
):
    return Finding(
        key=key,
        severity=severity,
        label=label,
        message=message,
        title_display=title_display,
        file_display=file_display,
        input_name=input_name or key,
        title_input=title_input,
        match=match,
        can_auto_apply=can_auto_apply,
    )


# ------------------------------------------------------------- loan facts


@dataclass(frozen=True)
class LoanFacts:
    """The original loan amount and date, credit file vs title.

    Shown in Data Validation on every open, agreeing or not, so a rep never has
    to leave the panel to see which loan the file describes. When the title's
    loan is newer, the page puts amount and date on one "New loan" line.
    """

    file_amount: Optional[Decimal] = None
    file_date: Optional[datetime.date] = None
    title_amount: Optional[Decimal] = None
    title_date: Optional[datetime.date] = None
    # False when there is no title loan to compare (no record, another
    # address, no pinned first mortgage): the title column reads "—".
    title_checked: bool = False

    @property
    def is_new_loan(self):
        return _is_new_loan(self.title_date, self.file_date)

    @property
    def file_amount_display(self):
        return _money(self.file_amount)

    @property
    def file_date_display(self):
        return _us(self.file_date)

    @property
    def title_amount_display(self):
        return _money(self.title_amount) if self.title_checked else ""

    @property
    def title_date_display(self):
        return _us(self.title_date) if self.title_checked else ""

    @property
    def file_line(self):
        return _amount_and_date(self.file_amount, self.file_date)

    @property
    def title_line(self):
        return (
            _amount_and_date(self.title_amount, self.title_date)
            if self.title_checked
            else ""
        )


def loan_facts(user, financial_status, record):
    """LoanFacts for the panel, or None when there is no file to describe.

    The title side follows run_checks' rules: a record for another address, or
    one without a single pinned first mortgage, compares nothing.
    """
    if financial_status is None:
        return None
    facts = dict(
        file_amount=_num(getattr(financial_status, "original_loan_amount", None)),
        file_date=_file_date(getattr(financial_status, "original_loan_date", None)),
    )
    payload = getattr(record, "payload", None)
    same_house = record is not None and (
        _street_key(getattr(record, "address_used", ""))
        == _street_key(getattr(user, "address", ""))
    )
    loan = (
        pinned_first_mortgage(payload)
        if same_house and isinstance(payload, dict)
        else None
    )
    if loan is not None:
        facts.update(
            title_amount=_num(loan.get("amount")),
            title_date=_vendor_date(loan.get("documentDate")),
            title_checked=True,
        )
    return LoanFacts(**facts)


# ------------------------------------------------------- resolution state


# Labels for keys whose finding disappears once its title value is applied.
APPLIED_LABELS = {
    "loan_type": "Loan type",
    "va_entitlement": "Loan type",
    "new_loan": "New loan (amount and date)",
    "original_loan_amount": "Original loan amount",
    "original_loan_date": "Original loan date",
    "mortgage_term_length": "Mortgage term",
    "mortgage_current_rate": "Mortgage rate",
    "home_market_value": "Home value",
    "purchase_date": "Purchase date",
    "purchase_price": "Purchase price",
    "property_taxes": "Property taxes",
    # Not a title fact: filled from Personal Records (personal_records_age.py),
    # listed here so the panel's changes say so.
    "birth_date": "Birth date",
}

# Resolutions that wrote the title's (or another source's) value to the file.
WROTE_VALUE = (USE_TITLE, USE_PREFI, AUTO_APPLIED)


def _latest_by_key(resolutions):
    latest = {}
    for resolution in sorted(resolutions, key=lambda r: (r.resolved_at, r.id)):
        latest[resolution.check_key] = resolution
    return latest


def applied_title_values(findings: Sequence[Finding], resolutions):
    """(label, resolution) for each title value a rep applied that now agrees.

    The newest answer per key, when it wrote a value (a rep's "use the title
    value", or one applied automatically) and no finding for that key is open
    any more.
    """
    current = {finding.key for finding in findings}
    return [
        (APPLIED_LABELS.get(key, key.replace("_", " ").capitalize()), resolution)
        for key, resolution in _latest_by_key(resolutions).items()
        if resolution.action in WROTE_VALUE and key not in current
    ]


def to_auto_apply(findings: Sequence[Finding], resolutions):
    """The findings whose title value should be written without asking.

    Each must be at or past AUTO_APPLY_MATCH and carry no answer yet: a rep
    who kept the file's value for these exact figures is never overruled,
    and a value already auto-applied once is not retried on every open.
    """
    latest = _latest_by_key(resolutions)
    return [
        finding
        for finding in findings
        if finding.auto_apply
        and getattr(latest.get(finding.key), "fingerprint", None) != finding.fingerprint
    ]


def split_resolved(findings: Sequence[Finding], resolutions):
    """(open, resolved) given the client's TitleCheckResolution rows.

    A finding is resolved when the NEWEST resolution for its key carries its
    fingerprint. When the values change, the fingerprint does, and it reopens.

    An automatic write never resolves a finding by itself: if the same
    difference is back, someone set the file's value again by hand, and it
    stays open for a rep to answer (to_auto_apply won't write it twice).
    """
    latest = _latest_by_key(resolutions)

    open_, resolved = [], []
    for finding in findings:
        resolution = latest.get(finding.key)
        if (
            resolution is not None
            and resolution.fingerprint == finding.fingerprint
            and getattr(resolution, "action", None) != AUTO_APPLIED
        ):
            resolved.append((finding, resolution))
        else:
            open_.append(finding)
    return open_, resolved
