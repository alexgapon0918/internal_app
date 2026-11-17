"""The indicative base rate quoted against an investor from the feed.

Pure arithmetic over two hand-entered lender price ladders, so SimpleTestCase:
no database, no vendor call, no credit spent.

The rule under test is George's, relayed by Salvador on EXSTNGIMPL-322
(comment 17410): for a rate sheet you take the rate whose base price is
nearest 100, and you ignore the loan-level adjustments. Two sheets, so the
quoted figure is the mean of the two par rates.
"""

from datetime import date
from decimal import Decimal

from django.template.loader import render_to_string
from django.test import SimpleTestCase

from sales_app.utils.elementix import base_rate, source

PERSON_ID = "f1a2b3c4-0000-4000-8000-000000000001"


class ParRateTests(SimpleTestCase):
    def test_picks_the_rung_whose_price_is_nearest_par(self):
        ladder = (
            (Decimal("7.375"), Decimal("99.538")),
            (Decimal("7.500"), Decimal("99.913")),
            (Decimal("7.625"), Decimal("100.288")),
        )
        self.assertEqual(base_rate.par_rate(ladder), Decimal("7.500"))

    def test_a_rung_above_par_can_win(self):
        """Negative control: nearest, not highest-below-par.

        Every real rung either side of par is priced so the winner happens to
        sit below 100; a rule that just took the last sub-100 rung would pass
        on both live sheets and still be wrong. This ladder inverts it.
        """
        ladder = (
            (Decimal("7.000"), Decimal("99.100")),
            (Decimal("7.125"), Decimal("100.050")),
        )
        self.assertEqual(base_rate.par_rate(ladder), Decimal("7.125"))

    def test_a_tie_resolves_to_the_higher_rate(self):
        """Quote high rather than low when the ladder is genuinely ambiguous."""
        ladder = (
            (Decimal("7.000"), Decimal("99.500")),
            (Decimal("7.125"), Decimal("100.500")),
        )
        self.assertEqual(base_rate.par_rate(ladder), Decimal("7.125"))

    def test_an_empty_ladder_has_no_par_rate(self):
        self.assertIsNone(base_rate.par_rate(()))


class LiveSheetTests(SimpleTestCase):
    """The two sheets Salvador sent, and the answer he confirmed.

    Salvador named 7.5 and 7.25 and attached a screenshot of each sheet with
    that row highlighted, so these two assertions are pinned to a human's
    stated answer, not to our own reading of the PDF.
    """

    def test_homexpress_pars_at_seven_and_a_half(self):
        sheet = base_rate.sheet("HomeXpress Mortgage")
        self.assertEqual(base_rate.par_rate(sheet["ladder"]), Decimal("7.500"))

    def test_loanstream_pars_at_seven_and_a_quarter(self):
        sheet = base_rate.sheet("LoanStream Mortgage")
        self.assertEqual(base_rate.par_rate(sheet["ladder"]), Decimal("7.250"))

    def test_the_blended_rate_is_the_mean_of_the_two(self):
        self.assertEqual(base_rate.blended_base_rate(), Decimal("7.375"))

    def test_every_ladder_brackets_par(self):
        """A ladder entirely one side of 100 would make `nearest` meaningless.

        It would still return a number, and that number would look perfectly
        reasonable on the page, which is why this is asserted rather than
        assumed.
        """
        for sheet in base_rate.SHEETS:
            prices = [price for _rate, price in sheet["ladder"]]
            self.assertLess(min(prices), Decimal("100"), sheet["lender"])
            self.assertGreater(max(prices), Decimal("100"), sheet["lender"])


class ProvenanceTests(SimpleTestCase):
    """The number is worthless on screen without its date and its source."""

    def test_context_carries_the_rate_and_both_lenders(self):
        ctx = base_rate.base_rate_context()
        self.assertEqual(ctx["rate"], Decimal("7.375"))
        self.assertEqual(
            [s["lender"] for s in ctx["sheets"]],
            ["HomeXpress Mortgage", "LoanStream Mortgage"],
        )

    def test_context_carries_the_sheet_date(self):
        self.assertEqual(base_rate.base_rate_context()["as_of"], date(2026, 9, 28))

    def test_each_sheet_states_its_own_par_rate(self):
        by_lender = {s["lender"]: s for s in base_rate.base_rate_context()["sheets"]}
        self.assertEqual(by_lender["HomeXpress Mortgage"]["par_rate"], Decimal("7.500"))
        self.assertEqual(by_lender["LoanStream Mortgage"]["par_rate"], Decimal("7.250"))

    def test_the_product_is_named_so_nobody_applies_it_to_a_refi(self):
        self.assertIn("DSCR", base_rate.base_rate_context()["product"])


