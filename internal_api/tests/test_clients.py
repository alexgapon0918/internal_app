"""GET/PATCH /internal/clients/ -- the V3 ticket's acceptance criteria."""

from django.core.cache import cache

from sales_app.models import (
    ClientFieldEdit,
    FinancialStatus,
    Household,
    HouseholdMember,
    Users,
)
from sales_app.services import MANUAL_SOURCE

from .helpers import InternalApiTestCase, make_fin, make_rep, make_user


class ClientReadTests(InternalApiTestCase):
    def setUp(self):
        super().setUp()
        self.headers = self.service_headers()
        self.client_a = make_user("Ana", "Reed", fico=702, birth_date="196804")
        self.old = make_fin(
            self.client_a, created_at="2026-01-02", home_market_value=380000
        )
        self.new = make_fin(
            self.client_a,
            created_at="2026-09-24",
            home_market_value=410000,
            purchase_date="15/06/2015",
            lender="ROCKET MORTGAGE",
        )
        self.client_b = make_user("Ben", "Ochoa")

    def test_list_returns_both_rows_for_known_ids_and_leaves_out_unknown(self):
        ids = f"{self.client_a.user_id},999999,{self.client_b.user_id}"
        response = self.get(f"/internal/clients/?ids={ids}", self.headers)
        self.assertEqual(response.status_code, 200)
        results = response.json()["results"]
        self.assertEqual(
            [r["user"]["user_id"] for r in results],
            [self.client_a.user_id, self.client_b.user_id],
        )
        self.assertIsNone(results[1]["financialStatus"])

    def test_list_without_ids_is_400(self):
        self.assertEqual(self.get("/internal/clients/", self.headers).status_code, 400)
        self.assertEqual(
            self.get("/internal/clients/?ids=1,x", self.headers).status_code, 400
        )

    def test_list_takes_500_ids(self):
        ids = ",".join(str(i) for i in range(1, 501))
        self.assertEqual(
            self.get(f"/internal/clients/?ids={ids}", self.headers).status_code, 200
        )
        ids += ",501"
        self.assertEqual(
            self.get(f"/internal/clients/?ids={ids}", self.headers).status_code, 400
        )

    def test_detail_returns_the_newest_row_with_numbers_and_iso_dates(self):
        response = self.get(f"/internal/clients/{self.client_a.user_id}/", self.headers)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        fs = body["financialStatus"]
        self.assertEqual(fs["financial_status_id"], self.new.financial_status_id)
        self.assertEqual(fs["home_market_value"], 410000)
        self.assertIsInstance(fs["mortgage_overall_balance"], (int, float))
        self.assertEqual(fs["purchase_date"], "2015-06-15")
        self.assertEqual(fs["lender"], "ROCKET MORTGAGE")
        user = body["user"]
        self.assertEqual(user["fico"], 702)
        self.assertEqual(user["birth_date"], "1968-04")
        self.assertIs(user["do_not_call"], False)
        self.assertIsNone(body["household"])

    def test_detail_without_a_financial_row_is_null(self):
        body = self.get(
            f"/internal/clients/{self.client_b.user_id}/", self.headers
        ).json()
        self.assertIsNone(body["financialStatus"])

    def test_unknown_client_is_404(self):
        response = self.get("/internal/clients/999999/", self.headers)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"error": "No such client"})

    def test_a_linked_client_names_its_household(self):
        household = Household.objects.create()
        for user, role in ((self.client_a, "primary"), (self.client_b, "spouse")):
            HouseholdMember.objects.create(
                household=household,
                user_id=user.user_id,
                role=role,
                link_source="manual",
            )
        body = self.get(
            f"/internal/clients/{self.client_a.user_id}/", self.headers
        ).json()
        self.assertEqual(
            body["household"],
            {
                "householdId": household.id,
                "memberUserIds": sorted([self.client_a.user_id, self.client_b.user_id]),
            },
        )


