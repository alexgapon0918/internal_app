"""The provenance dot must sit on a rail, and must never move its number.

EXSTNGIMPL-315. These tests read the template SOURCE rather than rendering
it: a source-level check needs no database, no fixtures and none of the
managed=False tables that make a rendered user_detail expensive to set up.

Two rules, in priority order:

1. A dot must never change where its number sits. Whether we track a field is
   our business; a rep must not be able to read it off the position of the
   digits. TestTheDotLane owns this one.
2. Where dots stack vertically in a column, they should share a rail --
   without being stranded away from their numbers to get there.

Rule 2 was the whole of the first two passes, and both shipped a violation of
rule 1 because nothing here compared a TRACKED figure against an UNTRACKED one
in the same column. That is the hole to keep closed.

The geometry behind these assertions is verified in a browser, not here.
Source checks cannot see a wrapped dot or a 13px zigzag; three passes of this
ticket say render it and look at it, in WebKit and Gecko as well as Blink.

docs/superpowers/specs/2026-08-21-provenance-dot-alignment-design.md
"""

import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

from sales_app import provenance

TEMPLATE = Path(settings.BASE_DIR) / "templates" / "user_detail.html"

# A dot is either a tracked field's (provenance.<field>) or the DSCR record's
# constant ESTIMATED dot (EXSTNGIMPL-303), which the view hands over by name
# because the template's `provenance` is a {field: dot} map. Both are counted:
# the census exists so that no new dot lands without a rail decision.
DOT_INCLUDE = re.compile(
    r'\{%\s*include\s+"_provenance_dot\.html"\s+with\s+'
    r"dot=(?:provenance\.(\w+)|(dscr_record_dot))\s*%\}"
)
DSCR = "dscr_record_dot"
FIGURE_CLASS = re.compile(r'class="(prov-figure[^"]*)"')

# Figure classes, spelled exactly as they must appear in the template.
#
# FIG is the bare figure: no reserved width of its own. It is what the debt
# table uses (the right-aligned cell IS the rail) and what the overview cards
# use (they have no rail -- see TestOverviewCardsHaveNoRail).
#
# There are no slots any more. --card went in the third pass and --wide in the
# fourth: a fixed-width slot can only push a value RIGHT of the edge its label
# starts on, and that edge is the one being aligned to.
FIG = "prov-figure"
BAL = FIG  # Balance column
PAY = FIG  # Payments column

# Every dot on the page, in document order. A dot is railed only where two or
# more dots stack vertically in the same column and share a format; the None
# entries each have a reason recorded in the spec.
EXPECTED = [
    ("spouseName", None),
    ("estimatedAnnualSalary", None),
    ("lender", None),
    ("homeMarketValue", FIG),
    ("propertyTaxes", FIG),
    ("homeownersInsuranceAnnual", FIG),
    ("mortgageCurrentRate", FIG),
    # EXSTNGIMPL-303: Portfolio Value, DSCR clients only. Same property-card
    # column as the four figures above, so the same gutter.
    (DSCR, FIG),
    ("installmentDebtWoStudentDebt", BAL),
    ("revolvingDebt", BAL),
    ("revolvingDebtMonthlyPayment", PAY),
    ("studentLoanBalance", BAL),
    ("studentLoanPayment", PAY),
    # EXSTNGIMPL-303: the Primary / Investment / Total (properties) rows a
    # portfolio client gets in place of the four engine rows below. Balance
    # and Payments cells, so the same rails as every other debt row.
    (DSCR, BAL),
    (DSCR, PAY),
    (DSCR, BAL),
    (DSCR, PAY),
    (DSCR, BAL),
    (DSCR, PAY),
    ("primaryMortgageBalance", BAL),
    ("primaryMortgagePayment", PAY),
    # The investmentMortgage* pair was removed with the phantom Investment
    # Mortgage row in EXSTNGIMPL-313.
    ("mortgageOverallBalance", BAL),
    ("mortgageMonthlyPayment", PAY),
    ("helocSecondMortgageBalance", BAL),
    ("helocSecondMortgageMonthlyPayment", PAY),
    ("totalMonthlyPayment", PAY),
    ("totalMonthlyPayment", FIG),
    ("currentBlendedRate", None),
    ("currentYearlyTaxBenefit", FIG),
    ("newTotalMonthlyPayment", FIG),
    ("leftoverPayment", None),
    ("effectiveRateWithGoodLoan", None),
    ("potentialTaxBenefitsStartingFirstYear", FIG),
    ("paymentReduction", FIG),
    ("savingsInvestedSNP15y", None),
    ("savingsInvestedSNP20y", None),
    ("savingsInvestedSNP30y", None),
    ("mortgageHighestBalance", None),
    ("mortgageCurrentRate", None),
    ("lender", None),
    ("originalLoanDate", None),
]


