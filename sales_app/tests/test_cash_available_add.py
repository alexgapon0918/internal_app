"""EXSTNGIMPL-360 -- the Additional field and what "Add Cash" actually adds.

Four requirements on the ticket. Three are implemented here; the fourth
(prepopulate by loan type) is NOT, and the reason is recorded in
ThePrepopulationByLoanTypeTests at the bottom rather than left for someone to
rediscover.

The Cash Available block has four line items: Estimated Home Value,
Additional, Deferred Payments and Escrow, Total. Only ONE of them is borrowed
-- Additional. Deferred payments and the escrow refund are cash the client
receives at closing without the loan growing, which is why the block's own
total and the amount the button borrows are different numbers and always
were.
"""

from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

from sales_app.client_types import (
    LEVEL_CONVENTIONAL,
    LEVEL_DSCR,
    LEVEL_FHA,
    LEVEL_VA_CASHOUT,
    max_ltv_cap_for_level,
)
from sales_app.services import build_cash_available_block


def _soft_pull_source():
    return Path(settings.BASE_DIR, "templates", "soft_pull.html").read_text()


class TheAdditionalFieldIsEditableTests(SimpleTestCase):
    """R2: "the prepopulated Additional amount must remain a user-editable
    field, not a locked/computed display value"."""

    def test_it_is_an_input_not_a_rendered_figure(self):
        source = Path(
            settings.BASE_DIR,
            "templates",
            "partials",
            "soft_pull_cash_available.html",
        ).read_text()
        self.assertIn('data-cash-field="additional_cash"', source)
        self.assertIn(
            '<input type="number" class="form-control form-control-sm '
            'cash-available-input" data-cash-field="additional_cash"',
            source,
        )

    def test_it_is_not_readonly_or_disabled(self):
        source = Path(
            settings.BASE_DIR,
            "templates",
            "partials",
            "soft_pull_cash_available.html",
        ).read_text()
        start = source.index('data-cash-field="additional_cash"\n')
        field = source[start : start + 300]
        self.assertNotIn("readonly", field)
        self.assertNotIn("disabled", field)


class TheButtonAddsOnlyTheAdditionalTests(SimpleTestCase):
    """R3/R4: "Add only the Additional field's current value"."""

    def test_the_button_label_reads_the_additional_not_the_total(self):
        """The defect. The click handler always financed Additional alone, but
        the button advertised the block TOTAL -- so a rep reading
        "Add $88,058 Cash" got $60,000 and the missing $28,058 was deferred
        payments and escrow, which are never borrowed."""
        source = _soft_pull_source()
        start = source.index("function updateTotal() {")
        body = source[start : start + 1600]
        self.assertIn("const addable = additionalCashForQuote();", body)
        self.assertIn("setAddButtonLabel('Add', addableFormatted)", body)

    def test_the_total_row_still_shows_the_whole_figure(self):
        """Scoping the BUTTON must not change the Total line item: the client
        does receive the deferred payments and escrow, just not as borrowed
        money. The ticket lists Total as part of the layout it wants kept."""
        source = _soft_pull_source()
        start = source.index("function updateTotal() {")
        body = source[start : start + 1600]
        self.assertIn("const total = currentTotal();", body)
        self.assertIn("if (totalEl) totalEl.textContent = formatted;", body)

    def test_the_added_state_tracks_what_was_added(self):
        """addedTotal is compared against the tracked quantity to decide
        whether the button still says "Added". Tracking the block total while
        labelling the Additional cleared the state on the next repaint for
        every client with non-zero deferred payments."""
        source = _soft_pull_source()
        self.assertIn("addedTotal = financed;", source)
        self.assertNotIn("addedTotal = total;", source)

    def test_only_the_additional_row_is_financed(self):
        source = _soft_pull_source()
        start = source.index("function additionalCashForQuote() {")
        body = source[start : start + 400]
        self.assertIn('[data-cash-row="additional"]', body)
        self.assertIn('data-cash-field="additional_cash"', body)
        for never_borrowed in ("deferred_payments", "escrow_refund", "home_value"):
            self.assertNotIn(never_borrowed, body)


