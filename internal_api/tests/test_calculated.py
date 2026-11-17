"""GET /internal/clients/<id>/calculated/ beyond the page parity in test_parity."""

from unittest.mock import patch

from sales_app.models import Household, HouseholdMember
from sales_app.views import _household_benefits_for

from internal_api.serializers import jsonable

from .helpers import InternalApiTestCase, make_fin, make_user


class CalculatedTests(InternalApiTestCase):
    def setUp(self):
        super().setUp()
        self.headers = self.service_headers()
        self.user = make_user("Eve", "Park", fico=700)
        self.fin = make_fin(self.user, level=1, new_term_with_goodloan=360)

    def calculated(self, user_id):
        return self.get(f"/internal/clients/{user_id}/calculated/", self.headers)

    def test_a_client_on_their_own(self):
        response = self.calculated(self.user.user_id)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["available"])
        self.assertEqual(body["scope"], "client")
        self.assertIsNone(body["household"])
        self.assertIsNone(body["ownFile"])
        self.assertEqual(body["financialStatusId"], self.fin.financial_status_id)
        self.assertEqual(
            body["financialData"]["financialStatusId"], self.fin.financial_status_id
        )
        self.assertEqual(body["userData"]["userId"], self.user.user_id)
        self.assertEqual(body["level"], 1)
        rate = body["calculatedData"]["effectiveRateWithGoodLoan"]
        self.assertTrue(rate is None or isinstance(rate, float))
        self.assertIn("available", body["fifteenYear"])

    def test_no_title_pull_and_no_vendor_call(self):
        with patch(
            "sales_app.views._pull_title_record",
            side_effect=AssertionError("title pull"),
        ), patch(
            "requests.sessions.Session.request", side_effect=AssertionError("network")
        ):
            response = self.calculated(self.user.user_id)
        self.assertEqual(response.status_code, 200)

    def test_no_financial_record_is_unavailable(self):
        bare = make_user("Fay", "Lu")
        body = self.calculated(bare.user_id).json()
        self.assertEqual(body["available"], False)
        self.assertIn("reason", body)

    def test_unknown_client_is_404(self):
        self.assertEqual(self.calculated(999999).status_code, 404)

    def test_an_engine_failure_is_json(self):
        with patch("internal_api.views.calculated_for", side_effect=ValueError("boom")):
            response = self.calculated(self.user.user_id)
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json()["code"], "engine_error")

    def test_a_linked_client_gets_the_households_figures(self):
        spouse = make_user("Gus", "Park", fico=690)
        make_fin(
            spouse, level=1, mortgage_overall_balance=0, mortgage_monthly_payment=0
        )
        household = Household.objects.create()
        for user, role in ((self.user, "primary"), (spouse, "spouse")):
            HouseholdMember.objects.create(
                household=household,
                user_id=user.user_id,
                role=role,
                link_source="manual",
            )

        body = self.calculated(spouse.user_id).json()
        self.assertEqual(body["scope"], "household")
        self.assertEqual(body["household"]["householdId"], household.id)
        self.assertEqual(
            body["household"]["memberUserIds"],
            sorted([self.user.user_id, spouse.user_id]),
        )
        # Priced on the file with the larger mortgage, as the Household page is.
        self.assertEqual(body["household"]["anchorUserId"], self.user.user_id)
        self.assertEqual(body["financialStatusId"], self.fin.financial_status_id)
        # The person asked about, even though the figures are the household's.
        self.assertEqual(body["userData"]["userId"], spouse.user_id)

        household_page = _household_benefits_for(household)["calculated_data"][
            "calculatedData"
        ]
        expected = jsonable(household_page)
        for key in (
            "newLoanAmountGoodLoan",
            "newRateGoodLoan",
            "paymentReduction",
            "totalMonthlySavingsWithTaxes",
            "totalAvailableCashOut",
        ):
            self.assertEqual(body["calculatedData"][key], expected[key], key)

        own = body["ownFile"]
        self.assertEqual(own["level"], 1)
        self.assertNotEqual(own["financialStatusId"], self.fin.financial_status_id)
