"""EXSTNGIMPL-401 -- the second letter's page-3 headline, per VA client.

The selection decides which sentence a client reads about their own finances,
so most of what is tested here is what we refuse to say: a variant whose
figure is missing, a pain point we have no words for, a client never scored.

The seven variant names are asserted against the engine's own rules file
rather than against a copy of it. A typo in a pain point name would silently
disable a variant -- the client would simply read the fallback, and nothing
would fail -- which is the one bug in this module that no behavioural test
would catch.
"""

import html as html_module
import json
import re
import zipfile
from pathlib import Path

from django.template.loader import render_to_string
from django.test import SimpleTestCase, override_settings

from sales_app import figures, letter_variants as lv

# The vendored engine wheel (whatever version requirements-internal.txt pins)
# and its default rules, so an engine bump does not break this test.
WHEEL = next(
    (Path(__file__).resolve().parents[2] / "vendor").glob("goodloan_painpoints-*.whl")
)


def _default_rules_path():
    with zipfile.ZipFile(WHEEL) as z:
        src = z.read("painpoints/rules.py").decode()
    version = re.search(r'^DEFAULT_VERSION = "([^"]+)"', src, re.M).group(1)
    return f"painpoints/rules/{version}/rules.json"


def _rules():
    with zipfile.ZipFile(WHEEL) as z:
        return json.loads(z.read(_default_rules_path()))


def _impact(*names):
    """pain_point_impact() output, trimmed to what the selector reads."""
    return [{"rank": i, "key": n} for i, n in enumerate(names, start=1)]


FULL = {
    "ageWhenCurrentDebtPaid": 74,
    "totalMonthlySavingsWithTaxes": 2240.0,
    "totalMonthlyPayment": 4100.0,
    "openAccountsCount": 11,
    "debtToIncome": 52.0,
}


class TheVariantNamesMatchTheEngineTests(SimpleTestCase):
    """The bug no behaviour test would catch: a misspelled pain point simply
    never matches, and every client quietly reads the fallback."""

    def test_every_variant_names_a_real_pain_point(self):
        engine = set(_rules()["pain_points"])
        for variant in lv.VARIANTS:
            with self.subTest(variant=variant.slug):
                self.assertIn(variant.pain_point, engine)

    def test_the_fallback_is_a_variant(self):
        self.assertIn(lv.FALLBACK, lv.VARIANT_BY_SLUG)

    def test_slugs_and_pain_points_are_unique(self):
        self.assertEqual(len({v.slug for v in lv.VARIANTS}), len(lv.VARIANTS))
        self.assertEqual(len({v.pain_point for v in lv.VARIANTS}), len(lv.VARIANTS))

    def test_term_reduction_is_absent_on_purpose(self):
        """The ticket's variant 8. There is no Term Reduction pain point --
        it is a plan -- so nothing can ever select it. Pinned so that adding
        it back without an engine change fails here rather than shipping a
        headline no client can receive."""
        engine = set(_rules()["pain_points"])
        self.assertNotIn("Term Reduction Opportunity", engine)
        self.assertNotIn("term_reduction", lv.VARIANT_BY_SLUG)

    def test_the_unmapped_pain_points_are_the_six_we_expect(self):
        """Not a rule, a tripwire. If the engine gains a pain point we have
        no headline for, this fails and someone decides what to say."""
        engine = set(_rules()["pain_points"])
        unmapped = engine - {v.pain_point for v in lv.VARIANTS}
        self.assertEqual(
            unmapped,
            {
                "Frequent Refinancer",
                "Location",
                "Scared To Refinance",
                "Student Loan Debt",
                "Tax Not Optimized",
                "Very Low FICO Score",
            },
        )


class SelectingTheHeadlineTests(SimpleTestCase):
    def test_impact_1_decides_it(self):
        self.assertEqual(
            lv.variant_for(_impact("High Utilization"), FULL), "high_utilization"
        )

    def test_each_mapped_pain_point_reaches_its_own_variant(self):
        for variant in lv.VARIANTS:
            with self.subTest(pain_point=variant.pain_point):
                self.assertEqual(
                    lv.variant_for(_impact(variant.pain_point), FULL), variant.slug
                )

    def test_a_client_with_no_ranking_gets_the_fallback(self):
        """Never scored, or painpoint_profiles unavailable. Both arrive here
        as an empty list, and page 3 still needs a headline."""
        for empty in ([], None, ()):
            with self.subTest(impact=empty):
                self.assertEqual(lv.variant_for(empty, FULL), lv.FALLBACK)

    def test_a_pain_point_we_have_no_words_for_falls_through(self):
        """Six of the engine's thirteen have no variant. The client's NEXT
        ranked pain point is still a truer headline than the generic one, so
        selection keeps going rather than giving up at rank 1."""
        self.assertEqual(
            lv.variant_for(_impact("Location", "High Utilization"), FULL),
            "high_utilization",
        )

    def test_only_unmapped_pain_points_means_the_fallback(self):
        self.assertEqual(
            lv.variant_for(_impact("Location", "Very Low FICO Score"), FULL),
            lv.FALLBACK,
        )

    def test_rank_order_is_respected(self):
        """Impact 1 wins over Impact 2 when both have variants."""
        self.assertEqual(
            lv.variant_for(_impact("Too Many Open Accounts", "High Utilization"), FULL),
            "too_many_accounts",
        )


