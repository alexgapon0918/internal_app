"""Missing and assumed inputs: FICO precedence, assumed terms, no invented base
rate, and the Data Validation checklist that blocks documents (2026-10-19).

Salvador's decisions pinned here:
  1. The newest soft-pull FICO is copied into users.fico (sales_app/fico_sync);
     with no FICO at all the quote is priced at 620 and flagged as assumed.
  2. A blank loan term is 360 months, flagged.
  3. Every surface (dashboard, profile quote, each document, emails, mailer)
     lists what it needs; a missing input blocks it with a 409 that lists the
     blockers, and Data Validation on the client page shows the same list with
     a fix for each (sales_app/input_requirements).
  4. A missing home value stays a blocker, read from whatever source the
     engine resolved.
  And (coordinator, approved by Salvador): a product with no base rate is a
  missing input, not 6.75%.
"""

import datetime
from decimal import Decimal
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from sales_app import fico_sync, input_requirements
from sales_app.models import (
    BaseRate,
    ClientFieldEdit,
    FinancialStatus,
    PreFiPrequalification,
    Users,
)
from sales_app.services import (
    BASE_RATE_STAND_IN,
    build_cash_available_block,
    calculate_new_rate,
    get_base_rate,
    get_client_base_rate,
)
from sales_app.tests.test_add_spouse_356 import make_fin, make_user
from sales_app.tests.test_blank_inputs_unavailable import _quote, _mocked_db
from sales_app.tests.test_fha_loan_amount import _fha_data
from sales_app.tests.test_user_edit_row_selection import SignedInRepTestCase


def _pull(user, score, when, status="Success"):
    row = PreFiPrequalification.objects.create(
        user_id=user.user_id,
        requested_by="rep@example.com",
        consent_ip="10.0.0.1",
        consent_date=when,
        disclaimer_version="v1",
        fico_score=score,
        status=status,
    )
    # created_at is auto_now_add; set the pull's own time.
    PreFiPrequalification.objects.filter(pk=row.pk).update(created_at=when)
    row.refresh_from_db()
    return row


def _aware(*args):
    return timezone.make_aware(datetime.datetime(*args))


# --------------------------------------------------------------- FICO
class FicoPrecedenceTests(TestCase):
    def setUp(self):
        self.user = make_user("Fico", "Precedence", fico=650)
        self.fs = make_fin(self.user, created_at="2026-09-01")

    def _sync(self, **kwargs):
        return fico_sync.sync_soft_pull_fico(self.user, self.fs, **kwargs)

    def test_a_newer_pull_is_copied_and_recorded(self):
        _pull(self.user, 712, _aware(2026, 10, 2, 9))
        result = self._sync()
        self.assertTrue(result.changed)
        self.assertEqual(Users.objects.get(pk=self.user.pk).fico, 712)
        edit = ClientFieldEdit.objects.get(user_id=self.user.user_id, field_key="fico")
        self.assertEqual((edit.old_value, edit.new_value), ("650", "712"))
        self.assertEqual(edit.screen, fico_sync.SOFT_PULL_SCREEN)
        self.assertIn("10/02/2026", edit.note)
        source = fico_sync.fico_source(Users.objects.get(pk=self.user.pk), self.fs)
        self.assertEqual((source.source, source.label), ("soft_pull", "From soft pull"))

    def test_copy_is_idempotent(self):
        _pull(self.user, 712, _aware(2026, 10, 2, 9))
        self._sync()
        self.assertEqual(self._sync().reason, "same")
        self.assertEqual(
            ClientFieldEdit.objects.filter(user_id=self.user.user_id).count(), 1
        )

    def test_a_pull_older_than_the_file_is_not_copied(self):
        _pull(self.user, 712, _aware(2026, 8, 20, 9))
        self.assertEqual(self._sync().reason, "file_newer")
        self.assertEqual(Users.objects.get(pk=self.user.pk).fico, 650)

    def test_a_pull_on_the_file_day_counts_as_newer(self):
        _pull(self.user, 700, _aware(2026, 9, 1, 15))
        self.assertTrue(self._sync().changed)

    def test_a_rep_entry_after_the_pull_wins(self):
        _pull(self.user, 712, _aware(2026, 10, 2, 9))
        ClientFieldEdit.objects.create(
            user_id=self.user.user_id,
            field_key="fico",
            old_value="650",
            new_value="650",
            screen="edit",
            edited_by="rep",
            edited_at=_aware(2026, 10, 3, 9),
        )
        self.assertEqual(self._sync().reason, "file_newer")
        self.assertEqual(Users.objects.get(pk=self.user.pk).fico, 650)

    def test_failed_and_out_of_range_pulls_are_ignored(self):
        _pull(self.user, 712, _aware(2026, 10, 2, 9), status="Failure")
        _pull(self.user, 0, _aware(2026, 10, 3, 9))
        self.assertEqual(self._sync().reason, "no_soft_pull")

    def test_a_blank_fico_is_filled_even_by_the_conservative_backfill(self):
        Users.objects.filter(pk=self.user.pk).update(fico=None)
        self.user.refresh_from_db()
        _pull(
            self.user, 690, _aware(2026, 8, 1, 9)
        )  # older than the file: still fills a blank
        self.assertTrue(self._sync(conservative=True).changed)
        self.assertEqual(Users.objects.get(pk=self.user.pk).fico, 690)

    def test_the_backfill_leaves_an_unexplained_file_fico_for_review(self):
        _pull(self.user, 712, _aware(2026, 10, 2, 9))
        result = self._sync(conservative=True, dry_run=True)
        self.assertEqual(result.reason, "unverified_file_fico")
        self.assertEqual(Users.objects.get(pk=self.user.pk).fico, 650)

    def test_sync_after_pull_never_raises(self):
        with patch.object(fico_sync, "sync_soft_pull_fico", side_effect=RuntimeError):
            self.assertIsNone(fico_sync.sync_after_pull(self.user.user_id))

    def test_no_fico_reads_as_assumed_620(self):
        source = fico_sync.fico_source(Users(user_id=1, fico=None))
        self.assertTrue(source.assumed)
        self.assertEqual(source.value, 620)


