"""POST /internal/pricing/rate/ -- the V3 pricing ticket's acceptance criteria."""

from decimal import Decimal

from sales_app.loan_limits import conforming_loan_limit
from sales_app.models import BaseRate, ClientBaseRateOverride, FhaCalculation
from sales_app.services import calculate_new_rate

from .helpers import InternalApiTestCase, make_fin, make_user

BASE = 0.0675
FHA_BASE = 0.0625


class PricingTests(InternalApiTestCase):
    def setUp(self):
        super().setUp()
        self.headers = self.service_headers()
        BaseRate.objects.update_or_create(
            client_type="cashout", defaults={"base_rate": Decimal("0.06750")}
        )
        BaseRate.objects.update_or_create(
            client_type="fha", defaults={"base_rate": Decimal("0.06250")}
        )
        BaseRate.objects.update_or_create(
            client_type="heloc", defaults={"base_rate": Decimal("0.12000")}
        )
        self.user = make_user("Hal", "Ruiz", state="NC")
        self.fin = make_fin(self.user, level=1)

    def price(self, user=None, **body):
        payload = {
            "portalUserId": (user or self.user).user_id,
            "loanAmount": 300000,
            "ltv": 0.8,
            "fico": 720,
        }
        payload.update(body)
        return self.send("post", "/internal/pricing/rate/", payload, self.headers)

    def test_each_llpa_band_matches_calculate_new_rate(self):
        limit = conforming_loan_limit(state="NC")
        cases = [
            dict(ltv=0.90),
            dict(ltv=0.9001),
            dict(loanAmount=limit),
            dict(loanAmount=limit + 1),
            dict(fico=599),
            dict(fico=600),
            dict(fico=639),
            dict(fico=640),
            dict(fico=659),
            dict(fico=660),
            dict(fico=None),
        ]
        for case in cases:
            body = {"loanAmount": 300000, "ltv": 0.8, "fico": 720, **case}
            response = self.price(**case)
            self.assertEqual(response.status_code, 200, case)
            got = response.json()
            # Level 1 is VA paper: the engine adds the average VA rate-sheet LLPA.
            want = calculate_new_rate(
                ltv=body["ltv"],
                loan_amount=body["loanAmount"],
                fico_score=body["fico"] or 0,
                today_base_rate=BASE,
                state="NC",
                family="va",
            )
            self.assertAlmostEqual(got["rate"], want, places=10, msg=case)
            self.assertAlmostEqual(
                got["baseRate"] + sum(a["rate"] for a in got["adjustments"]),
                got["rate"],
                places=10,
            )
            self.assertEqual(got["baseRateSource"], "product")
            self.assertEqual(got["product"], "cashout")
            self.assertIsNone(got["discountPoints"])
        null_fico = self.price(fico=None).json()
        self.assertFalse(null_fico["ficoKnown"])
        # An unknown score is priced at the engine's stand-in (ASSUMED_FICO).
        self.assertEqual(null_fico["rate"], self.price(fico=620).json()["rate"])

    def test_a_product_without_rate_sheets_quotes_the_base_rate(self):
        conventional = make_user("Lu", "Park", state="NC")
        make_fin(conventional, level=6)
        BaseRate.objects.update_or_create(
            client_type="conventional", defaults={"base_rate": Decimal("0.08250")}
        )
        got = self.price(user=conventional, ltv=0.95, fico=590).json()
        self.assertEqual((got["rate"], got["adjustments"]), (0.0825, []))

    def test_base_rate_sources(self):
        ClientBaseRateOverride.objects.create(
            user_id=self.user.user_id, base_rate=Decimal("0.05500"), set_by="rep"
        )
        got = self.price().json()
        self.assertEqual((got["baseRate"], got["baseRateSource"]), (0.055, "client"))

        fha_user = make_user("Ida", "Moss")
        make_fin(fha_user, level=1)
        FhaCalculation.objects.create(user_id=fha_user.user_id)
        got = self.price(user=fha_user).json()
        self.assertEqual((got["baseRate"], got["baseRateSource"]), (FHA_BASE, "fha"))

        BaseRate.objects.filter(client_type="cashout").delete()
        missing = make_user("Jo", "Kim")
        make_fin(missing, level=1)
        got = self.price(user=missing).json()
        self.assertIsNone(got["rate"])
        self.assertIsNone(got["baseRateSource"])
        self.assertEqual(
            got["unavailableReason"], "No base rate for product VA Cash-Out"
        )

    def test_a_quoted_rate_is_reported_and_does_not_change_rate(self):
        before = self.price().json()["rate"]
        self.fin.quoted_rate = Decimal("7.3750")
        self.fin.save(update_fields=["quoted_rate"])
        got = self.price().json()
        self.assertEqual(got["rate"], before)
        self.assertAlmostEqual(got["quotedRate"], 0.07375)

    def test_a_second_lien_prices_flat_at_its_base_rate(self):
        heloc = make_user("Kai", "Ono")
        make_fin(heloc, level=4)
        got = self.price(user=heloc, ltv=0.95, fico=590).json()
        self.assertEqual((got["rate"], got["adjustments"]), (0.12, []))

    def test_bad_input(self):
        self.assertEqual(self.price(loanAmount="lots").status_code, 400)
        self.assertEqual(self.price(ltv=None).status_code, 400)
        self.assertEqual(
            self.send(
                "post",
                "/internal/pricing/rate/",
                {"loanAmount": 1, "ltv": 0.5},
                self.headers,
            ).status_code,
            400,
        )
        response = self.send(
            "post",
            "/internal/pricing/rate/",
            {"portalUserId": 999999, "loanAmount": 1, "ltv": 0.5},
            self.headers,
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"error": "No such client"})