class RefusingToPrintABadFigureTests(SimpleTestCase):
    """The AC: "A variant whose figure is missing or not positive falls back
    ... instead of printing a blank, zero or negative number." """

    def test_a_missing_figure_skips_that_variant(self):
        display = dict(FULL)
        del display["openAccountsCount"]
        self.assertEqual(
            lv.variant_for(_impact("Too Many Open Accounts"), display), lv.FALLBACK
        )

    def test_zero_is_refused_not_printed(self):
        """ "Managing 0 Due Dates Is A Job In Itself" is the sentence this
        stops."""
        display = dict(FULL, openAccountsCount=0)
        self.assertEqual(
            lv.variant_for(_impact("Too Many Open Accounts"), display), lv.FALLBACK
        )

    def test_a_negative_figure_is_refused(self):
        display = dict(FULL, debtToIncome=-12)
        self.assertEqual(
            lv.variant_for(_impact("High Payment-to-Income Ratio"), display),
            lv.FALLBACK,
        )

    def test_an_unprintable_variant_falls_THROUGH_not_straight_to_default(self):
        """The ranked-second pain point still describes this client."""
        display = dict(FULL, openAccountsCount=0)
        self.assertEqual(
            lv.variant_for(
                _impact("Too Many Open Accounts", "High Utilization"), display
            ),
            "high_utilization",
        )

    def test_a_variant_with_no_figures_is_never_blocked(self):
        """A variant that prints no number must not be stopped by an empty
        display -- only the ones that print one depend on it.

        near_retirement is excluded on purpose: it prints no figure either,
        but it carries a THRESHOLD, because its claim is about the mortgage
        while the engine ranks it on age (review of #604). Its own cases are
        in TheRetirementHeadlineMustBeTrueTests.
        """
        for slug in (
            "high_card_debt",
            "high_utilization",
            "mortgage_imbalance",
        ):
            variant = lv.VARIANT_BY_SLUG[slug]
            with self.subTest(slug=slug):
                self.assertEqual(lv.variant_for(_impact(variant.pain_point), {}), slug)

    def test_nonsense_in_the_display_does_not_raise(self):
        for bad in ("", "n/a", None, "abc"):
            with self.subTest(value=bad):
                display = dict(FULL, debtToIncome=bad)
                self.assertEqual(
                    lv.variant_for(_impact("High Payment-to-Income Ratio"), display),
                    lv.FALLBACK,
                )

    def test_a_malformed_ranking_does_not_raise(self):
        """pain_point_impact() is read from a stored JSON column, so it is
        not guaranteed to be the shape we expect."""
        for junk in ([{}], [{"key": None}], [{"nope": 1}]):
            with self.subTest(impact=junk):
                self.assertEqual(lv.variant_for(junk, FULL), lv.FALLBACK)


class TheRetirementHeadlineMustBeTrueTests(SimpleTestCase):
    """Salvador, review of #604: the engine ranks Close To Retirement on AGE
    alone, from 56. The headline is about the MORTGAGE, so the mortgage fact
    has to hold or the letter tells the client something false about them."""

    def _impact_retirement(self):
        return _impact("Close To Retirement")

    def test_a_mortgage_running_past_retirement_earns_the_headline(self):
        display = dict(FULL, ageWhenCurrentDebtPaid=74)
        self.assertEqual(
            lv.variant_for(self._impact_retirement(), display), "near_retirement"
        )

    def test_a_mortgage_that_ends_first_does_not(self):
        """58 years old, debt gone at 60: ranked for the pain point, but
        "You'll Still Be Making Mortgage Payments In Retirement" is false."""
        display = dict(FULL, ageWhenCurrentDebtPaid=60)
        self.assertEqual(
            lv.variant_for(self._impact_retirement(), display), lv.FALLBACK
        )

    def test_the_boundary_is_exclusive(self):
        """Paid off exactly at full retirement age is not "still paying"."""
        display = dict(FULL, ageWhenCurrentDebtPaid=lv.RETIREMENT_AGE)
        self.assertEqual(
            lv.variant_for(self._impact_retirement(), display), lv.FALLBACK
        )
        display = dict(FULL, ageWhenCurrentDebtPaid=lv.RETIREMENT_AGE + 1)
        self.assertEqual(
            lv.variant_for(self._impact_retirement(), display), "near_retirement"
        )

    def test_an_unknown_payoff_age_is_not_evidence(self):
        """A figure we do not hold does not make the claim true."""
        for missing in (None, "", "n/a"):
            with self.subTest(value=missing):
                display = dict(FULL, ageWhenCurrentDebtPaid=missing)
                self.assertEqual(
                    lv.variant_for(self._impact_retirement(), display), lv.FALLBACK
                )
        display = dict(FULL)
        display.pop("ageWhenCurrentDebtPaid", None)
        self.assertEqual(
            lv.variant_for(self._impact_retirement(), display), lv.FALLBACK
        )

    def test_it_falls_through_to_a_variant_that_is_true(self):
        display = dict(FULL, ageWhenCurrentDebtPaid=60)
        self.assertEqual(
            lv.variant_for(_impact("Close To Retirement", "High Utilization"), display),
            "high_utilization",
        )