class TheSingleLineItemTests(SimpleTestCase):
    """R4: "Create a single new line item for that amount (not modify/
    duplicate existing rows)"."""

    def test_the_row_exists_once(self):
        source = _soft_pull_source()
        self.assertEqual(source.count('id="softPullRequestedCashOutRow"'), 1)
        # The rendered label, not every mention -- the comment above the row
        # quotes "REQUESTED CASH OUT $0.00" while explaining why it is gated.
        self.assertEqual(
            source.count('<p class="mb-0 text-uppercase">REQUESTED CASH OUT</p>'),
            1,
        )

    def test_it_renders_only_when_there_is_cash(self):
        """~225,000 clients have requested none. "REQUESTED CASH OUT $0.00"
        tells each of them they asked for cash and were refused."""
        source = _soft_pull_source()
        self.assertIn(
            "{% if calculated_data.calculatedData.requestedCashOut %}", source
        )

    def test_the_amount_is_exposed_to_the_template(self):
        import inspect

        from sales_app.services import UserFinancialStatus

        self.assertIn(
            '"requestedCashOut": self._requested_cash_out',
            inspect.getsource(UserFinancialStatus),
        )

    def test_it_does_not_touch_the_tradeline_rows(self):
        """ "not modify/duplicate existing rows". It is a totals line, beside
        TOTAL WITH MORTGAGE, not an entry in the debt list."""
        source = _soft_pull_source()
        row = source.index('id="softPullRequestedCashOutRow"')
        total_with_mortgage = source.index("TOTAL WITH MORTGAGE")
        self.assertLess(row, total_with_mortgage)
        self.assertIn("final-total-row", source[row - 200 : row])


class ThePrepopulationByLoanTypeTests(SimpleTestCase):
    """R1, resolved on the ticket by Salvador:

        additional = (LTVCAP x home value) - new loan

    "the home amount field in the above is capped at the LTV Cap of the
    program". That settles the ambiguity flagged earlier -- read literally,
    "100% of Estimated Home Value" would have put a VA borrower's entire house
    in the Additional field.

    Without the cap the field offered a Conventional borrower the equity
    between their 80% loan and 100% of their home, which the product cannot
    lend. Client 322445 was shown $114,667.40 of additional cash on a loan
    already written to the 80% maximum; it is now $0.00. VA and FHA have a
    100% cap so their figure does not move.

    NOT IMPLEMENTED HERE, deliberately -- Zaur's finding on the ticket: FHA's
    cap really is wrong (HUD caps FHA cash-out at 80%), but level 3 is not who
    our FHA borrowers are. Presence of a row in fha_calculations is the FHA
    flag, and prod has 17,126 such users against 6,339 at level 3, overlapping
    by only 203. Changing max_ltv_cap_for_level would move 6,136 non-FHA
    clients and miss 16,923 real ones, so that fix belongs where FHA is
    actually decided and is its own change.
    """

    def _block(
        self,
        level,
        home_value=1_000_000.0,
        new_loan=700_000.0,
        scenario2=None,
        requested=None,
    ):
        calculated = {
            "financialData": {
                "homeMarketValue": home_value,
                "newTermWithGoodloan": 360,
                "level": level,
            },
            "calculatedData": {
                "newLoanAmountGoodLoan": new_loan,
                "twoDeferredPayments": 0.0,
                "estimatedMonthlyEscrow": 0.0,
                "extraCashWithScenario2": scenario2,
                "newRateGoodLoan": 7.0,
            },
        }
        return build_cash_available_block(calculated, requested_cash_out=requested)

    def test_an_eighty_percent_product_is_measured_against_eighty_percent(self):
        block = self._block(LEVEL_CONVENTIONAL)
        self.assertEqual(block["additional_cash"], 100_000.0)  # 0.8m - 700k

    def test_a_hundred_percent_product_is_measured_against_the_whole_home(self):
        block = self._block(LEVEL_VA_CASHOUT)
        self.assertEqual(block["additional_cash"], 300_000.0)  # 1.0m - 700k

    def test_fha_still_follows_its_current_cap(self):
        """80% since ISA-08 (HUD's FHA cash-out cap); it was 100% before. This
        test moved with it, which is the point of reading the cap rather than
        hardcoding it."""
        self.assertEqual(
            self._block(LEVEL_FHA)["additional_cash"],
            self._block(LEVEL_CONVENTIONAL)["additional_cash"],
        )

    def test_the_cap_is_read_not_hardcoded(self):
        """Every 80% product gets the 80% basis, and none of them is named in
        build_cash_available_block."""
        for level in (LEVEL_CONVENTIONAL, LEVEL_DSCR):
            with self.subTest(level=level):
                self.assertEqual(
                    self._block(level)["additional_cash"],
                    max_ltv_cap_for_level(level) * 1_000_000.0 - 700_000.0,
                )

    def test_a_loan_already_at_the_ceiling_offers_nothing_more(self):
        """322445 as Conventional: the loan IS the cap, so there is no further
        cash. It read $114,667.40 before."""
        block = self._block(
            LEVEL_CONVENTIONAL, home_value=573_337.0, new_loan=458_669.60
        )
        self.assertEqual(block["additional_cash"], 0.0)

    def test_a_saved_request_still_wins(self):
        block = self._block(LEVEL_CONVENTIONAL, requested=25_000)
        self.assertEqual(block["additional_cash"], 25_000.0)

    def test_scenario_two_still_wins_over_the_default(self):
        block = self._block(LEVEL_CONVENTIONAL, scenario2=42_000)
        self.assertEqual(block["additional_cash"], 42_000.0)

    def test_an_unknown_level_falls_back_to_the_whole_home(self):
        """Not every caller has a level. The default cap is 1.0, which is the
        behaviour this field had before the change."""
        self.assertEqual(self._block(None)["additional_cash"], 300_000.0)


