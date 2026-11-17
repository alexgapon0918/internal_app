"""EXSTNGIMPL-321 PR2: what the drawer, the chip bar and the table show.

The registry's third consumer. The first two (the drawer's fields and the SQL)
are covered in test_client_filters_321; this is the presentation layer:

* **Chip text.** One chip per active field, stating the real comparison --
  `FICO <= 660`, `Revolving debt >= $80,000`. A control holding a value is often
  inside a collapsed group, so the chip is its only visible trace and the only
  way to drop one field without hunting for it.
* **Revealed columns.** A filtered field becomes a column so a reader can see
  WHY each row qualified. Capped at three including the sort column, and the cap
  has to announce itself: a silent truncation reads as "covered everything".
* **The sort equivalence map.** A sort key and a drawer field can name the same
  metric in different units -- sort `highest_savings` is annual, the drawer's
  `savingsMo` is monthly. Unmapped, both claim a column and the table shows one
  number twice. Matching on labels does not work.
* **Options.** Selects that read their values from the data, so a new campaign
  appears without a code change -- Salvador's ruling on Direct mailer.
"""

from datetime import date
from decimal import Decimal

from django.test import SimpleTestCase, TestCase

from sales_app.client_filters import (
    FILTERS_BY_KEY,
    SORT_EQUIVALENCE,
    describe,
    group_summaries,
    options_for,
    revealed_columns,
)
from sales_app.models import FinancialStatus, Users


class ChipTextTests(SimpleTestCase):
    """The operator lives in the label, so the chip has to restate it."""

    def _say(self, key, value):
        return describe(FILTERS_BY_KEY[key], value)

    def test_a_two_sided_range_reads_as_a_span(self):
        self.assertEqual(
            self._say("fico", {"from": "650", "to": "720"}), "FICO 650–720"
        )

    def test_a_lower_bound_only(self):
        self.assertEqual(self._say("fico", {"from": "650", "to": None}), "FICO ≥ 650")

    def test_an_upper_bound_only(self):
        self.assertEqual(self._say("fico", {"from": None, "to": "660"}), "FICO ≤ 660")

    def test_money_is_formatted_as_money(self):
        """The label carries the unit, so the chip must not repeat '($)'."""
        self.assertEqual(
            self._say("revBal", {"from": "80000", "to": None}),
            "Revolving debt ≥ $80,000",
        )

    def test_a_percentage_keeps_its_sign(self):
        self.assertEqual(
            self._say("utilization", {"from": "40", "to": "80"}), "Utilization 40–80%"
        )

    def test_a_minimum_number_reads_as_at_least(self):
        self.assertEqual(self._say("equity", "150000"), "Available equity ≥ $150,000")

    def test_a_maximum_number_reads_as_at_most(self):
        """`cltv` is labelled 'CLTV max (%)'."""
        self.assertEqual(self._say("cltv", "70"), "CLTV ≤ 70%")

    def test_a_toggle_is_just_its_name(self):
        self.assertEqual(self._say("hasSecond", True), "Has any second lien")

    def test_chips_list_their_labels_not_their_values(self):
        self.assertEqual(
            self._say("level", ["1", "4"]), "Product level VA Cash-Out, HELOC"
        )

    def test_a_chip_names_a_level_the_drawer_no_longer_offers(self):
        """A saved view or a bookmarked URL can carry `level=7`, which the
        drawer stopped offering once the options came from the data. The chip
        must still say what the value MEANS -- a label is not a function of who
        happens to be in the book."""
        self.assertEqual(self._say("level", ["7"]), "Product level Purchase")

    def test_a_select_shows_the_option_label(self):
        self.assertEqual(
            self._say("household", "linked"), "Household Linked to a co-borrower"
        )

    def test_text_is_quoted_so_an_empty_looking_value_is_visible(self):
        self.assertEqual(self._say("city", "Marietta"), 'City "Marietta"')

    def test_a_threshold_select_says_what_it_means(self):
        self.assertEqual(self._say("pubRecs", "0"), "Collections & charge-offs None")
        self.assertEqual(
            self._say("pubRecs", "2"), "Collections & charge-offs 2 or more"
        )

    def test_every_filter_can_be_described_without_raising(self):
        """A chip that crashes takes the whole page with it."""
        samples = {
            "range": {"from": "1", "to": "2"},
            "number": "1",
            "select": "x",
            "text": "x",
            "toggle": True,
            "chips": ["1"],
        }
        for fd in FILTERS_BY_KEY.values():
            with self.subTest(key=fd.key):
                self.assertTrue(describe(fd, samples[fd.type]))


