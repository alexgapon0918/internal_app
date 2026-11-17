"""GET /internal/clients/<id>/dscr/, the borrower DSCR dashboard (EXSTNGIMPL-399).

What these pin is what a borrower must never get: another client's file, the
coverage verdict's route (Sal, spike review 2026-10-27), text written for
reps, and anything at all while the switch is off.
"""

import json
from decimal import Decimal
from unittest.mock import patch

from django.db import DatabaseError

from internal_api import openapi
from sales_app.models import (
    ClientBaseRateOverride,
    PortalSetting,
    PropertyEntry,
    SoftPullEntry,
)

from .helpers import InternalApiTestCase, make_fin, make_user
from .test_contract import validate

ROUTES = ("qualifies", "provisional", "no_ratio", "declined")


def _keys(value):
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _keys(item)
    elif isinstance(value, list):
        for item in value:
            yield from _keys(item)


def _strings(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, str):
        yield value


class DscrTestCase(InternalApiTestCase):
    def setUp(self):
        super().setUp()
        PortalSetting.objects.create(
            key=PortalSetting.BORROWER_DSCR_DASHBOARD, enabled=True
        )
        self.borrower = self.dscr_client(
            "Marcus", "1428 Maple Ave", lender="ALLY BANK", rent="3000"
        )

    def dscr_client(self, first_name, address, lender, rent):
        """A level-5 file with one rental door and one personal debt.

        Rent 3,000 against a 1,500 P&I payment with no escrow on file is
        2.00x on P&I: the "provisional" route, which must not reach the page.
        """
        user = make_user(first_name, "Bennett", fico=720)
        make_fin(user, level=5)
        PropertyEntry.objects.create(
            user_id=user.user_id,
            address=address,
            address_normalized=address.upper(),
            estimated_value=Decimal("400000"),
            open_loan_balance=Decimal("200000"),
            open_loan_payment=Decimal("1500"),
            monthly_rent=Decimal(rent),
            rent_source="lease",
        )
        SoftPullEntry.objects.create(
            user_id=user.user_id,
            category="revolving",
            lender=lender,
            balance_amount=Decimal("12000"),
            payment_amount=Decimal("360"),
            interest_rate=Decimal("24.99"),
        )
        ClientBaseRateOverride.objects.create(
            user_id=user.user_id, base_rate=Decimal("0.07000"), set_by="test"
        )
        return user

    def dscr(self, user, headers=None):
        return self.get(
            f"/internal/clients/{user.user_id}/dscr/",
            self.service_headers() if headers is None else headers,
        )

    def assertConforms(self, response):
        self.assertEqual(response.status_code, 200, response.content[:300])
        errors = validate(response.json(), openapi.DSCR_DASHBOARD)
        self.assertEqual(errors, [])
        return response.json()


class ShapeTests(DscrTestCase):
    def test_a_dscr_client_gets_the_documented_shape(self):
        body = self.assertConforms(self.dscr(self.borrower))
        self.assertTrue(body["enabled"])
        self.assertTrue(body["projection"]["available"], body["projection"])
        self.assertEqual(
            [p["address"] for p in body["portfolio"]["properties"]],
            ["1428 Maple Ave"],
        )
        self.assertEqual(body["debts"]["personal"]["rows"][0]["lender"], "ALLY BANK")

    def test_figures_are_the_dscr_pages_own(self):
        """Both read views.dscr_figures(); the borrower gets its numbers."""
        from sales_app.views import dscr_figures

        page = dscr_figures(self.borrower.user_id)
        body = self.dscr(self.borrower).json()
        self.assertEqual(
            body["projection"]["max_cash"]["new_loan"],
            float(page["projection"]["max_cash"]["new_loan"]),
        )
        self.assertEqual(body["coverage"]["ratio"], float(page["coverage"]["ratio"]))
        self.assertEqual(body["door_cash_out"], float(page["verdict"]["door_cash_out"]))

    def test_a_rep_token_may_read_it_too(self):
        response = self.dscr(self.borrower, self.rep_headers())
        self.assertConforms(response)