def source():
    return TEMPLATE.read_text(encoding="utf-8")


def dot_sites():
    """(field, slot_class_or_None, line_prefix) for each dot, in document order.

    line_prefix is the markup between the start of the dot's line and the
    include tag -- i.e. the figure the dot annotates.
    """
    text = source()
    sites = []
    for match in DOT_INCLUDE.finditer(text):
        line_start = text.rfind("\n", 0, match.start()) + 1
        prefix = text[line_start : match.start()]
        classes = FIGURE_CLASS.findall(prefix)
        sites.append(
            (match.group(1) or match.group(2), classes[-1] if classes else None, prefix)
        )
    return sites


def slot_of(field, occurrence=0):
    """The slot class on the nth dot for `field`, or None if it has no slot."""
    hits = [s for s in dot_sites() if s[0] == field]
    if len(hits) <= occurrence:
        raise AssertionError(
            f"{field!r} occurrence {occurrence} not found; "
            f"{len(hits)} occurrence(s) in the template"
        )
    return hits[occurrence][1]


class TestDotCensus(SimpleTestCase):
    """The set of dots on the page is what the plan assumed it was."""

    def test_every_dot_is_accounted_for(self):
        found = [(field, slot) for field, slot, _ in dot_sites()]
        self.assertEqual(
            len(found),
            len(EXPECTED),
            "A provenance dot was added or removed. Decide whether the new "
            "figure stacks vertically with others in its column: if it does it "
            "needs a slot, if it does not it must be listed with None and the "
            "reason recorded in the spec.",
        )

    def test_the_dots_appear_in_the_expected_order(self):
        self.assertEqual(
            [field for field, _, _ in dot_sites()],
            [field for field, _ in EXPECTED],
        )


class TestSlotCss(SimpleTestCase):
    """No slots survive, the columns left-align, and the nowrap rule holds."""

    def test_no_slot_class_survives(self):
        """Both width slots are deleted, not merely unused.

        A slot can only push a value to the RIGHT of the edge its label
        starts on, which is the opposite of the alignment this page wants.
        Leaving a dead slot class in the stylesheet invites someone to reach
        for it again -- which is how the overview cards ended up indented
        away from their labels in the first place.
        """
        css = source()
        self.assertNotIn("prov-figure--card", css)
        self.assertNotIn("prov-figure--wide", css)
        self.assertNotIn("min-width: 10.75ch", css)

    def test_the_figure_reserves_no_width_of_its_own(self):
        """.prov-figure is a marker, not a box.

        It stays an inline-block so the nowrap rule still has an atomic
        inline to hold, but it must not declare a width or an alignment: the
        cell owns the edge now, and a figure that reserves space would move
        its number off that edge.
        """
        css = source()
        start = css.index(".prov-figure {")
        rule = css[start : css.index("}", start)]
        self.assertIn("display: inline-block;", rule)
        self.assertNotIn("text-align", rule)
        self.assertNotIn("min-width", rule)

    def test_the_debt_table_columns_are_left_aligned(self):
        """The edge the eye scans is where the numbers START.

        Right-aligning gave the digits no common left edge -- measured 46.7px
        of spread down the Balance column on a real client, which is what
        Zaur drew a line through.
        """
        css = source()
        start = css.index(".finance-table td:nth-child(2),")
        rule = css[start : css.index("}", start)]
        self.assertIn(".finance-table td:nth-child(3)", rule)
        self.assertIn("text-align: left;", rule)

    def test_the_slot_is_an_inline_block(self):
        """Scoped to the .prov-figure rule body, deliberately.

        An unscoped assertIn("display: inline-block", css) passes with or
        without this change -- .prov-dot has declared it since the original
        ticket -- so it would guard nothing.
        """
        css = source()
        self.assertIn(".prov-figure {", css)
        start = css.index(".prov-figure {")
        rule_body = css[start : css.index("}", start)]
        self.assertIn("display: inline-block;", rule_body)

    def test_nowrap_covers_both_railed_table_columns(self):
        """Scoped to the nowrap rule body: the selectors and the declaration
        must belong to the SAME rule, not merely both exist in the file.

        Anchored on .interest-payment-table because .finance-table's columns
        now appear in TWO rules -- this one and the right-align rule -- and
        anchoring on the first match would read the wrong one.
        """
        css = source()
        start = css.index(".interest-payment-table td")
        rule_start = css.rindex(".finance-table td:nth-child(2)", 0, start)
        rule = css[rule_start : css.index("}", start)]
        for selector in (
            ".finance-table td:nth-child(2)",
            ".finance-table td:nth-child(3)",
            ".interest-payment-table td",
            ".prov-line",
        ):
            self.assertIn(selector, rule)
        self.assertIn("white-space: nowrap;", rule)

    def test_every_balance_figure_sits_in_the_base_slot(self):
        for field in (
            "installmentDebtWoStudentDebt",
            "revolvingDebt",
            "studentLoanBalance",
            "primaryMortgageBalance",
            "mortgageOverallBalance",
            "helocSecondMortgageBalance",
        ):
            self.assertEqual(slot_of(field), BAL, f"{field} is off the rail")


