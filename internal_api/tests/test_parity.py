"""/calculated returns exactly what the client page shows.

One client file per case in data/reference_cases.json (a copy of
ALL/reference-suite/reference_cases.json, the shared money-math cases every
engine copy is checked against). Each case's inputs become a file: its loan
or balance as the mortgage, its rate, home value, FICO, state, term and
product. Then, for each file, the client page is rendered the way a rep opens
it (user_detail, as a signed-in rep) and /calculated is read with a rep
token, and every figure is compared:

- every calculatedData key, with the same value (effectiveRateWithGoodLoan
  is compared as the page's "5.62%" read as 0.0562, the documented form);
- every financialData key (financialStatusId is the row's real id here);
- the 15-year panel, field by field;
- the rate-reduction figure (rateDifference).

This checks the endpoint against the page, not the engine against the
expected values: whether the engine's figures meet each case's ``expect`` is
the engine's own reference runner's job. A case whose inputs describe no
client (years_sooner) still gets a default file, so every case is exercised.

Set PARITY_REPORT=<path> to write the per-case result as JSON.
"""

import json
import os
from pathlib import Path
from unittest.mock import patch

from django.core.cache import cache
from django.urls import reverse
from django_otp import DEVICE_ID_SESSION_KEY
from django_otp.plugins.otp_totp.models import TOTPDevice

from internal_api.calculated import _effective_rate_fraction, _fifteen_year_json
from internal_api.serializers import jsonable
from sales_app.models import FhaCalculation

from .helpers import InternalApiTestCase, make_fin, make_rep, make_user

CASES = json.loads(
    (Path(__file__).parent / "data" / "reference_cases.json").read_text()
)["cases"]

DEFAULT_LOAN = 300000
DEFAULT_RATE = 0.065


def _pmt(loan, rate, months):
    if not rate:
        return loan / months
    r = rate / 12
    return loan * r / (1 - (1 + r) ** -months)


def client_inputs(case):
    """The file a case describes. Every case gets one."""
    inp = case["in"]
    loan = next(
        (
            inp[k]
            for k in ("loan", "base_loan", "balance", "debt", "mortgage_balance")
            if inp.get(k)
        ),
        DEFAULT_LOAN,
    )
    rate = inp.get("rate", DEFAULT_RATE)
    months = inp.get("months") or inp.get("term") or 360
    if "home_value" in inp:
        home_value = inp["home_value"]
    elif inp.get("ltv"):
        home_value = round(loan / inp["ltv"])
    else:
        home_value = round(loan / 0.75)
    product = inp.get("product")
    purpose = inp.get("purpose")
    if "level" in inp:
        level = inp["level"]
    elif case["fn"] in ("fha_premiums", "fha_cash_out_cap") or product == "fha":
        level = 3
    elif purpose == "irrrl" or case["fn"] == "underwater_irrrl":
        level = 2
    else:
        level = 1  # the default program: VA cash-out
    fields = dict(
        level=level,
        home_market_value=home_value,
        purchase_price=round(loan * 0.9),
        mortgage_overall_balance=loan,
        mortgage_highest_balance=loan,
        mortgage_monthly_payment=round(
            inp.get("payment") or _pmt(loan, rate, months), 2
        ),
        mortgage_current_rate=round(rate * 100, 4),
        mortgage_term_length=months,
        new_term_with_goodloan=360,
    )
    if case["fn"] == "remaining_term":
        fields["original_loan_date"] = inp["loan_date"].replace("-", "") + "01"
    if case["fn"] == "card_interest_30_years":
        fields.update(
            mortgage_overall_balance=DEFAULT_LOAN,
            mortgage_highest_balance=DEFAULT_LOAN,
            home_market_value=400000,
            resolving_debt=inp["balance"],
            resolving_debt_monthly_payment=max(
                inp["min_payment"], inp["balance"] * inp["min_pct"]
            ),
            bankcard_trade_balance=inp["balance"],
        )
    return {
        "fico": inp["fico"] if "fico" in inp else 720,
        "state": inp.get("state") or "NC",
        "fha": level == 3,
        "fin": fields,
    }


def _diff(page, api, prefix):
    """[(key, page value, api value)] for every key that differs."""
    out = []
    for key in sorted(set(page) | set(api)):
        if key not in page or key not in api or page[key] != api[key]:
            out.append(
                (
                    f"{prefix}.{key}",
                    page.get(key, "<missing>"),
                    api.get(key, "<missing>"),
                )
            )
    return out


