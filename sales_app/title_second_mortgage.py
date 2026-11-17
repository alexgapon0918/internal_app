"""A second mortgage the title records and the credit file doesn't carry.

A closed-end second (a home-equity loan, a piggyback) often reports to the
bureau as an ordinary installment loan, so the file models it as consumer
debt at consumer rates and shows no second mortgage at all. When the title
records one, the file is rebuilt on that loan:

* The modeled debt is replaced by AND UP TO the second mortgage's balance:
  that much comes back out of a home-equity balance the engine DERIVED from
  the bureau totals (it is likely this very lien), then installment (where a
  closed-end lien reports), then revolving above the card balance. Never more
  than the balance, and never below zero.
* The second mortgage itself is priced from the deed: the recorded amount,
  rate and term give its payment and what is still owed today.

Everything downstream (total debt, the payoff, the new loan, the savings)
then reads the rebuilt figures (services.UserFinancialStatus).

Pure: nothing here touches the database. The gates that do (a soft pull on
file, the switch) live in services.title_second_mortgage_replacing_debt.
"""

import datetime
from dataclasses import dataclass
from typing import Optional

from sales_app.completeness.deed import _is_credit_line, _mortgage_entries

# The deed leaves the rate null about half the time (completeness/deed.py).
# A second lien is priced as home equity: services.DEFAULT_HELOC_RATE.
DEFAULT_SECOND_MORTGAGE_RATE = 9.0  # annual %
# The engine's default term (services.DEFAULT_LOAN_TERM) when the deed gives
# neither a term nor a maturity date.
DEFAULT_SECOND_MORTGAGE_TERM = 360  # months
# Rates outside this are typos on the deed, not loans.
RATE_BOUNDS = (0.5, 25.0)
# loanTypeCode of a closed-end second: stand-alone second, down-payment second.
SECOND_LIEN_CODES = {"SAS", "SDP"}
# Open-end mortgages (how credit unions record a HELOC) go with the credit lines.
LINE_CODES = {"W"}


@dataclass(frozen=True)
class TitleSecondMortgage:
    """The second mortgage(s) on the title, priced as of `as_of`."""

    amount: float  # recorded at origination
    balance: float  # estimated still owed
    payment: float  # monthly principal and interest
    rate: float  # annual %
    rate_from_title: bool
    term_months: int
    remaining_months: int
    signed: Optional[datetime.date]
    lender: str
    count: int = 1


@dataclass(frozen=True)
class DebtReplacement:
    """How much modeled debt the second mortgage replaces, and from where."""

    from_heloc: float = 0.0
    from_heloc_payment: float = 0.0
    from_installment: float = 0.0
    from_installment_payment: float = 0.0
    from_revolving: float = 0.0
    from_revolving_payment: float = 0.0

    @property
    def balance(self):
        return self.from_heloc + self.from_installment + self.from_revolving

    @property
    def payment(self):
        return (
            self.from_heloc_payment
            + self.from_installment_payment
            + self.from_revolving_payment
        )


def _positive(value):
    try:
        number = float(str(value).replace(",", "").replace("$", "").strip())
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _date(value):
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _months_between(start, end):
    return (end.year - start.year) * 12 + (end.month - start.month)


def amortized_payment(principal, rate_pct, months):
    """Monthly principal and interest on a fully amortizing loan."""
    if principal <= 0 or months <= 0:
        return 0.0
    r = rate_pct / 100 / 12
    if r <= 0:
        return principal / months
    return principal * r / (1 - (1 + r) ** -months)


def balance_after(principal, rate_pct, months, paid):
    """What is still owed after `paid` scheduled payments."""
    if paid <= 0:
        return principal
    if paid >= months:
        return 0.0
    r = rate_pct / 100 / 12
    if r <= 0:
        return principal * (1 - paid / months)
    growth = (1 + r) ** paid
    return (
        principal * growth
        - amortized_payment(principal, rate_pct, months) * (growth - 1) / r
    )