class PersonPageTests(SimpleTestCase):
    """The investor profile -- where a rep is standing when the question
    "what do I quote this person?" actually arises."""

    def _context(self):
        detail = source._fixture_detail(PERSON_ID, "trial key rejected")
        detail["person_id"] = PERSON_ID
        detail["error"] = None
        detail["base_rate"] = base_rate.base_rate_context()
        return detail

    def test_the_rate_reaches_the_page(self):
        html = render_to_string("elementix_person.html", self._context())
        self.assertIn("7.375%", html)

    def test_the_sheet_date_travels_with_it(self):
        html = render_to_string("elementix_person.html", self._context())
        self.assertIn("Sep 28, 2026", html)

    def test_both_lenders_are_named_with_their_own_rate(self):
        html = render_to_string("elementix_person.html", self._context())
        self.assertIn("HomeXpress Mortgage", html)
        self.assertIn("LoanStream Mortgage", html)
        self.assertIn("7.500%", html)
        self.assertIn("7.250%", html)

    def test_it_is_labelled_indicative_and_not_a_quote(self):
        """The one thing that stops this becoming a promise to a borrower."""
        html = render_to_string("elementix_person.html", self._context())
        self.assertIn("Indicative", html)
        self.assertIn("not a quote", html)

    def test_it_says_which_product_it_prices(self):
        html = render_to_string("elementix_person.html", self._context())
        self.assertIn("DSCR / business purpose", html)

    def test_it_is_not_dressed_up_as_a_vendor_statistic(self):
        """Negative control, and the whole point of the placement.

        Every number in `elx-stats` is something Elementix told us. This one is
        ours, off our lenders' sheets, and the feed carries no rate at all. Put
        it in that row and a rep reads it as a fact about this investor.
        """
        html = render_to_string("elementix_person.html", self._context())
        # Match on the class PREFIX: the rate card is `elx-card elx-rate`, so
        # splitting on the exact string `class="elx-card"` would skip past it
        # to the next card and the slice would swallow the thing under test.
        stats = html.split('class="elx-stats"', 1)[1].split('class="elx-card', 1)[0]
        self.assertIn("Current exposure", stats)  # we sliced the right region
        self.assertNotIn("7.375", stats)

    def test_a_page_built_without_the_rate_still_renders(self):
        """Django swallows a missing template variable, so the failure mode
        here is a silently rate-less page rather than an error. Pinned so a
        view that forgets the key is caught by a test, not by a rep."""
        context = self._context()
        del context["base_rate"]
        html = render_to_string("elementix_person.html", context)
        self.assertNotIn("Indicative", html)
        self.assertIn("Marcus Delgado", html)


class ClientRecordPageTests(SimpleTestCase):
    """The page a promoted investor lands on. It already carries the standing
    line that the feed has no value, rent or ratio -- the base rate has to sit
    beside that without contradicting it."""

    def _context(self):
        return {
            # user_id is needed for the navbar's {% url 'user_detail' %}; a
            # plain dict keeps this a SimpleTestCase with no database.
            "client": {
                "user_id": 1,
                "first_name": "Marcus",
                "last_name": "Delgado",
            },
            "prospect": {"state": "TX", "created_by": "zaur"},
            "error": None,
            "candidates": [],
            "candidates_remainder": 0,
            "loans": [],
            "properties": [],
            "distress": [],
            "source": None,
            "base_rate": base_rate.base_rate_context(),
        }

    def test_the_rate_reaches_the_page(self):
        html = render_to_string("elementix_client_record.html", self._context())
        self.assertIn("7.375%", html)

    def test_the_no_ratio_line_survives_beside_it(self):
        """Both statements are true and both must stand: we can price the
        money, and we still cannot compute this borrower's DSCR."""
        html = render_to_string("elementix_client_record.html", self._context())
        self.assertIn("value, rent and a ratio", html)
        self.assertIn("Indicative", html)