class TestTheDotLane(SimpleTestCase):
    """A dot must never move the number it annotates.

    This is the invariant both earlier passes broke and no test caught. The
    dot used to be laid out INSIDE the right-aligned cell, so a figure with
    provenance ended 13px (6px gap + 7px disc) to the left of one without,
    and the digits zigzagged between two edges down the column wherever a row
    was untracked. Measured identical in WebKit, Blink and Gecko at 1440px --
    it was never a Safari bug, whoever happened to report it.

    The old suite asserted only that TRACKED figures shared a rail. It never
    compared a tracked figure with an untracked one, which is precisely where
    the defect lived. These tests close that hole at the source level; the
    geometry behind them was verified in all three engines at 1000-1920px
    with every railed figure driven to its widest realistic value AND to its
    narrowest.
    """

    def declaration(self, selector, prop):
        """The value of `prop` inside the rule that starts at `selector`."""
        css = source()
        start = css.index(selector)
        rule = css[start : css.index("}", start)]
        match = re.search(rf"\b{prop}:\s*([^;]+);", rule)
        self.assertIsNotNone(match, f"{selector} declares no {prop}")
        return match.group(1).strip()

    def dot_lane_width(self):
        """The space a dot occupies after its number: its gap plus its disc."""
        gap = self.declaration(".prov-dot {", "margin-left")
        disc = self.declaration(".prov-dot {", "width")
        return int(gap.removesuffix("px")) + int(disc.removesuffix("px"))

    def test_the_railed_columns_reserve_the_gutter_whether_or_not_a_dot_is_there(self):
        """Reserved by padding, which every cell has -- dotted or not.

        Asserted against .prov-dot's own declared size rather than a repeated
        literal, so retuning the disc or the gap cannot silently leave the
        gutter the wrong width.
        """
        reserved = self.declaration(".finance-table td:nth-child(2),", "padding-left")
        self.assertEqual(
            reserved,
            f"{12 + self.dot_lane_width()}px",
            "The gutter must be the cell's 12px padding plus the dot's own "
            "width, or a figure with provenance will not start where one "
            "without it starts.",
        )

    def test_the_gutter_is_paid_for_out_of_the_unused_right_padding(self):
        """Left-aligned columns need no trailing padding.

        Moving the 25px from one side to the other rather than adding it is
        what keeps the table's width, height and label wrapping identical --
        and keeps the 9.25ch decision's no-new-scrollbar constraint intact.
        """
        self.assertEqual(
            self.declaration(".finance-table td:nth-child(2),", "padding-right"), "0"
        )

    def test_the_dot_is_out_of_flow_in_the_railed_columns(self):
        """In flow, the dot pushes the digits sideways. Out of flow, it cannot.

        This single declaration is what makes tracked and untracked figures
        share a left edge.
        """
        rule = ".finance-table td:nth-child(2) .prov-dot,"
        self.assertIn(".finance-table td:nth-child(3) .prov-dot", source())
        self.assertEqual(self.declaration(rule, "position"), "absolute")
        self.assertEqual(self.declaration(rule, "margin-left"), "0")

    def test_the_dot_sits_at_the_near_end_of_the_gutter(self):
        """Beyond the cell's original 12px of padding, 6px before the digits.

        The dot is on the SAME side as the alignment edge, which is the only
        arrangement where the numbers can share a left edge, the dots can
        rail, AND the dot stays beside its number. Left-aligning with a
        trailing dot gives up the second (measured: 46px of dot travel).
        """
        rule = ".finance-table td:nth-child(2) .prov-dot,"
        self.assertEqual(self.declaration(rule, "left"), "12px")

    def test_the_property_card_gutters_every_value_not_just_the_figures(self):
        """Text rows share the edge with the money rows, or nothing aligns.

        Address, city, lender and purchase date carry no dot, but they sit in
        the same column. If only the dotted paragraphs were indented, the
        money would sit 13px right of the address above it -- which is the
        misalignment being fixed, just smaller.
        """
        gutter = self.declaration(".mortgage-details .col-md-8 > p {", "padding-left")
        self.assertEqual(gutter, f"{self.dot_lane_width()}px")
        dot_rule = ".mortgage-details .col-md-8 > p .prov-dot {"
        self.assertEqual(self.declaration(dot_rule, "position"), "absolute")
        self.assertEqual(self.declaration(dot_rule, "left"), "0")