class RevealedColumnTests(SimpleTestCase):
    """Three extra columns, sort column included. Past that the phone card
    layout stops working."""

    def _active(self, *keys):
        return [(FILTERS_BY_KEY[k], "1") for k in keys]

    def test_a_filtered_field_becomes_a_column(self):
        shown, dropped = revealed_columns(self._active("fico"), sort_keys=[])
        self.assertEqual([c.key for c in shown], ["fico"])
        self.assertEqual(dropped, 0)

    def test_the_cap_is_three_without_a_sort_column(self):
        shown, dropped = revealed_columns(
            self._active("fico", "revBal", "marketValue", "curRate"), sort_keys=[]
        )
        self.assertEqual(len(shown), 3)
        self.assertEqual(dropped, 1)

    def test_a_sort_column_spends_one_of_the_three(self):
        shown, dropped = revealed_columns(
            self._active("fico", "revBal", "marketValue"),
            sort_keys=["high_non_mortgage"],
        )
        self.assertEqual(len(shown), 2)
        self.assertEqual(dropped, 1)

    def test_a_filter_the_sort_already_shows_is_not_revealed_twice(self):
        """sort `highest_savings` is the annual figure and `savingsMo` is the
        monthly one -- different units, same metric. Unmapped, the table shows
        one number twice."""
        self.assertEqual(SORT_EQUIVALENCE["highest_savings"], "savingsMo")
        shown, _dropped = revealed_columns(
            self._active("savingsMo", "fico"), sort_keys=["highest_savings"]
        )
        self.assertEqual([c.key for c in shown], ["fico"])

    def test_a_filter_with_no_column_of_its_own_is_not_revealed(self):
        """`freeze` is a toggle with nothing worth a column."""
        shown, dropped = revealed_columns(self._active("freeze"), sort_keys=[])
        self.assertEqual(shown, [])
        self.assertEqual(dropped, 0)

    def test_dropping_a_column_is_reported_so_it_can_be_announced(self):
        _shown, dropped = revealed_columns(
            self._active("fico", "revBal", "marketValue", "curRate", "taxes"),
            sort_keys=[],
        )
        self.assertEqual(dropped, 2)


class GroupSummaryTests(SimpleTestCase):
    """Each group carries its own active count, so you can see WHICH group holds
    a value without scrolling to find it."""

    def test_a_group_with_no_values_is_collapsed_and_counts_zero(self):
        summaries = {g.name: g for g in group_summaries([])}
        self.assertEqual(summaries["Credit"].active_count, 0)
        self.assertFalse(summaries["Credit"].open)

    def test_a_group_holding_a_value_is_open_and_counts_it(self):
        active = [(FILTERS_BY_KEY["fico"], "1"), (FILTERS_BY_KEY["dti"], "1")]
        summaries = {g.name: g for g in group_summaries(active)}
        self.assertEqual(summaries["Borrower"].active_count, 1)
        self.assertTrue(summaries["Borrower"].open)
        self.assertEqual(summaries["Credit"].active_count, 1)
        self.assertTrue(summaries["Credit"].open)
        self.assertEqual(summaries["FHA"].active_count, 0)

    def test_every_group_appears_in_prototype_order(self):
        from sales_app.client_filters import GROUP_ORDER

        self.assertEqual([g.name for g in group_summaries([])], GROUP_ORDER)

    def test_a_sparse_group_carries_its_coverage_onto_the_heading(self):
        summaries = {g.name: g for g in group_summaries([])}
        self.assertTrue(summaries["Soft pull & adverse"].coverage)
        self.assertFalse(summaries["Borrower"].coverage)