class NoVerdictRouteTests(DscrTestCase):
    def assertNoRoute(self, body):
        keys = set(_keys(body))
        self.assertNotIn("verdict", keys)
        self.assertNotIn("route", keys)
        self.assertNotIn("status", keys)
        for text in _strings(body):
            self.assertNotIn(text, ROUTES)

    def test_a_provisional_file_says_nothing_about_its_route(self):
        self.assertNoRoute(self.dscr(self.borrower).json())

    def test_a_declined_file_says_nothing_about_its_route(self):
        # The 299 page's declined fixture: 1,000 rent against 380,000 owed.
        PropertyEntry.objects.filter(user_id=self.borrower.user_id).update(
            monthly_rent=Decimal("1000"), open_loan_balance=Decimal("380000")
        )
        body = self.assertConforms(self.dscr(self.borrower))
        self.assertNoRoute(body)
        self.assertIsNone(body["door_cash_out"])


class RepTextTests(DscrTestCase):
    def test_no_base_rate_is_a_code_not_the_reps_instruction(self):
        with patch("sales_app.services.get_client_base_rate", return_value=None):
            response = self.dscr(self.borrower)
        body = self.assertConforms(response)
        self.assertEqual(
            body["projection"], {"available": False, "reason": "not_priced"}
        )
        self.assertNotIn(b"Base Rates page", response.content)

    def test_a_missing_fico_is_a_flag_not_the_reps_instruction(self):
        type(self.borrower).objects.filter(pk=self.borrower.pk).update(fico=None)
        response = self.dscr(self.borrower)
        body = self.assertConforms(response)
        self.assertTrue(body["projection"]["fico_missing_assumed_640"])
        self.assertNotIn(b"Enter the client", response.content)

    def test_debts_a_rep_excluded_are_left_out(self):
        SoftPullEntry.objects.create(
            user_id=self.borrower.user_id,
            category="installment",
            lender="EXCLUDED LENDER",
            balance_amount=Decimal("5000"),
            payment_amount=Decimal("100"),
            flag_for_including=False,
        )
        self.assertNotIn(b"EXCLUDED LENDER", self.dscr(self.borrower).content)


class ScopingTests(DscrTestCase):
    def test_one_clients_answer_holds_nothing_of_anothers(self):
        other = self.dscr_client(
            "Dana", "77 Harbor Rd", lender="OTHER CREDIT UNION", rent="2500"
        )
        mine = self.dscr(self.borrower).content
        theirs = self.dscr(other).content
        self.assertNotIn(b"77 Harbor Rd", mine)
        self.assertNotIn(b"OTHER CREDIT UNION", mine)
        self.assertNotIn(b"1428 Maple Ave", theirs)
        self.assertNotIn(b"ALLY BANK", theirs)

    def test_no_token_and_a_wrong_token_are_refused(self):
        self.assertEqual(self.dscr(self.borrower, {}).status_code, 403)
        wrong = self.service_headers("not-the-secret")
        self.assertEqual(self.dscr(self.borrower, wrong).status_code, 403)

    def test_a_client_who_is_not_dscr_is_refused(self):
        user = make_user("Ned", "Yu")
        make_fin(user, level=1)
        response = self.dscr(user)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], "not_dscr")

    def test_an_unknown_client_is_not_found(self):
        response = self.get("/internal/clients/999999/dscr/", self.service_headers())
        self.assertEqual(response.status_code, 404)


class SwitchTests(DscrTestCase):
    def test_switched_off_says_only_that(self):
        PortalSetting.objects.filter(key=PortalSetting.BORROWER_DSCR_DASHBOARD).update(
            enabled=False
        )
        self.assertEqual(self.dscr(self.borrower).json(), {"enabled": False})

    def test_no_row_is_off(self):
        PortalSetting.objects.all().delete()
        self.assertEqual(self.dscr(self.borrower).json(), {"enabled": False})

    def test_off_answers_the_same_for_a_client_who_does_not_exist(self):
        PortalSetting.objects.all().delete()
        response = self.get("/internal/clients/999999/dscr/", self.service_headers())
        self.assertEqual(json.loads(response.content), {"enabled": False})

    def test_a_missing_table_is_off(self):
        """Deploy never runs migrate, so the code can ship before 0088 does."""
        with patch.object(
            PortalSetting.objects, "filter", side_effect=DatabaseError("no table")
        ):
            self.assertFalse(PortalSetting.is_on(PortalSetting.BORROWER_DSCR_DASHBOARD))
