"""Sanity gate for (balance, payment) pairs on their way into financial_status.

EXSTNGIMPL-325 A11. Soft-pull totals are sums of vendor-reported rows, and the
vendor sometimes reports a monthly payment that its own balance cannot support:
at the time of writing, 552 live rows carry a revolving payment larger than the
revolving balance and 643 carry a payment against a zero balance. Those figures
flow into DTI and onto client-facing PDFs, where a payment against no balance
reads as a real obligation and a payment larger than the balance reads as a
client who is worse off than they are.

This module decides only what to store for one pair. It does not touch
needs_review / review_reasons: ``review_queue_view`` records that those flags
belong to the calculations pipeline and that nothing in this app writes them.
"""

PHANTOM_PAYMENT = "phantom_payment"
PAYMENT_EXCEEDS_BALANCE = "payment_exceeds_balance"


def gate_payment_against_balance(balance, payment):
    """Return ``(payment_to_store, reason)`` for one balance/payment pair.

    ``reason`` is None when the pair is possible and the payment is unchanged.

    Two shapes are reported; only one of them is changed.

    * **phantom** -- a payment against a balance of zero. Stored as 0, because
      the balance is the reliable half of the pair: no balance means no
      obligation, so the payment is the part that is wrong. A real 0 survives
      a round trip through FinancialStatus, which matters -- see below.

    * **payment above balance** -- reported, NOT changed. The first version of
      this gate stored None here, meaning "unknown", and that was wrong in a
      way a single save could not show. ``_preserve_absent`` in
      update_financial_status_from_soft_pull reads stored values back through
      ``_num()``, which turns NULL into 0, and monthly_payment is rebuilt from
      scratch on every save. So on the NEXT save that did not touch revolving,
      the None became a confident 0 AND its contribution dropped out of
      monthly_payment: client 179860's $5,618 payment vanished entirely,
      understating their obligations. That is the direction of error this gate
      exists to prevent, so it was doing the opposite of its purpose two saves
      in.

      Nothing storable fixes it. None cannot survive the round trip, clamping
      to the balance invents a figure that reads as measured, and the real
      payment is not something we know. The reported figure is the only
      measurement there is, so it stays, it stays inside monthly_payment where
      it keeps the total conservative, and the caller logs it. Deciding which
      half of the pair is wrong needs a human and a review queue -- and
      ``review_queue_view`` records that those flags belong to the calculations
      pipeline, not to this app.

    A None payment is left alone -- already unknown -- and a None balance means
    the balance itself was never measured, which is not this gate's business.
    """
    if payment is None or balance is None:
        return payment, None
    if balance <= 0:
        return (0, PHANTOM_PAYMENT) if payment > 0 else (payment, None)
    if payment > balance:
        return payment, PAYMENT_EXCEEDS_BALANCE
    return payment, None


# The (balance, payments) pairs of a calculation's financial_data that the gate
# covers: each payment is reported against the balance beside it. Mortgage,
# second mortgage and student loan are left out on purpose -- a zero balance
# there usually means "not loaded", not "paid off", so a payment against it is
# not evidence of a phantom.
FINANCIAL_DATA_PAIRS = (
    ("revolvingDebt", ("revolvingDebtMonthlyPayment",)),
    ("installmentDebt", (
        "installmentTotalMonthlyPayment",
        "installmentEstimatedMonthlyPayment",
    )),
    ("autoLoanTotalBalance", ("autoLoanMaxPayment", "autoLoanMaxPayment2")),
)


def _as_number(value):
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _payments_in_monthly(fd):
    """What monthly_payment holds for the gated pairs, the way
    _derive_heloc_payment_residual reads it: the installment estimate only
    stands in when there is no reported installment payment."""
    def num(key):
        return _as_number(fd.get(key)) or 0.0

    installment = num("installmentTotalMonthlyPayment")
    if installment <= 0:
        installment = num("installmentEstimatedMonthlyPayment")
    return (
        num("revolvingDebtMonthlyPayment")
        + installment
        + num("autoLoanMaxPayment")
        + num("autoLoanMaxPayment2")
    )


def gate_financial_data_payments(fd):
    """Run gate_payment_against_balance over every pair in ``fd``, in place.

    The soft-pull save gates what it writes, but bureau-loaded rows and Edit
    Profile saves never pass through it, so the calculation gates again on the
    way in. That makes the guard apply to every file however it was loaded.

    Dormant on a possible pair: nothing is touched and nothing is returned.
    A phantom payment is zeroed and monthlyPayment drops by what it carried, as
    the soft-pull save does, so the HELOC residual (monthlyPayment less the
    known payments) does not pick the phantom up as a HELOC payment. A payment
    above its balance is reported and left alone, for the reason
    gate_payment_against_balance gives.

    Returns {payment_key: reason} for every pair the gate flagged.
    """
    reasons = {}
    before = _payments_in_monthly(fd)
    for balance_key, payment_keys in FINANCIAL_DATA_PAIRS:
        balance = _as_number(fd.get(balance_key))
        for payment_key in payment_keys:
            payment = _as_number(fd.get(payment_key))
            gated, reason = gate_payment_against_balance(balance, payment)
            if reason is None:
                continue
            reasons[payment_key] = reason
            if reason == PHANTOM_PAYMENT:
                fd[payment_key] = gated
    dropped = before - _payments_in_monthly(fd)
    monthly = _as_number(fd.get("monthlyPayment"))
    if dropped > 0 and monthly is not None:
        fd["monthlyPayment"] = max(monthly - dropped, 0.0)
    return reasons
