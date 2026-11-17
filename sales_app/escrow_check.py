"""Does the mortgage payment hold what a government loan escrows?

VA and FHA loans are escrowed almost without exception: the reported payment is
P&I + property tax + homeowners insurance (+ MIP on FHA). Rebuilding that from
validated parts and comparing it with the payment finds files where something
is off:

    room = payment - P&I(original amount, rate, term) - tax / 12 - MIP

`room` is what the payment leaves for insurance. A believable premium (the
modeled one, insurance_model) means the file is consistent. Anything else is
an anomaly, and the explanations are tested in order, each against the
numbers:

1. Property-tax exempt homestead. A veteran rated 100% permanent and total (or
   a surviving spouse) pays no property tax on the homestead in Florida
   (F.S. 196.081) and Texas (Tax Code 11.131). The escrow then holds P&I +
   insurance + non-ad valorem assessments, so room is figured without the tax.
2. Recast or newer loan. The P&I is smaller than the recorded loan's: the
   payment fits a smaller loan at the same rate (a recast, a modification, or
   a refinance the title doesn't show yet).
3. Insurance paid outside escrow. The payment is about P&I + tax alone. Rare on
   government loans; listed last for that reason.
4. More than PITI. The payment holds more than P&I, tax and a believable
   premium: a flood policy, an escrow shortage, or a higher rate.

The rate is the 2.25% VA IRRRL anchor for a VA refinance of 2020-21 (see
scripts/rate_isolation) and the file's rate otherwise. A rep's recorded answer
(property_tax_exempt, insurance_escrowed on the file) is applied before
testing, so a confirmed exemption stops the warning.

Pure: no database. title_check.py builds the inputs from the file and title.
"""

from dataclasses import dataclass, field
from datetime import date
from typing import List, Optional

from sales_app.insurance_model import modeled_insurance

# State -> the statute that exempts a 100% P&T disabled veteran's homestead.
TAX_EXEMPT_DISABLED_VETERAN = {
    "FL": "F.S. 196.081 (100% permanent and total, service-connected; surviving spouse)",
    "TX": "Tax Code 11.131 (100% disabled or individually unemployable; surviving spouse)",
}
VA_IRRRL_ANCHOR = (date(2020, 1, 1), date(2021, 12, 31), 2.25)

# A premium the room must reach to be "believable", and the most it may run
# over the modeled premium (assessments, a 2-month cushion, a shortage).
MIN_PREMIUM_SHARE = 0.40
MIN_PREMIUM_FLOOR = 600.0
MAX_OVER_MODEL = 2.5
ASSESSMENT_ALLOWANCE = 1500.0
# "About P&I + tax alone": the room left when insurance isn't escrowed.
NOT_ESCROWED_BAND = (-75.0, 150.0)


def pmt(principal, annual_pct, months):
    r = annual_pct / 1200.0
    if r <= 0:
        return principal / months
    return principal * r / (1 - (1 + r) ** -months)


def fha_annual_mip_pct(endorsed: date) -> float:
    """HUD annual MIP, 30-year, LTV over 95% (ML 2023-05, 2015-01, 2013-04, 2012-04)."""
    for start, pct in ((date(2023, 3, 20), 0.55), (date(2015, 1, 26), 0.85),
                       (date(2013, 6, 3), 1.35), (date(2012, 6, 11), 1.25)):
        if endorsed >= start:
            return pct
    return 1.15


@dataclass
class Explanation:
    key: str          # tax_exempt | recast | not_escrowed | more_than_piti
    label: str
    detail: str


@dataclass
class EscrowCheck:
    consistent: bool
    payment: float
    rate: float
    rate_basis: str
    principal_interest: float
    tax_monthly: float
    mip_monthly: float
    insurance_modeled: Optional[float]
    room_monthly: float                 # left for insurance, tax included
    room_monthly_no_tax: float
    explanations: List[Explanation] = field(default_factory=list)


def _money(x):
    return f"${x:,.0f}" if abs(x) >= 10 else f"${x:,.2f}"


