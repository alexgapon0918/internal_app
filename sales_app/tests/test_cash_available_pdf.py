"""EXSTNGIMPL-359 -- the Additional cash figure reaches the generated PDF.

Salvador's report: the portal shows "Additional $200,000 for $1,398/mo" and the
generated PDF omits it. Reproduced on user 246839, who has $60,000 saved.

WHERE IT GOES, after a first attempt put it in the wrong document. The book
templates were the first target because the ticket says "the generated PDF
(book)", but the block was a foreign shape on those fixed-height print pages
and broke their layout. The document reps and clients actually use is
pdf.component.html, and it is the only place this now appears -- the book
templates are back exactly as they were.

WHAT IT REUSES. pdf.component.html already had this row, written and then
commented out with the note:

    "Cash included in this offer is not to add right now because 0 cash for
     the current loan is not user friendly"

That objection was correct, and gating the row on a non-zero amount is what
answers it. So the fix is the row its author intended, switched on only when
there is something to show, in the table it was designed for -- no new styles.

THE CAUSE WAS NEVER A WRONG FORMULA. generate_pdf did not call
prepare_book_context, so `cash_available` was not in its context at all; a
template include would have rendered nothing. The figures now come from
build_cash_available_block, the same function that fills the portal block, so
the screen and the document cannot drift apart.
"""

from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings

from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import FinancialStatus, Users
from sales_app.services import _with_cash_display, build_cash_available_block


def _calculated(new_loan=815_000.0, home_value=875_000.0, extra_scenario2=None):
    return {
        "financialData": {
            "homeMarketValue": home_value,
            "newTermWithGoodloan": 360,
            "level": 1,
        },
        "calculatedData": {
            "newLoanAmountGoodLoan": new_loan,
            "twoDeferredPayments": 23516.0,
            "estimatedMonthlyEscrow": 1135.395,
            "extraCashWithScenario2": extra_scenario2,
            "newRateGoodLoan": 7.25,
        },
    }


class TheFigureItselfTests(SimpleTestCase):
    """The portal's number, not a second derivation of it."""

    def test_a_saved_request_is_what_the_document_must_show(self):
        block = build_cash_available_block(_calculated(), requested_cash_out=60000)
        self.assertEqual(block["additional_cash"], 60000.0)
        self.assertGreater(block["additional_payment"], 0)

    def test_the_old_inline_equity_formula_disagrees_with_it(self):
        """Why a second formula was never acceptable. Remaining equity is
        home value minus the new loan; once a request is saved that amount is
        already inside the loan, so the two answers diverge."""
        calculated = _calculated(new_loan=875_000.0)
        equity = (
            calculated["financialData"]["homeMarketValue"]
            - calculated["calculatedData"]["newLoanAmountGoodLoan"]
        )
        block = build_cash_available_block(calculated, requested_cash_out=60000)
        self.assertEqual(equity, 0.0)
        self.assertEqual(block["additional_cash"], 60000.0)


class TheComponentPdfCarriesItTests(SimpleTestCase):
    """The figures the document is given.

    This used to assert against the template text, on the grounds that
    pdf.component.html reads dozens of keys and a stub context would test the
    stub. That was the wrong trade: template text cannot show whether the row
    renders, and the defect was a context key that was never set. The document
    is rendered for real in TheDocumentActuallyRendersItTests below; what is
    left here is the arithmetic that feeds it.
    """

    def test_the_numbers_it_prints_are_the_portal_numbers(self):
        """The behavioural half: whatever the template binds, these are the
        values it receives."""
        block = build_cash_available_block(_calculated(), requested_cash_out=60000)
        self.assertEqual(block["additional_cash"], 60000.0)
        self.assertGreater(block["additional_payment"], 0)

    def test_the_block_says_whether_a_rep_actually_asked(self):
        """The portal wants the fallback -- it is a prefill the rep edits.
        A document a client reads does not. The flag is what separates them,
        so the two screens can keep sharing one function."""
        asked = build_cash_available_block(_calculated(), requested_cash_out=60000)
        self.assertTrue(asked["additional_cash_is_requested"])

        defaulted = build_cash_available_block(_calculated())
        self.assertFalse(defaulted["additional_cash_is_requested"])

    def test_the_portal_still_gets_its_prefill(self):
        """Gating the document must not empty the box on the soft-pull page."""
        defaulted = build_cash_available_block(_calculated())
        self.assertGreater(defaulted["additional_cash"], 0)

    def test_a_client_with_no_cash_yields_nothing_to_print(self):
        block = build_cash_available_block(_calculated(new_loan=875_000.0))
        self.assertEqual(block["additional_cash"], 0.0)