class ClientPatchTests(InternalApiTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.rep = make_rep("rep.patch")
        self.headers = self.rep_headers(self.rep)
        self.user = make_user(
            "Cara", "Diaz", fico=640, birth_date="197002", email="cara@example.test"
        )
        self.fin = make_fin(
            self.user, home_market_value=400000, mortgage_current_rate=6
        )

    def patch(self, body, headers=None):
        return self.send(
            "patch",
            f"/internal/clients/{self.user.user_id}/",
            body,
            headers or self.headers,
        )

    def test_writes_only_the_given_columns_and_records_each_change(self):
        response = self.patch(
            {
                "user": {"fico": 701, "city": "RALEIGH"},
                "financialStatus": {"property_taxes": 4321.5, "lender": "PENNYMAC"},
            }
        )
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["user"]["fico"], 701)
        self.assertEqual(body["user"]["city"], "RALEIGH")
        self.assertEqual(body["user"]["email"], "cara@example.test")
        self.assertEqual(body["financialStatus"]["property_taxes"], 4321.5)
        self.assertEqual(body["financialStatus"]["lender"], "PENNYMAC")
        self.assertEqual(body["financialStatus"]["home_market_value"], 400000)

        edits = ClientFieldEdit.objects.filter(user_id=self.user.user_id)
        self.assertEqual(
            sorted(e.field_key for e in edits),
            ["city", "fico", "lender", "property_taxes"],
        )
        for edit in edits:
            self.assertEqual(edit.screen, "goodloan_app")
            self.assertEqual(edit.edited_by, self.rep.username)
        fico = edits.get(field_key="fico")
        self.assertEqual((fico.old_value, fico.new_value), ("640", "701"))
        self.assertEqual(
            edits.get(field_key="lender").financial_status_id,
            self.fin.financial_status_id,
        )

    def test_an_unchanged_value_records_nothing(self):
        self.patch({"user": {"fico": 640}})
        self.assertFalse(
            ClientFieldEdit.objects.filter(user_id=self.user.user_id).exists()
        )

    def test_financial_changes_go_to_the_newest_row(self):
        newer = make_fin(self.user, created_at="2026-10-01", home_market_value=420000)
        self.patch({"financialStatus": {"home_market_value": 430000}})
        newer.refresh_from_db()
        self.fin.refresh_from_db()
        self.assertEqual(newer.home_market_value, 430000)
        self.assertEqual(self.fin.home_market_value, 400000)
        # A typed home value beats the AVM, as on the Edit page.
        self.assertEqual(newer.home_market_value_source, MANUAL_SOURCE)

    def test_unknown_columns_and_user_id_are_400_naming_them(self):
        for body, named in (
            ({"user": {"user_id": 5}}, "user.user_id"),
            ({"user": {"cognito_sub": "x"}}, "user.cognito_sub"),
            ({"financialStatus": {"quoted_rate": 7}}, "financialStatus.quoted_rate"),
            (
                {"financialStatus": {"financial_status_id": 1}},
                "financialStatus.financial_status_id",
            ),
        ):
            response = self.patch(body)
            self.assertEqual(response.status_code, 400, body)
            self.assertIn(named, response.json()["error"])

    def test_a_rejected_column_writes_nothing(self):
        response = self.patch(
            {
                "user": {"city": "DURHAM"},
                "financialStatus": {"mortgage_current_rate": 75},
            }
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json()["field"], "financialStatus.mortgage_current_rate"
        )
        self.user.refresh_from_db()
        self.assertEqual(self.user.city, "SANFORD")
        self.assertFalse(
            ClientFieldEdit.objects.filter(user_id=self.user.user_id).exists()
        )

    def test_the_portals_validation_applies(self):
        for body, field in (
            ({"user": {"fico": 900}}, "user.fico"),
            ({"user": {"email": "not-an-email"}}, "user.email"),
            ({"user": {"zip_code": "123"}}, "user.zip_code"),
            ({"user": {"do_not_call": "yes"}}, "user.do_not_call"),
            ({"financialStatus": {"level": 9}}, "financialStatus.level"),
            (
                {"financialStatus": {"home_market_value": None}},
                "financialStatus.home_market_value",
            ),
            (
                {"financialStatus": {"purchase_date": "June"}},
                "financialStatus.purchase_date",
            ),
        ):
            response = self.patch(body)
            self.assertEqual(response.status_code, 400, body)
            self.assertEqual(response.json()["field"], field, body)

    def test_dates_round_trip_in_the_portals_storage_forms(self):
        response = self.patch(
            {
                "user": {"birth_date": "1971-03-09"},
                "financialStatus": {"purchase_date": "2016-07-01"},
            }
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.user.refresh_from_db()
        self.fin.refresh_from_db()
        self.assertEqual(self.user.birth_date, "197103")
        self.assertEqual(self.fin.purchase_date, "01/07/2016")
        body = response.json()
        self.assertEqual(body["user"]["birth_date"], "1971-03")
        self.assertEqual(body["financialStatus"]["purchase_date"], "2016-07-01")

    def test_do_not_call_and_middle_name(self):
        response = self.patch({"user": {"do_not_call": True, "middle_name": "Q"}})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(Users.objects.get(pk=self.user.user_id).do_not_call)
        self.assertEqual(
            set(ClientFieldEdit.objects.values_list("field_key", flat=True)),
            {"do_not_call", "middle_name"},
        )

    def test_the_service_token_cannot_write(self):
        response = self.patch({"user": {"city": "DURHAM"}}, self.service_headers())
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], "rep_required")

    def test_patching_an_unknown_client_is_404(self):
        response = self.send(
            "patch", "/internal/clients/999999/", {"user": {"city": "X"}}, self.headers
        )
        self.assertEqual(response.status_code, 404)

    def test_no_financial_row_is_400(self):
        bare = make_user("Dee", "Ng")
        response = self.send(
            "patch",
            f"/internal/clients/{bare.user_id}/",
            {"financialStatus": {"lender": "X"}},
            self.headers,
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            FinancialStatus.objects.filter(user_id=bare.user_id).count(), 0
        )