class TheRateBumpAboveNinetyLtvTests(SimpleTestCase):
    """George, via Salvador on the ticket: "bump half a point on the rate if
    the LTV is above 90%".

    SUPERSEDED 2026-10-14 (Salvador: "No more hardcoded LLPAS, now we use a
    movable base rate ... and add the average from the LLPAS on the Rate
    Sheets"). There is no fixed half point any more: high-LTV cash-out is
    priced by each lender's own adjustment, averaged (test_rate_sheet_llpas).
    What remains true and is pinned here: a VA cash-out above 90% never prices
    better than the same loan at 85%, and products without a rate sheet quote
    the base rate whatever the LTV.
    """

    def _rate(self, ltv, family="va"):
        from sales_app.services import calculate_new_rate

        return calculate_new_rate(
            ltv=ltv,
            loan_amount=400_000,
            fico_score=720,
            today_base_rate=0.0725,
            family=family,
            state="TX",
        )

    def test_above_ninety_never_prices_better(self):
        self.assertGreaterEqual(self._rate(0.95), self._rate(0.85))

    def test_no_sheet_no_ltv_bump(self):
        self.assertEqual(self._rate(0.95, family=None), 0.0725)
        self.assertEqual(self._rate(0.80, family=None), 0.0725)


class ATypedAmountIsSavedTests(SimpleTestCase):
    """EXSTNGIMPL-359 follow-up. Zaur: "requested_cash_out is only persisted
    when the rep clicks Add ... Cash. A rep who types into the Additional field
    without clicking Add sees their number on screen and the prefill in the
    PDF" -- the shape of the original report, since "$200,000 for $1,398/mo"
    reads like a typed figure.

    THESE ARE SOURCE ASSERTIONS AND THEY ARE NOT THE REAL COVERAGE. Review
    made the point plainly: the first attempt at this fix was checked the same
    way and shipped two bugs green -- a listener bound to the cash box that
    never saw the /mo box, and a cleared field that silently kept its old
    value. Strings in a template cannot catch either.

    What actually covers them:
      * the cleared-field bug, by
        test_requested_cash_out.TheSaveEndpointHonoursTheFieldTests, which
        POSTs the save endpoint and reads the column back;
      * the /mo box, by nothing automated. The repo has no browser harness,
        and the capture below is the only line that sees both boxes, so it is
        pinned here for want of somewhere better.
    """

    def _source(self):
        from pathlib import Path

        from django.conf import settings

        return Path(settings.BASE_DIR, "templates", "soft_pull.html").read_text()

    def test_the_capture_sits_where_both_boxes_are_seen(self):
        """Inside the shared handler, after the two-way sync -- not on the
        cash input alone. Editing /mo updates the cash box by assigning
        .value, and a programmatic assignment fires no input event, so a
        listener bound to the cash box misses it entirely."""
        source = self._source()
        # Anchored on the capture itself: "syncingAdditional = false" also
        # matches the `let` declaration hundreds of lines earlier.
        i = source.index("const typedCash = cashInput")
        block = source[i - 1200 : i + 700]
        self.assertIn("softPullRequestedCashOut", block)
        self.assertIn("cashInput.value", block)
        self.assertIn("markAsChanged()", block)

    def test_no_listener_is_bound_to_the_cash_box_alone(self):
        """The shape of the first attempt, which missed /mo."""
        self.assertNotIn("additionalInput.addEventListener", self._source())

    def test_a_cleared_field_sends_an_empty_string_not_nothing(self):
        """null makes collectSoftPullSavePayload omit the key; the view then
        reads "__absent__" and never calls apply_requested_cash_out, so the
        old saved amount survives the rep deleting it."""
        source = self._source()
        i = source.index("const typedCash = cashInput")
        self.assertIn("typedCash === ''", source[i : i + 400])
        self.assertIn("if (softPullRequestedCashOut !== null)", source)

    def test_the_saved_value_still_reaches_the_payload(self):
        self.assertIn(
            "payload.requested_cash_out = softPullRequestedCashOut", self._source()
        )