class EditPageFicoIsDatedTests(SignedInRepTestCase):
    """A rep's FICO entry leaves a dated row, so a later pull knows it is older."""

    def test_editing_the_fico_logs_it(self):
        self.sign_in()
        user = make_user("Edit", "Fico", fico=640)
        make_fin(user, level=6)
        response = self.client.post(
            reverse("save_user_edit", args=[user.user_id]),
            {
                "first_name": "Edit",
                "last_name": "Fico",
                "zip": "27332",
                "fico": "701",
                "type": "Conventional",
            },
        )
        self.assertEqual(response.status_code, 200)
        edit = ClientFieldEdit.objects.get(user_id=user.user_id, field_key="fico")
        self.assertEqual(
            (edit.old_value, edit.new_value, edit.screen), ("640", "701", "edit")
        )
        self.assertEqual(
            fico_sync.fico_source(Users.objects.get(pk=user.pk)).source, "rep"
        )


# --------------------------------------------------------------- terms
class AssumedTermTests(SimpleTestCase):
    def test_blank_mortgage_term_is_360_and_flagged(self):
        data = _fha_data()
        data[50] = 6
        known = _quote(level=6)["calculatedData"]
        data_blank = _fha_data()
        data_blank[50] = 6
        data_blank[32] = 0
        from sales_app.services import UserFinancialStatus

        with _mocked_db():
            out = UserFinancialStatus(data_blank).to_dict()
        calc = out["calculatedData"]
        self.assertEqual(calc["quoteAssumedInputs"].get("mortgageTermLength"), 360)
        self.assertIs(calc["quoteAvailable"], True)
        if data[32] == 360:
            self.assertEqual(
                calc["totalMonthlySavingsWithTaxes"],
                known["totalMonthlySavingsWithTaxes"],
            )
        self.assertGreaterEqual(calc["remainingTermCurrentMortgage"], 0)

    def test_blank_goodloan_term_is_360_and_flagged(self):
        data = _fha_data()
        data[50] = 6
        data[48] = 0
        from sales_app.services import UserFinancialStatus

        with _mocked_db():
            calc = UserFinancialStatus(data).to_dict()["calculatedData"]
        self.assertEqual(calc["quoteAssumedInputs"].get("newTermWithGoodloan"), 360)
        self.assertIsNotNone(calc["newPaymentGoodLoanNoEscrow"])