def price_entry(entry, as_of):
    """One deed mortgage entry priced as of `as_of`, or None.

    None for an entry without an amount, or one whose term has run out.
    """
    amount = _positive(entry.get("amount"))
    if amount is None:
        return None

    rate = _positive(entry.get("interestRate"))
    rate_from_title = rate is not None and RATE_BOUNDS[0] <= rate <= RATE_BOUNDS[1]
    if not rate_from_title:
        rate = DEFAULT_SECOND_MORTGAGE_RATE

    signed = _date(entry.get("documentDate")) or _date(entry.get("recordingDate"))
    term = _positive(entry.get("term"))
    term = int(term) if term else None
    if term is None and signed:
        maturity = _date(entry.get("maturityDate"))
        if maturity and maturity > signed:
            term = _months_between(signed, maturity)
    term = term or DEFAULT_SECOND_MORTGAGE_TERM

    # A loan without a date is priced as new: its full amount is owed.
    paid = max(_months_between(signed, as_of), 0) if signed else 0
    if paid >= term:
        return None
    # To the cent, so the debt it replaces and the lien it adds match exactly.
    return TitleSecondMortgage(
        amount=amount,
        balance=round(balance_after(amount, rate, term, paid), 2),
        payment=round(amortized_payment(amount, rate, term), 2),
        rate=rate,
        rate_from_title=rate_from_title,
        term_months=term,
        remaining_months=term - paid,
        signed=signed,
        lender=str(entry.get("lenderName") or "").strip(),
    )


def _code(entry):
    return str(entry.get("loanTypeCode") or "").strip().upper()


def _signed(entry):
    return _date(entry.get("documentDate")) or _date(entry.get("recordingDate"))


def second_mortgage_entries(payload, file_date=None):
    """The title's closed-end second liens, by loan type.

    Title first (2026-10-26): never by the vendor's position, which files a
    credit line "First" and a VA refinance "Second" on the same deed.

    * A stand-alone or down-payment second (SECOND_LIEN_CODES) always is one.
    * A first-type loan (VA, COV, FHA, U...) is one only when it is recorded
      on or after a LARGER first-type loan, behind it: a partial claim, a
      home-equity loan. A later, larger one is a refinance, not a second.

    Credit lines are left to the HELOC split. With `file_date`, the credit
    file's date, a lien recorded after it is left out: the file cannot hold it.
    """
    file_date = _date(file_date)
    entries = [
        e
        for e in _mortgage_entries(payload)
        if not _is_credit_line(e)
        and _code(e) not in LINE_CODES
        and not (file_date and _signed(e) and _signed(e) > file_date)
    ]
    firsts = [e for e in entries if _code(e) not in SECOND_LIEN_CODES]

    def behind_a_larger_first(entry):
        signed, amount = _signed(entry), _positive(entry.get("amount")) or 0
        return signed is not None and any(
            _signed(f) is not None
            and _signed(f) <= signed
            and (_positive(f.get("amount")) or 0) > amount
            for f in firsts
        )

    return [
        e for e in entries if _code(e) in SECOND_LIEN_CODES or behind_a_larger_first(e)
    ]


# Loan types that are always a junior lien, whatever position the vendor gives:
# credit lines (LOC), open-end mortgages (W, how credit unions record a HELOC),
# stand-alone and down-payment seconds.
JUNIOR_LIEN_CODES = {"LOC", "W", "SAS", "SDP"}


def title_junior_line(payload, as_of=None):
    """What the title's open second liens were recorded for, or None without one.

    currentMortgages are the open liens. A lien counts by its loan type
    (JUNIOR_LIEN_CODES, or a credit line), never by the vendor's position: it
    lists a credit line "First" and a VA refinance "Second" on the same deed
    (soft-pull backtest pids 395, 420, 446, 462). And only when it was signed
    on or before `as_of`, the credit file's date: a lien recorded later cannot
    be in that file. Several are summed: they all sit behind the first.
    """
    as_of = _date(as_of)  # a date, or the DateField's text in an unsaved row
    total = 0.0
    for entry in _mortgage_entries(payload):
        code = str(entry.get("loanTypeCode") or "").strip().upper()
        if code not in JUNIOR_LIEN_CODES and not _is_credit_line(entry):
            continue
        signed = _date(entry.get("documentDate")) or _date(entry.get("recordingDate"))
        if as_of and signed and signed > as_of:
            continue
        total += _positive(entry.get("amount")) or 0.0
    return total or None