class TestPaymentsColumnRail(SimpleTestCase):
    """The Payments column rails on its own cell edge, like Balance.

    Neither column carries a slot. The fixed ch widths this class used to
    assert (9.25ch Balance, 8.25ch Payments) were deleted in the second pass
    and must not come back: a slot cannot be sized from a character count in
    a font with no tabular figures.
    """

    def test_every_payment_figure_sits_in_the_narrow_slot(self):
        for field in (
            "revolvingDebtMonthlyPayment",
            "studentLoanPayment",
            "primaryMortgagePayment",
            "mortgageMonthlyPayment",
            "helocSecondMortgageMonthlyPayment",
        ):
            self.assertEqual(slot_of(field), PAY, f"{field} is off the rail")

    def test_the_totals_row_payment_shares_the_payments_rail(self):
        # totalMonthlyPayment appears twice on the page; occurrence 0 is the
        # debt table's "Total With Mortgage" row, occurrence 1 is an overview
        # card and is handled in TestOverviewCardRails.
        self.assertEqual(slot_of("totalMonthlyPayment", 0), PAY)


class TestPropertyRowRail(SimpleTestCase):
    """The property card's figures carry no slot -- the column gutters them."""

    def test_every_property_figure_sits_in_the_bare_figure(self):
        for field in (
            "homeMarketValue",
            "propertyTaxes",
            "homeownersInsuranceAnnual",
        ):
            self.assertEqual(
                slot_of(field),
                FIG,
                f"{field} is slotted again, so it no longer starts on the "
                f"same edge as the address above it",
            )

    def test_the_rate_joins_the_money_rail_beside_it(self):
        # Constant-width, so it never danced -- but it stacks with the three
        # money figures above it, and one rail beats a rail plus an outlier.
        self.assertEqual(slot_of("mortgageCurrentRate", 0), FIG)

    def test_the_second_cards_rate_is_left_alone(self):
        # Occurrence 1 is in the mortgage-detail card, where the only other
        # dots are a lender name and a date. Nothing to align to.
        self.assertIsNone(slot_of("mortgageCurrentRate", 1))