# --------------------------------------------------------------- base rate
class NoInventedBaseRateTests(TestCase):
    def test_get_base_rate_returns_none_instead_of_a_default(self):
        BaseRate.objects.filter(client_type="conventional").delete()
        self.assertIsNone(get_base_rate(None))
        self.assertIsNone(get_base_rate(99))
        self.assertIsNone(get_base_rate(6))
        BaseRate.objects.create(
            client_type="conventional", base_rate=Decimal("0.07000")
        )
        self.assertAlmostEqual(get_base_rate(6), 0.07)

    def test_client_override_still_prices(self):
        with patch("sales_app.services.get_base_rate_override", return_value=0.05):
            self.assertEqual(get_client_base_rate(1, None), 0.05)

    def _engine(self, level=6, **kwargs):
        from sales_app.services import UserFinancialStatus

        data = _fha_data()
        data[50] = level
        with patch("sales_app.services.FinancialMetrics") as fm, patch(
            "sales_app.services.FhaCalculation"
        ) as fha, patch(
            "sales_app.services.soft_pull_heloc_totals_from_entries", return_value=None
        ), patch(
            "sales_app.services.property_estimated_value", return_value=None
        ), patch(
            "sales_app.services.get_cpi_data_for_year", return_value={}
        ), patch(
            "sales_app.services.get_base_rate", return_value=None
        ):
            fm.objects.filter.return_value.values_list.return_value.order_by.return_value = (
                []
            )
            fha.objects.filter.return_value.first.return_value = None
            return UserFinancialStatus(data, **kwargs).to_dict()["calculatedData"]

    def test_no_base_rate_makes_the_quote_unavailable(self):
        calc = self._engine(level=6)
        self.assertIs(calc["quoteAvailable"], False)
        self.assertEqual(calc["quoteUnavailableInputs"], ["baseRate"])
        self.assertEqual(
            calc["quoteUnavailableReasons"], ["No base rate for product Conventional"]
        )
        self.assertIsNone(calc["newRateGoodLoan"])
        self.assertIsNone(calc["baseGoodloanRate"])

    def test_no_level_says_so(self):
        calc = self._engine(level=None)
        self.assertEqual(calc["quoteUnavailableReasons"], ["No product level on file"])

    def test_a_file_rate_or_a_quoted_rate_prices_it(self):
        self.assertIs(self._engine(base_rate_override=0.06)["quoteAvailable"], True)
        calc = self._engine(quoted_rate=6.5)
        self.assertIs(calc["quoteAvailable"], True)
        self.assertAlmostEqual(calc["newRateGoodLoan"], 0.065)

    def test_the_stand_in_is_never_shown(self):
        self.assertEqual(BASE_RATE_STAND_IN, 0.0675)
        calc = self._engine()
        self.assertNotIn(
            BASE_RATE_STAND_IN, [v for v in calc.values() if isinstance(v, float)]
        )

    def test_cash_block_invents_no_rate(self):
        block = build_cash_available_block(
            {
                "financialData": {"homeMarketValue": 400000},
                "calculatedData": {"newRateGoodLoan": None},
            },
            requested_cash_out=20000,
        )
        self.assertIsNone(block["rate"])
        self.assertIsNone(block["additional_payment"])

    def test_dscr_projection_says_why(self):
        from sales_app import dscr_projection

        book = {
            "doors": [object()],
            "doors_missing_value": False,
            "door_value": Decimal("500000"),
            "door_loan_balance": Decimal("0"),
            "gross_rent": None,
        }
        verdict = {"max_ltv": Decimal("0.75"), "status": "qualifies"}
        result = dscr_projection.project(book, [], {}, verdict, base_rate=None)
        self.assertEqual(result["unavailable_reason"], dscr_projection.NO_BASE_RATE)
        self.assertGreater(
            calculate_new_rate(
                ltv=0.5, loan_amount=200_000, fico_score=700, today_base_rate=0.07
            ),
            0,
        )