def check_escrow(*, loan_type, state, payment, amount, term, rate, origination,
                 purchase_date, tax_annual, home_value, improvement_value=None,
                 current_balance=None, tax_exempt_confirmed=None,
                 insurance_escrowed_confirmed=None) -> Optional[EscrowCheck]:
    """The escrow test for a government loan, or None when it can't be run."""
    loan_type = (loan_type or "").upper()
    if loan_type not in ("VA", "FHA"):
        return None
    if not payment or not amount or amount < 20000 or not term:
        return None
    # Without a tax bill the escrow can't be split into tax and insurance.
    if not tax_annual and tax_exempt_confirmed != "yes":
        return None
    rate_basis = "the file's rate"
    lo, hi, anchor = VA_IRRRL_ANCHOR
    if (loan_type == "VA" and origination and lo <= origination <= hi and purchase_date
            and (origination - purchase_date).days > 60):
        rate, rate_basis = anchor, "the VA IRRRL anchor for a 2020-21 VA refinance"
    if not rate or rate < 1:
        return None
    pi = pmt(float(amount), float(rate), int(term))
    tax_m = float(tax_annual or 0) / 12
    if tax_exempt_confirmed == "yes":
        tax_m = 0.0
    mip_m = 0.0
    if loan_type == "FHA" and origination:
        mip_m = fha_annual_mip_pct(origination) / 100 * float(current_balance or amount) / 12
    model = modeled_insurance(state, home_value, improvement_value)
    ins = model.annual if model else None
    room = float(payment) - pi - tax_m - mip_m
    room_no_tax = float(payment) - pi - mip_m
    low = max(MIN_PREMIUM_FLOOR, MIN_PREMIUM_SHARE * ins) if ins else MIN_PREMIUM_FLOOR
    high = (MAX_OVER_MODEL * ins + ASSESSMENT_ALLOWANCE) if ins else 12000.0
    check = EscrowCheck(
        consistent=True, payment=float(payment), rate=float(rate), rate_basis=rate_basis,
        principal_interest=pi, tax_monthly=tax_m, mip_monthly=mip_m, insurance_modeled=ins,
        room_monthly=room, room_monthly_no_tax=room_no_tax,
    )
    if insurance_escrowed_confirmed == "no" or low <= room * 12 <= high:
        return check

    check.consistent = False
    st = (state or "").upper()[:2]
    if (loan_type == "VA" and tax_m > 0 and st in TAX_EXEMPT_DISABLED_VETERAN
            and low <= room_no_tax * 12 <= high):
        check.explanations.append(Explanation(
            "tax_exempt", "Property-tax exempt (100% P&T veteran)",
            f"Without the {_money(tax_m * 12)} tax the payment leaves {_money(room_no_tax * 12)} a year for "
            f"insurance and assessments{f', against a modeled {_money(ins)} premium' if ins else ''}. "
            f"{st} exempts a 100% P&T disabled veteran's homestead: {TAX_EXEMPT_DISABLED_VETERAN[st]}.",
        ))
    if ins:
        fit_pi = float(payment) - tax_m - mip_m - ins / 12
        fit_amount = fit_pi / pmt(1.0, float(rate), int(term)) if fit_pi > 0 else 0
        # A recast re-amortizes what's owed, so the loan it implies can't be
        # smaller than the balance still owed today.
        floor = max(0.5 * float(amount), 0.98 * float(current_balance or 0))
        if floor <= fit_amount <= 0.97 * float(amount):
            check.explanations.append(Explanation(
                "recast", "Recast or newer loan",
                f"With the modeled premium, the payment fits a {_money(fit_amount)} loan at {rate:.3f}%, "
                f"not the {_money(float(amount))} on record: a recast, a modification, or a refinance "
                "the title doesn't show yet.",
            ))
    if NOT_ESCROWED_BAND[0] <= room <= NOT_ESCROWED_BAND[1]:
        check.explanations.append(Explanation(
            "not_escrowed", "Insurance paid outside escrow",
            f"The payment is about P&I and tax alone ({_money(room)} a month left). Rare on a "
            f"{loan_type} loan.",
        ))
    if room * 12 > high:
        check.explanations.append(Explanation(
            "more_than_piti", "Payment holds more than PITI",
            f"After P&I and tax the payment leaves {_money(room * 12)} a year, well over a believable "
            "premium: a flood policy, an escrow shortage, or a higher rate than the file's.",
        ))
    return check