class TestOverviewCardsHaveNoRail(SimpleTestCase):
    """A card's value belongs under its label, not on a rail.

    These cards put the label ABOVE the value in a container far wider than
    either, so a slot could only push the value to the right of where its
    label starts. It did: measured at 1440px, the five slotted values sat
    33px, 34.6px, 49.2px, 51.1px and 66.7px in from their labels while the
    seven untracked values beside them -- '19 Years', '3.13%', '$11,173.95' --
    sat flush at 0px. Four cards in one row, four different left edges, and
    which one a value got depended on whether we happen to track that field.

    Dropping the slot puts every value at 0px. The cost is that two dots in
    the same card column can now differ by a few px, which nobody can see
    across that much vertical distance; the benefit is that the row of cards
    reads as a row again.
    """

    def test_no_card_figure_carries_a_slot(self):
        for field in (
            "currentYearlyTaxBenefit",
            "newTotalMonthlyPayment",
            "potentialTaxBenefitsStartingFirstYear",
            "paymentReduction",
        ):
            self.assertEqual(
                slot_of(field),
                FIG,
                f"{field} is slotted again, so it no longer starts where its "
                f"label starts",
            )
        # occurrence 1 is the overview card; occurrence 0 is the debt table
        self.assertEqual(slot_of("totalMonthlyPayment", 1), FIG)

    def test_the_rate_cards_are_still_left_alone(self):
        # Column 4's two rates never had a slot, and were the only card values
        # that already lined up with their labels.
        self.assertIsNone(slot_of("currentBlendedRate"))
        self.assertIsNone(slot_of("effectiveRateWithGoodLoan"))


class TestDeliberateExclusions(SimpleTestCase):
    """Thirteen dots are deliberately left trailing. Each has a reason."""

    def test_free_text_figures_have_no_rail(self):
        # A lender name, a spouse name and a date have no common width.
        self.assertIsNone(slot_of("spouseName"))
        self.assertIsNone(slot_of("lender", 0))
        self.assertIsNone(slot_of("lender", 1))
        self.assertIsNone(slot_of("originalLoanDate"))

    def test_lone_figures_have_nothing_to_align_with(self):
        # estimatedAnnualSalary is the only dotted figure in its block;
        # mortgageHighestBalance the only dotted MONEY figure in its card.
        self.assertIsNone(slot_of("estimatedAnnualSalary"))
        self.assertIsNone(slot_of("mortgageHighestBalance"))

    def test_the_leftover_payment_sentence_is_not_torn_open(self):
        # Renders mid-sentence: "+ $1,234.00 * leftover debt (LTV limited)".
        self.assertIsNone(slot_of("leftoverPayment"))

    def test_the_snp_projections_cannot_dance(self):
        # Three <td>s in ONE row. Dancing is a vertical-scanning problem.
        for field in (
            "savingsInvestedSNP15y",
            "savingsInvestedSNP20y",
            "savingsInvestedSNP30y",
        ):
            self.assertIsNone(slot_of(field), f"{field} does not need a rail")


class TestNothingSlottedCanWrap(SimpleTestCase):
    """A slotted figure outside the debt table must carry prov-line.

    The nth-child rule covers the two table columns. Everything else relies on
    prov-line, and without it the dot drops to a line of its own.
    """

    def test_every_slotted_paragraph_is_marked(self):
        checked = 0
        for field, slot, prefix in dot_sites():
            if slot is None or "<td" in prefix:
                continue
            checked += 1
            self.assertIn(
                "prov-line",
                prefix,
                f"{field} has a slot but its <p> is missing prov-line, so the "
                f"dot can wrap onto its own line",
            )
        self.assertEqual(
            checked,
            10,
            "Expected 10 slotted figures outside the debt table. A different "
            "count means either a new one was added, or -- worse -- the "
            "FIGURE_CLASS regex stopped matching and this test silently "
            "stopped asserting anything.",
        )

    def test_no_slot_hides_in_a_table_the_nowrap_rule_does_not_cover(self):
        """The <td> exemption above is only valid for a table nowrap covers.

        Both tables on this page are now covered (.finance-table's 2nd and 3rd
        columns, and every .interest-payment-table cell), so the exemption is
        currently sound. It stops being sound the moment a dotted figure is
        slotted inside some THIRD table -- this test is what catches that.
        """
        text = source()
        # Each dot at its own position: the DSCR dot is one name at seven
        # sites, so looking a name up by text would only ever check the first.
        positions = [m.start() for m in DOT_INCLUDE.finditer(text)]
        for (field, slot, _), index in zip(dot_sites(), positions, strict=True):
            if slot is None:
                continue
            table_open = text.rfind("<table", 0, index)
            table_close = text.rfind("</table>", 0, index)
            if table_open == -1 or table_open < table_close:
                continue  # not inside a table at all
            opening_tag = text[table_open : text.index(">", table_open)]
            self.assertIn(
                "finance-table",
                opening_tag,
                f"{field} is slotted inside a table that the nowrap rule does "
                f"not cover; its dot can wrap onto its own line",
            )