# --------------------------------------------------------------- checklist
class ChecklistTests(TestCase):
    def _report(self, user, fs, **kwargs):
        from sales_app.views import get_user_financial_data

        context = get_user_financial_data(user.user_id)
        return input_requirements.build_report(
            context["user"],
            context["financial_status"],
            context["calculated_data"],
            **kwargs,
        )

    def test_a_complete_file_has_no_items(self):
        user = make_user("Full", "File", fico=720, birth_date="197001")
        fs = make_fin(
            user, level=6, original_loan_amount=320000, purchase_date="06/01/2018"
        )
        self.assertEqual([i.key for i in self._report(user, fs).items], [])

    def test_missing_home_value_blocks_every_quote_surface(self):
        user = make_user("No", "Home", fico=720, birth_date="197001")
        fs = make_fin(
            user,
            level=6,
            home_market_value=None,
            original_loan_amount=1,
            purchase_date="06/01/2018",
        )
        report = self._report(user, fs)
        item = next(i for i in report.items if i.key == "homeMarketValue")
        self.assertEqual(item.status, "missing")
        for surface in input_requirements.QUOTE + ("dashboard",):
            self.assertIn(surface, item.blocks)
        self.assertNotIn("qr_pdf", item.blocks)
        self.assertTrue(any("focus=home_market_value" in a.url for a in item.actions))

    def test_missing_fico_is_assumed_and_blocks_only_the_dashboard(self):
        user = make_user("No", "Fico", birth_date="197001")
        fs = make_fin(user, level=6, original_loan_amount=1, purchase_date="06/01/2018")
        item = next(i for i in self._report(user, fs).items if i.key == "fico")
        self.assertEqual(
            (item.status, item.value, item.blocks), ("assumed", "620", ["dashboard"])
        )
        self.assertEqual(item.actions[0].label, "Run soft pull")

    def test_people_fields(self):
        user = make_user("No", "Address", fico=720, address=None, city="")
        fs = make_fin(user, level=6, original_loan_amount=1, purchase_date="06/01/2018")
        report = self._report(user, fs)
        address = next(i for i in report.items if i.key == "mailingAddress")
        self.assertIn("street", address.detail)
        self.assertIn("qr_pdf", address.blocks)
        self.assertNotIn("email", address.blocks)
        birth = next(i for i in report.items if i.key == "birthDate")
        self.assertEqual(birth.blocks, ["one_pagers", "letters_age"])

    def test_the_dashboard_row_is_the_lowest_id(self):
        user = make_user("Two", "Rows", fico=720, birth_date="197001")
        make_fin(
            user,
            level=6,
            created_at="2025-01-01",
            original_loan_amount=None,
            purchase_date=None,
        )
        newest = make_fin(
            user,
            level=6,
            created_at="2026-09-01",
            original_loan_amount=1,
            purchase_date="06/01/2018",
        )
        report = self._report(user, newest)
        item = next(i for i in report.items if i.key == "originalLoanAmount")
        self.assertEqual(item.blocks, ["dashboard"])
        self.assertEqual(report.blocked_surfaces, ["dashboard"])

    def test_pipeline_imputed_flags_show_as_assumed(self):
        user = make_user("Imputed", "Flags", fico=720, birth_date="197001")
        fs = make_fin(user, level=6, original_loan_amount=1, purchase_date="06/01/2018")
        FinancialStatus.objects.filter(pk=fs.pk).update(
            original_loan_date_imputed=True, mortgage_current_rate_imputed=True
        )
        keys = {i.key: i for i in self._report(user, fs).items}
        self.assertEqual(keys["originalLoanDate"].status, "assumed")
        self.assertIn("filled by the import", keys["mortgageCurrentRate"].detail)
        self.assertFalse(keys["mortgageCurrentRate"].blocking)

    def test_title_fill_is_offered_when_the_title_has_it(self):
        user = make_user("Title", "Fill", fico=720, birth_date="197001")
        fs = make_fin(
            user,
            level=6,
            home_market_value=None,
            original_loan_amount=1,
            purchase_date="06/01/2018",
        )
        report = self._report(
            user, fs, title_fill={"values": {"home_market_value": "455000"}}
        )
        item = next(i for i in report.items if i.key == "homeMarketValue")
        self.assertEqual(item.actions[1].label, "Fill from title (455000)")
        self.assertIn("focus=titleFillButton", item.actions[1].url)

    def test_missing_base_rate_is_listed_with_its_fixes(self):
        BaseRate.objects.filter(client_type="conventional").delete()
        user = make_user("No", "Rate", fico=720, birth_date="197001")
        fs = make_fin(user, level=6, original_loan_amount=1, purchase_date="06/01/2018")
        item = next(i for i in self._report(user, fs).items if i.key == "baseRate")
        self.assertEqual(item.label, "No base rate for product Conventional")
        self.assertEqual(
            [a.label for a in item.actions],
            ["Set this client's rate", "Base Rates page"],
        )

    def test_every_document_url_maps_to_a_surface(self):
        from sales_app.urls import urlpatterns

        names = {p.name for p in urlpatterns if getattr(p, "name", None)}
        for name, surface in input_requirements.SURFACE_BY_URL_NAME.items():
            self.assertIn(name, names)
            self.assertIn(surface, input_requirements.SURFACES)