@override_settings(SECURE_SSL_REDIRECT=False)
class TheDocumentActuallyRendersItTests(TestCase):
    """Drives generate_pdf and reads the page it returns.

    These replaced assertions against the template text. Those proved the row
    was written, not that it renders: the defect being fixed was a context key
    that was never set, which template text cannot show. A review of this
    branch made the same point, and it had already been made twice on this
    project.
    """

    databases = ["default", "for_auth"]
    UID = 9359

    def setUp(self):
        # A FICO, a home value and the mortgage balance and payment: without
        # them the customer PDF is refused with the missing-inputs page
        # (CALC-09, input_requirements), which is not what this tests.
        self.user = Users.objects.create(
            user_id=self.UID,
            first_name="Pdf",
            last_name="Tester",
            address="1 Test St",
            zip_code="92101",
            city="San Diego",
            state="CA",
            fico=720,
        )
        self.fs = FinancialStatus.objects.create(
            user=self.user,
            level=1,
            created_at=date.today(),
            new_term_with_goodloan=360,
            home_market_value=875_000,
            mortgage_overall_balance=400_000,
            mortgage_monthly_payment=2_600,
        )
        debug_patch = patch("auth_app.signals.DEBUG", True)
        debug_patch.start()
        self.addCleanup(debug_patch.stop)
        rep = get_user_model().objects.create_user(
            username="rep359", password="pw12345!"
        )
        self.client.force_login(rep)
        device = TOTPDevice.objects.create(user=rep, name="default", confirmed=True)
        otp = patch("sales_app.middleware.devices_for_user", return_value=[device])
        otp.start()
        self.addCleanup(otp.stop)

    def _render(self, additional_cash, additional_payment=360.0, requested=True):
        """Render the real document, with the block the view builds stubbed to
        a known figure. Only the block is stubbed; the template, the context
        and the view are the real ones."""
        block = dict(
            home_value=875_000.0,
            additional_cash_is_requested=requested,
            additional_cash=additional_cash,
            additional_payment=additional_payment,
            deferred_payments=0.0,
            escrow_refund=0.0,
            deferred_and_escrow=0.0,
            total=additional_cash,
            rate=0.06,
            term=360,
        )
        block = _with_cash_display(block)
        with patch("sales_app.views.build_cash_available_block", return_value=block):
            response = self.client.get(f"/user/{self.UID}/pdf/")
        self.assertEqual(response.status_code, 200, response.content[:400])
        return response.content.decode("utf-8", "replace")

    def test_the_row_appears_when_there_is_cash(self):
        page = self._render(60_000.0)
        self.assertIn("Additional Cash in This Offer", page)

    def test_the_amount_printed_is_the_one_from_the_block(self):
        """The whole point: the document and the portal read one function."""
        page = self._render(60_000.0)
        self.assertIn("60,000", page)

    def test_the_monthly_figure_is_printed_too(self):
        """The ticket names "the Additional amount (and its associated /mo
        figure)"."""
        page = self._render(60_000.0, additional_payment=1_398.0)
        index = page.index("Additional Cash in This Offer")
        self.assertIn("1,398", page[index : index + 1200])

    def test_the_row_sits_in_the_offer_table_not_a_new_block(self):
        """It reuses the row its author wrote, and the styles already there,
        so it cannot break the layout the way the book pages did."""
        page = self._render(60_000.0)
        index = page.index("Additional Cash in This Offer")
        row = page[index - 400 : index + 900]
        self.assertIn("content__title", row)
        self.assertIn("content__number", row)

    def test_the_row_is_absent_when_there_is_nothing_to_show(self):
        """Its author commented it out because "0 cash for the current loan is
        not user friendly". Gating is what made switching it on safe."""
        page = self._render(0.0)
        self.assertNotIn("Additional Cash in This Offer", page)

    def test_the_row_is_absent_when_nobody_asked_for_the_cash(self):
        """Review raised this, and the book is full of it: the block falls
        back to scenario-2 cash and then to equity under the LTV ceiling, so
        the figure is non-zero for almost everyone. Gating on the amount alone
        printed "Additional Cash in This Offer" over money no rep had
        requested -- on 78 of 80 sampled clients, up to $226,086 with a /mo
        beside it."""
        page = self._render(226_086.0, additional_payment=1_620.0, requested=False)
        self.assertNotIn("Additional Cash in This Offer", page)

    def test_the_row_is_present_when_a_rep_did_ask(self):
        """The case the ticket was filed for."""
        page = self._render(60_000.0, requested=True)
        self.assertIn("Additional Cash in This Offer", page)

    def test_the_view_puts_the_block_in_the_context_at_all(self):
        """The actual cause. generate_pdf never called prepare_book_context,
        so `cash_available` was missing and an include rendered nothing."""
        with patch(
            "sales_app.views.build_cash_available_block",
            wraps=build_cash_available_block,
        ) as built:
            response = self.client.get(f"/user/{self.UID}/pdf/")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(built.called, "generate_pdf did not build the block")