class TestExpectedTableIsTheTruth(SimpleTestCase):
    """One assertion covering all 36 sites at once.

    The per-context tests above read better when one fails; this one catches a
    site that no per-context test happens to name. It lives here rather than in
    Task 1 because it cannot pass until every context has been wrapped.
    """

    def test_every_site_matches_the_expected_table(self):
        self.assertEqual([(field, slot) for field, slot, _ in dot_sites()], EXPECTED)


class TestWordJoinerSurvives(SimpleTestCase):
    """The joiner still protects the 13 unslotted sites."""

    def test_the_partial_still_emits_the_word_joiner(self):
        partial = (
            Path(settings.BASE_DIR) / "templates" / "_provenance_dot.html"
        ).read_text(encoding="utf-8")
        self.assertIn("&#8288;", partial)

    def test_the_partial_points_at_the_nowrap_rule(self):
        partial = (
            Path(settings.BASE_DIR) / "templates" / "_provenance_dot.html"
        ).read_text(encoding="utf-8")
        self.assertIn("white-space: nowrap", partial)


class TheTotalPaymentDotCoversWhatItIsBuiltFromTests(SimpleTestCase):
    """EXSTNGIMPL-377 review: "does the provenance dot still describe the right
    source for the new meaning?"

    It did not. newTotalPaymentGoodLoan was the new loan's own payment -- rate
    on balance -- and 377 made it that PLUS the debt the loan could not
    absorb. Its COMPUTED_FROM entry still named only the first two, so the dot
    could report the total as Sourced while half of it rested on an Estimated
    input. That is the one thing the dot exists to prevent.

    No dot moves today: all four inputs are FILE by default and
    mortgageCurrentRate is the only field with recorded exceptions (8,043
    clients from the "-1" rate repair), and it was already listed. These pin
    the relationship for the day an exception is written against one of the
    others.
    """

    FINANCIAL = {
        "mortgageCurrentRate": 6.5,
        "mortgageOverallBalance": 300_000,
        "mortgageMonthlyPayment": 1_800,
        "installmentTotalMonthlyPayment": 450,
    }
    CALCULATED = {
        "newTotalPaymentGoodLoan": 2_500,
        "newMortgagePaymentGoodLoan": 2_000,
        "leftoverPayment": 500,
    }

    def _dot(self, field, exceptions):
        found = provenance.resolve(field, self.FINANCIAL, exceptions, self.CALCULATED)
        return found.key if found else None

    def test_the_total_is_sourced_when_every_input_is(self):
        self.assertEqual(self._dot("newTotalPaymentGoodLoan", {}), "file")

    def test_an_estimated_leftover_input_downgrades_the_total(self):
        """The half 377 added. Before this the dot ignored these entirely."""
        for field in ("mortgageMonthlyPayment", "installmentTotalMonthlyPayment"):
            with self.subTest(input=field):
                self.assertEqual(
                    self._dot("newTotalPaymentGoodLoan", {field: provenance.ESTIMATED}),
                    "estimated",
                )

    def test_an_estimated_rate_still_downgrades_it(self):
        """The half that already worked, kept honest."""
        self.assertEqual(
            self._dot(
                "newTotalPaymentGoodLoan",
                {"mortgageCurrentRate": provenance.ESTIMATED},
            ),
            "estimated",
        )

    def test_the_mortgage_only_figure_ignores_the_leftover_inputs(self):
        """It carries the meaning the total used to have, so it must NOT
        inherit the wider sources -- otherwise splitting the two bought
        nothing."""
        self.assertEqual(
            self._dot(
                "newMortgagePaymentGoodLoan",
                {"installmentTotalMonthlyPayment": provenance.ESTIMATED},
            ),
            "file",
        )