@override_settings(SECURE_SSL_REDIRECT=False)
class GatingTests(SignedInRepTestCase):
    def setUp(self):
        self.sign_in()
        pull = patch("sales_app.completeness.store.fetch_and_store")
        pull.start()
        self.addCleanup(pull.stop)

    def test_qr_pdf_with_no_address_lists_it_instead_of_a_500(self):
        user = make_user("No", "Street", fico=720, address=None)
        make_fin(user, level=6)
        response = self.client.get(
            reverse("generate_simple_qr_pdf", args=[user.user_id])
        )
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "Mailing address", status_code=409)
        self.assertContains(
            response, f"/user/{user.user_id}/#dataValidationInputs", status_code=409
        )

    def test_letters_need_a_birth_date_only_where_they_print_the_age(self):
        user = make_user("No", "Birthday", fico=720)
        make_fin(user, level=6)
        self.assertEqual(
            self.client.get(
                reverse("generate_second_letter", args=[user.user_id])
            ).status_code,
            200,
        )
        response = self.client.get(
            reverse("generate_fourth_letter", args=[user.user_id])
        )
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "Birth date", status_code=409)

    def test_a_missing_loan_date_blocks_the_book_not_the_email(self):
        user = make_user("No", "Loandate", fico=720, birth_date="197001")
        make_fin(user, level=6, original_loan_date=None)
        response = self.client.get(reverse("generate_pdf_book", args=[user.user_id]))
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "Original loan date", status_code=409)
        self.assertEqual(
            self.client.get(reverse("generate_email", args=[user.user_id])).status_code,
            200,
        )

    def test_profile_shows_the_checklist_with_actions(self):
        user = make_user("Check", "List", birth_date="197001")
        make_fin(user, level=6, home_market_value=None)
        html = self.client.get(
            reverse("user_detail", args=[user.user_id])
        ).content.decode()
        self.assertIn('id="dataValidationInputs"', html)
        self.assertIn('data-input-key="homeMarketValue"', html)
        self.assertIn('data-input-key="fico"', html)
        self.assertIn(f"/user/{user.user_id}/edit/?focus=home_market_value", html)
        self.assertIn(f"/user/{user.user_id}/soft_pull/", html)
        self.assertRegex(html, r'id="dataValidationInputsBadge">\s*\d+ inputs? missing')

    def test_the_edit_page_focuses_the_named_field(self):
        user = make_user("Focus", "Field", fico=720)
        make_fin(user, level=6)
        html = self.client.get(
            reverse("user_edit", args=[user.user_id]) + "?focus=fico"
        ).content.decode()
        self.assertIn("get('focus')", html)


class MailerTests(TestCase):
    def test_mailer_skips_a_client_with_no_address(self):
        from sales_app.management.commands.run_mailer_clients import blockers_for_mailer
        from sales_app.views import get_user_financial_data

        user = make_user("No", "Mail", fico=720, address=None)
        make_fin(user, level=6)
        labels = [
            i.label for i in blockers_for_mailer(get_user_financial_data(user.user_id))
        ]
        self.assertEqual(labels, ["Mailing address"])

    def test_assumed_inputs_do_not_skip(self):
        from sales_app.management.commands.run_mailer_clients import blockers_for_mailer
        from sales_app.views import get_user_financial_data

        user = make_user("Assumed", "Fico")
        make_fin(user, level=6, mortgage_term_length=None)
        self.assertEqual(blockers_for_mailer(get_user_financial_data(user.user_id)), [])