class TheFiguresHelperTests(SimpleTestCase):
    def test_it_returns_what_that_variant_prints(self):
        self.assertEqual(
            lv.variant_figures("too_many_accounts", FULL), {"openAccountsCount": 11}
        )

    def test_a_variant_that_prints_nothing_returns_nothing(self):
        self.assertEqual(lv.variant_figures("high_utilization", FULL), {})

    def test_an_unknown_slug_returns_nothing(self):
        self.assertEqual(lv.variant_figures("nope", FULL), {})


def _flat(markup):
    """Rendered markup as plain text: tags out, entities decoded, runs of
    whitespace collapsed. The copy is written with &rsquo; and &mdash;, so a
    test asserting on an apostrophe must decode before it compares."""
    text = html_module.unescape(re.sub(r"<[^>]+>", " ", markup))
    # The copy uses typographic quotes (&rsquo; -> U+2019). Fold them to ASCII
    # so the expected strings below read as the copy does, not as mojibake.
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    text = text.replace("\u201c", '"').replace("\u201d", '"')
    return re.sub(r"\s+", " ", text)


class _StubRequest:
    """second_letter.html builds absolute asset URLs and one reverse()."""

    scheme = "http"

    def get_host(self):
        return "testserver"


CALCULATED = {
    "ageWhenCurrentDebtPaid": 74,
    "totalMonthlySavingsWithTaxes": 2240.0,
    "totalMonthlyPayment": 4100.0,
    "openAccountsCount": 11,
    "debtToIncome": 52.0,
}


@override_settings(SECURE_SSL_REDIRECT=False)
class ThePageTests(SimpleTestCase):
    """What the VA client actually reads on page 3.

    The unit tests above prove the selector picks a slug. They would all pass
    with the template ignoring it -- which is the mistake made on 358, where
    the panel was wired to a name that did not exist in that scope and every
    page 500'd without a single unit test noticing.
    """

    def _render(self, slug):
        html = render_to_string(
            "second_letter.html",
            {
                "calculated_data": figures.with_display(
                    {"calculatedData": dict(CALCULATED)}
                ),
                "print_copy": {"product_name": "VA Loan"},
                "is_irrrl": False,
                "is_dscr_print": False,
                "letter_variant": slug,
                "user": {"user_id": 1, "first_name": "quinn"},
                "request": _StubRequest(),
            },
        )
        return _flat(html)

    def test_each_variant_renders_its_own_headline(self):
        """One client, seven slugs, seven different opening sentences."""
        expected = {
            "high_monthly_payments": "You're Overpaying By",
            "high_card_debt": "Your Cards Cost More Than The Statements Say",
            "too_many_accounts": "Managing 11 Due Dates Is A Job In Itself",
            "high_payment_to_income": "About 52% Of Your Paycheck Is Spoken For",
            "near_retirement": "You'll Still Be Making Mortgage Payments In Retirement",
            "high_utilization": "Your Cards Are Running High",
            "mortgage_imbalance": "You Shouldn't Be Carrying This Much Outside Your Mortgage",
        }
        self.assertEqual(set(expected), set(lv.VARIANT_BY_SLUG))
        for slug, line in expected.items():
            with self.subTest(slug=slug):
                self.assertIn(line, self._render(slug))

    def test_the_name_is_titled_not_shouted(self):
        """The record holds "QUINN"; the letter says "Quinn"."""
        self.assertIn("Quinn,", self._render("high_utilization"))

    def test_each_variant_brings_its_own_subhead(self):
        """Headline and subhead are a pair -- a mismatched one would read as
        a non sequitur, and the headline test alone would not catch it."""
        pairs = {
            "high_card_debt": "We ran the interest due across all of them for a year",
            "too_many_accounts": "what 11 accounts really cost to carry",
            "high_payment_to_income": "how much of each paycheck goes to debt",
            "near_retirement": "when your debt ends on the path you're on",
            "high_utilization": "Balances this high are heavy to carry",
            "mortgage_imbalance": "Your home loan costs the least of anything you owe",
        }
        for slug, line in pairs.items():
            with self.subTest(slug=slug):
                self.assertIn(line, self._render(slug))

    def test_an_unknown_slug_renders_the_fallback(self):
        """Defence in depth: the selector cannot return this, but the letter
        must not come out headline-less if it ever did."""
        page = self._render("not_a_variant")
        self.assertIn("You're Overpaying By", page)

    def test_only_one_headline_renders(self):
        """The branches are elif, not if. Two headlines on one page is the
        failure this pins."""
        page = self._render("high_utilization")
        self.assertIn("Your Cards Are Running High", page)
        self.assertNotIn("You're Overpaying By", page)
        self.assertNotIn("Due Dates Is A Job", page)

    def test_the_overpayment_headline_keeps_its_benefit_gate(self):
        """EXSTNGIMPL-325 4b: "You're Overpaying By $-217" is the sentence
        the gate exists to stop, and it still has to hold inside variant 1."""
        html = render_to_string(
            "second_letter.html",
            {
                "calculated_data": figures.with_display(
                    {
                        "calculatedData": dict(
                            CALCULATED, totalMonthlySavingsWithTaxes=-217.0
                        )
                    }
                ),
                "print_copy": {"product_name": "VA Loan"},
                "is_irrrl": False,
                "is_dscr_print": False,
                "letter_variant": "high_monthly_payments",
                "user": {"user_id": 1, "first_name": "quinn"},
                "request": _StubRequest(),
            },
        )
        page = _flat(html)
        self.assertIn("Here's Where Your Money Goes", page)
        self.assertNotIn("You're Overpaying By", page)
        self.assertNotIn("-217", page)