class CalculatedMatchesTheClientPageTests(InternalApiTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.rep = make_rep("rep.parity")
        self.headers = self.rep_headers(self.rep)
        # auth_app.signals.log_user_login writes a NOT NULL ip_address, and
        # force_login's request has none; the signal skips it under DEBUG.
        debug = patch("auth_app.signals.DEBUG", True)
        debug.start()
        self.addCleanup(debug.stop)
        self.client.force_login(self.rep)
        # The session passed OTP, as a real two-factor login leaves it: the
        # 2FA gate (ISA-02, #508) redirects a session that has not, and this
        # client sends the API calls below too.
        session = self.client.session
        session[DEVICE_ID_SESSION_KEY] = TOTPDevice.objects.get(
            user=self.rep
        ).persistent_id
        session.save()
        # Opening the page must not reach a vendor in a test either.
        for target in (
            "sales_app.views._pull_title_record",
            "sales_app.views.lookup_fha_loan_limit",
            "sales_app.views.lookup_conventional_loan_limit",
        ):
            p = patch(target, return_value=None)
            p.start()
            self.addCleanup(p.stop)

    def compare(self, user_id):
        """(api body, figures compared, mismatches, page status, api status)."""
        page = self.client.get(reverse("user_detail", args=[user_id]))
        response = self.get(f"/internal/clients/{user_id}/calculated/", self.headers)
        api = response.json()
        if page.status_code != 200:
            # The page failed for this file. The endpoint must fail too, as
            # JSON, not serve figures the page could not show.
            diffs = []
            if response.status_code != 500 or api.get("code") != "engine_error":
                diffs.append(("status", page.status_code, response.status_code))
            return api, 0, diffs, page.status_code, response.status_code
        ctx = page.context

        page_calc = jsonable(ctx["calculated_data"]["calculatedData"])
        page_calc["effectiveRateWithGoodLoan"] = _effective_rate_fraction(
            ctx["calculated_data"]["calculatedData"].get("effectiveRateWithGoodLoan")
        )
        page_fin = jsonable(ctx["calculated_data"]["financialData"])
        page_fin["financialStatusId"] = ctx["financial_status"].financial_status_id

        diffs = (
            _diff(page_calc, api["calculatedData"], "calculatedData")
            + _diff(page_fin, api["financialData"], "financialData")
            + _diff(
                {"fifteenYear": _fifteen_year_json(ctx["fifteen_year"])},
                {"fifteenYear": api["fifteenYear"]},
                "panel",
            )
            + _diff(
                {"rateDifference": jsonable(ctx["rate_difference"])},
                {"rateDifference": api["rateDifference"]},
                "page",
            )
        )
        return api, len(page_calc) + len(page_fin) + 2, diffs, 200, response.status_code

    def test_every_reference_case(self):
        report = []
        for index, case in enumerate(CASES):
            inputs = client_inputs(case)
            user = make_user(
                f"Ref{index}", "Case", fico=inputs["fico"], state=inputs["state"]
            )
            make_fin(user, **inputs["fin"])
            if inputs["fha"]:
                FhaCalculation.objects.create(user_id=user.user_id)
            api, compared, diffs, page_status, api_status = self.compare(user.user_id)
            calc = api.get("calculatedData") or {}
            report.append(
                {
                    "case": index,
                    "fn": case["fn"],
                    "in": case["in"],
                    "pageStatus": page_status,
                    "apiStatus": api_status,
                    "figuresCompared": compared,
                    "mismatches": [list(map(str, d)) for d in diffs],
                    "newLoanAmountGoodLoan": calc.get("newLoanAmountGoodLoan"),
                    "newRateGoodLoan": calc.get("newRateGoodLoan"),
                    "newPaymentGoodLoanNoEscrow": calc.get(
                        "newPaymentGoodLoanNoEscrow"
                    ),
                    "estimatedAPR": calc.get("estimatedAPR"),
                    "quoteAvailable": calc.get("quoteAvailable"),
                }
            )
        path = os.environ.get("PARITY_REPORT")
        if path:
            Path(path).write_text(json.dumps(report, indent=1, default=str))
        failing = [r for r in report if r["mismatches"]]
        self.assertEqual(len(report), len(CASES))
        self.assertEqual(failing, [], json.dumps(failing, indent=1, default=str)[:4000])