def in_mortgage_total(second_balance, mortgage_overall, mortgage_highest):
    """Whether the bureau's mortgage total already holds the second.

    The total (SUM) less the largest mortgage (MAX) is the other mortgage
    trades; half the second's balance or more there is this lien, filed as a
    mortgage. Adding it again would count it twice.
    """
    highest = float(mortgage_highest or 0)
    gap = float(mortgage_overall or 0) - highest
    return highest > 0 and gap > 0 and gap >= 0.5 * float(second_balance or 0)


def title_second_mortgage(payload, as_of=None, file_date=None):
    """The title's second mortgage(s) priced as one, or None.

    `file_date` is the credit file's date (second_mortgage_entries).

    Several are summed: their balances and payments add, the rate is the
    balance-weighted one, and the longest remaining term is kept.
    """
    as_of = as_of or datetime.date.today()
    priced = [
        p
        for p in (
            price_entry(e, as_of) for e in second_mortgage_entries(payload, file_date)
        )
        if p
    ]
    if not priced:
        return None
    if len(priced) == 1:
        return priced[0]
    balance = sum(p.balance for p in priced)
    return TitleSecondMortgage(
        amount=sum(p.amount for p in priced),
        balance=balance,
        payment=sum(p.payment for p in priced),
        rate=(
            sum(p.rate * p.balance for p in priced) / balance
            if balance
            else priced[0].rate
        ),
        rate_from_title=all(p.rate_from_title for p in priced),
        term_months=max(p.term_months for p in priced),
        remaining_months=max(p.remaining_months for p in priced),
        signed=max((p.signed for p in priced if p.signed), default=None),
        lender="; ".join(p.lender for p in priced if p.lender),
        count=len(priced),
    )


def replace_modeled_debt(
    second_balance,
    second_payment,
    installment,
    installment_payment,
    revolving,
    revolving_payment,
    bankcard=None,
    derived_heloc=None,
    derived_heloc_payment=None,
):
    """Take the second mortgage back out of the modeled debt, up to its balance.

    First a home-equity balance the engine derived rather than measured
    (`derived_heloc`): the bureau's equity figure for a closed-end second is
    this lien, and keeping both would count it twice. Then installment: a
    closed-end lien reports there. Then revolving, but only above the card
    balance, and only when the card balance is known -- without it there is
    no telling a second mortgage from card debt.

    Each bucket gives up the second mortgage's payment in proportion to the
    balance it gives up, capped at the payment the bucket carries.
    """
    second_balance = max(float(second_balance or 0), 0.0)
    second_payment = max(float(second_payment or 0), 0.0)
    if second_balance <= 0:
        return DebtReplacement()

    def share(taken, bucket_payment):
        return min(
            max(float(bucket_payment or 0), 0.0),
            second_payment * taken / second_balance,
        )

    from_heloc = min(max(float(derived_heloc or 0), 0.0), second_balance)
    left = second_balance - from_heloc

    from_installment = min(max(float(installment or 0), 0.0), left)
    left -= from_installment

    from_revolving = 0.0
    if left > 0 and float(bankcard or 0) > 0:
        room = max(float(revolving or 0) - float(bankcard), 0.0)
        from_revolving = min(room, left)

    return DebtReplacement(
        from_heloc=from_heloc,
        from_heloc_payment=share(from_heloc, derived_heloc_payment),
        from_installment=from_installment,
        from_installment_payment=share(from_installment, installment_payment),
        from_revolving=from_revolving,
        from_revolving_payment=share(from_revolving, revolving_payment),
    )