class OptionsTests(TestCase):
    """Selects whose values come from the data, not a hard-coded list."""

    def setUp(self):
        for uid, state, campaign, lender in (
            (9600, "CA", "CheckSnap_Jun2026", "Umc Mortgage"),
            (9601, "TX", "Pullout_May2026", "Rocket"),
            (9602, "CA", "CheckSnap_Jun2026", "Rocket"),
        ):
            Users.objects.create(
                user_id=uid,
                first_name="Opt",
                last_name=f"U{uid}",
                address="1 St",
                zip_code="92101",
                city="San Diego",
                state=state,
                email=f"opt{uid}@example.com",
                phone_number="6195550100",
            )
            FinancialStatus.objects.create(
                user_id=uid,
                created_at=date(2026, 6, 1),
                level=1,
                new_term_with_goodloan=360,
                campaign=campaign,
                lender=lender,
                home_market_value=Decimal("500000"),
            )

    def test_the_direct_mailer_options_are_the_campaigns_we_actually_store(self):
        """Salvador: replace Book / Pullout / Simple mailer with the real values,
        built from the table so a new campaign appears on its own."""
        values = [v for v, _label in options_for(FILTERS_BY_KEY["campaign"])]
        self.assertIn("CheckSnap_Jun2026", values)
        self.assertIn("Pullout_May2026", values)
        self.assertNotIn("Book", values)

    def test_options_are_deduplicated_and_sorted(self):
        values = [v for v, _l in options_for(FILTERS_BY_KEY["campaign"]) if v]
        self.assertEqual(values, sorted(set(values)))

    def test_product_level_options_read_their_labels_from_the_app(self):
        FinancialStatus.objects.filter(user_id=9602).update(level=3)
        labels = dict(options_for(FILTERS_BY_KEY["level"]))
        self.assertEqual(labels["3"], "FHA")

    def test_product_level_offers_only_the_products_clients_hold(self):
        """The fixtures hold levels 1 and 3. Purchase (7) is in the product map
        and in nobody's file, so it is not a chip -- it could only ever return
        nothing, which is what AC #3 calls a bug."""
        FinancialStatus.objects.filter(user_id=9602).update(level=3)
        values = {v for v, _l in options_for(FILTERS_BY_KEY["level"])}
        self.assertLessEqual({"1", "3"}, values)
        self.assertNotIn("7", values)
        # Not an equality: isa_test_db is shared and `financial_status` is
        # managed=False, so it carries rows no test created and no transaction
        # rolls back -- the same reason `_ids` scopes to the users under test.

    def test_a_disabled_filter_still_offers_its_options_so_it_can_be_shown_greyed(self):
        """dealStage ships visible-but-disabled; an empty control would read as
        broken rather than pending."""
        self.assertTrue(options_for(FILTERS_BY_KEY["dealStage"]))


class RevealedHeaderSortTests(SimpleTestCase):
    """ "Make any revealed column header sortable, so chips and columns are one
    system instead of two" -- within the limit that SORT_CHOICES ranks eight
    metrics, not 57."""

    def test_a_revealed_column_with_a_sort_chip_carries_its_key(self):
        shown, _ = revealed_columns([(FILTERS_BY_KEY["savingsMo"], "1")], sort_keys=[])
        self.assertEqual(shown[0].sort_key, "highest_savings")

    def test_a_revealed_column_with_no_sort_chip_carries_none(self):
        """`taxes` has no sort chip, and inventing one means ordering on an
        arbitrary annotation. The header stays plain rather than linking nowhere.
        """
        shown, _ = revealed_columns([(FILTERS_BY_KEY["taxes"], "1")], sort_keys=[])
        self.assertEqual(shown[0].sort_key, "")