class OnlyVaCashOutGetsVariantsTests(SimpleTestCase):
    """Salvador, review of #604. second_letter.html routes IRRRL and DSCR to
    their own pages, so its `else` branch looks like "VA" -- it is not. FHA,
    HELOC, Conventional, Purchase, the general cash-out and every client with
    no level at all land there too. Gating on the template's shape instead of
    the level shipped these headlines to all of them.

    The gate lives in prepare_book_context, so that is what is tested: the
    template is only ever as right as the slug it is handed.
    """

    #: level -> what it is, for the subTest label. 1 is the only one that
    #: should come back with a variant.
    LEVELS = {
        1: "VA cash-out",
        3: "FHA",
        4: "HELOC",
        6: "Conventional",
        7: "Purchase",
        8: "general cash-out",
        None: "no level on file",
    }

    def _slug_for(self, level, surface="letters"):
        """What letter_variant_for() decides for this level.

        Calls the real function. An earlier version of this test mirrored the
        condition instead, and would have passed with the gate deleted.
        """
        from unittest.mock import patch

        from sales_app.utils import pdf_utils

        context = {"calculated_data": {"display": dict(CALCULATED)}}
        with patch.object(
            pdf_utils,
            "_letter_pain_point_impact",
            return_value=_impact("High Utilization"),
        ):
            return pdf_utils.letter_variant_for(surface, level, 1, context)

    def test_only_level_1_gets_a_variant(self):
        for level, what in self.LEVELS.items():
            with self.subTest(level=level, client=what):
                slug = self._slug_for(level)
                if level == 1:
                    self.assertEqual(slug, "high_utilization")
                else:
                    self.assertIsNone(slug)

    def test_books_and_rebuttals_get_no_variant(self):
        """Letters only -- the other surfaces have their own copy."""
        for surface in ("book", "rebuttals", "one_pager"):
            with self.subTest(surface=surface):
                self.assertIsNone(self._slug_for(1, surface=surface))

    def test_a_non_va_letter_renders_the_original_headline(self):
        """With no slug in the context the template must fall through to the
        headline these clients had before this ticket -- not a blank, and not
        someone else's pain point."""
        html = render_to_string(
            "second_letter.html",
            {
                "calculated_data": figures.with_display(
                    {"calculatedData": dict(CALCULATED)}
                ),
                "print_copy": {"product_name": "FHA Loan"},
                "is_irrrl": False,
                "is_dscr_print": False,
                # no letter_variant at all, which is what an FHA client gets
                "user": {"user_id": 1, "first_name": "quinn"},
                "request": _StubRequest(),
            },
        )
        page = _flat(html)
        self.assertIn("You're Overpaying By", page)
        self.assertNotIn("Your Cards Are Running High", page)
        self.assertNotIn("Due Dates Is A Job", page)
        self.assertNotIn("Spoken For Before You See It", page)