class TheBookIsLeftAloneTests(SimpleTestCase):
    """The first attempt put this in the book and broke those pages.

    They are fixed-height print pages built around three-cell equity rows; a
    four-line block is a different shape and does not sit in them. The book
    templates are byte-for-byte what they were before this ticket, and these
    assertions keep them that way.
    """

    BOOK = (
        "pdf_book.html",
        "partials/short_book/equity_tax_effective_pages.html",
        "partials/short_book/cash_available_page.html",
    )

    def _source(self, name):
        from pathlib import Path

        from django.conf import settings

        return Path(settings.BASE_DIR, "templates", name).read_text()

    def test_no_book_template_carries_the_cash_block(self):
        for name in self.BOOK:
            with self.subTest(page=name):
                self.assertNotIn("pdf_cash_available", self._source(name))

    def test_the_book_keeps_its_own_equity_rows(self):
        """Removed once and restored. Whatever their labels say, taking them
        out left holes in the layout.

        EXSTNGIMPL-387 repointed them rather than removing them: the figure
        was a bare subtraction done here in the template, which is how an
        FHA client's PDF reached them reading "$-10,533". The count is what
        this guard is about, so it still has to be four a page.

        EXSTNGIMPL-396 moved the second-row "additional + debt = total" cells
        into partials/ssp_cash_equation_row.html (cash_equation, so the three
        printed figures add up). Each page still has both rows: the first-row
        cells read additionalCashAvailable here, and each include brings the
        second-row cell back.
        """
        for name in (
            "pdf_book.html",
            "partials/short_book/equity_tax_effective_pages.html",
        ):
            with self.subTest(page=name):
                source = self._source(name)
                self.assertEqual(
                    source.count(
                        "calculated_data.calculatedData.additionalCashAvailable"
                    )
                    + source.count(
                        '{% include "partials/ssp_cash_equation_row.html" %}'
                    ),
                    4,
                )
        self.assertIn(
            "cash_equation.additional",
            self._source("partials/ssp_cash_equation_row.html"),
        )

    def test_the_book_no_longer_subtracts_in_the_template(self):
        """The unfloored form, which could not be floored where it lived."""
        for name in self.BOOK:
            with self.subTest(page=name):
                self.assertNotIn("homeMarketValue|sub:", self._source(name))

    def test_the_retired_partial_is_gone(self):
        """Nothing includes it any more, so it does not linger as a trap for
        whoever next wonders where the figure should live."""
        from pathlib import Path

        from django.conf import settings

        self.assertFalse(
            Path(
                settings.BASE_DIR, "templates", "partials", "pdf_cash_available.html"
            ).exists()
        )
