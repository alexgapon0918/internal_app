"""A loss must never be printed as a saving.

EXSTNGIMPL-325, category 4b. When the quoted terms are worse than the terms a
client already has, the benefit figures go negative and the portal printed
them as they came: "-$7.59", "-0.67 Years", inside a green success card with a
laurel wreath on each side. Reps read that as a calculation bug and raise a
ticket. The arithmetic is right; presenting a loss as a saving is the bug.

Zaur: "4b is a presentation bug, not a math bug. Where the outcome is negative
the portal should say something like 'No benefit at current rates' instead of
printing a negative dollar amount and a negative term."

Two things these tests pin down that the ticket's wording does not:

Per FIGURE, not per file. The ticket's acceptance criterion says
"negative-outcome files display a plain no-benefit state", which reads as one
banner for the whole file. Real files are mixed. User 133783 in production has
a negative payment reduction (-$233.73) and negative time savings (-9.5 years)
alongside a POSITIVE monthly saving (+$188.03) and a positive tax benefit
(+$21,088.30). A file-level banner would be false for that client in both
directions at once, so each card answers for its own figure.

Three states, not two. These cards already distinguished a figure from a
missing figure with an em dash. "We have no number" and "the number is not a
benefit" are different answers to a rep mid-call, so the neutral wording is a
third state and does not swallow the em dash.

Scope is the rep-facing portal — user_detail and the soft-pull panel — which
is what Zaur's recommendation names. 2026-10-22: the product rule now hides a
figure that is not a gain on every surface, the portal's overview cards
included; the soft-pull cards keep the neutral wording (rep-only, with the
override editor). The client-facing print and email
surfaces render these same figures and are deliberately not touched here:
"No benefit at current rates" is a sentence for a colleague, not a sentence to
mail to a borrower, and what those surfaces should do instead is a product
decision rather than a bug fix.
"""

import re
from pathlib import Path

from django.conf import settings
from django.template import Context, Template
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase

from sales_app.figures import with_display
from sales_app.templatetags.filters import benefit_state

WORDING = "No benefit at current rates"

TEMPLATES = Path(settings.BASE_DIR) / "templates"
USER_DETAIL = TEMPLATES / "user_detail.html"
SOFT_PULL_PANEL = TEMPLATES / "partials" / "soft_pull_benefits.html"

# Every figure the four benefit cards can print, and the context path each one
# is read from. Keys are the card labels as a rep sees them.
FIGURES = {
    "Time Savings": "termReductionWithSavingsAppliedToRemainingTerm",
    "Payment Reduction": "paymentReduction",
    "Tax Difference": "yearlyTaxBenefitDifference",
}
# Rate Reduction is the odd one out: it arrives as a top-level context
# variable, not under calculated_data.
RATE_KEY = "rate_difference"


def _visible_text(html):
    """What a rep actually reads. Class names carry hyphens; words do not."""
    return re.sub(r"<[^>]+>", "", html)


def _context(**overrides):
    """A calculated_data shaped like the view builds it, all figures positive.

    Overrides name a card key from FIGURES, or "rate_difference".
    """
    calculated = {
        "termReductionWithSavingsAppliedToRemainingTerm": 5.333,
        "paymentReduction": 585.23,
        "yearlyTaxBenefitDifference": 1200.0,
    }
    rate = 1.25
    for label, value in overrides.items():
        if label in ("rate_difference", "Rate Reduction"):
            rate = value
        else:
            calculated[FIGURES[label]] = value
    # The portal's rate card is gated on the display layer's
    # effectiveRateReduction (blended less effective), as the view derives
    # rate_difference from it.
    if rate is not None:
        calculated["currentBlendedRate"] = 0.08
        calculated["effectiveRateWithGoodLoanRaw"] = 0.08 - rate / 100
    return {
        "calculated_data": with_display({"calculatedData": calculated}),
        "rate_difference": rate,
        "provenance": {},
    }


class BenefitStateTests(SimpleTestCase):
    """The filter that decides which of the three states a figure is in."""

    def test_a_gain_is_positive(self):
        for value in (5.333, "585.23", 1, 0.01):
            self.assertEqual(benefit_state(value), "positive", value)

    def test_a_loss_is_none(self):
        for value in (-7.59, "-0.67", -1, -0.001):
            self.assertEqual(benefit_state(value), "none", value)

    def test_zero_is_none_not_positive(self):
        # A $0.00 payment reduction is not a saving to lead with. Printing it
        # as one is the same overstatement in a smaller font.
        for value in (0, 0.0, "0", "0.00"):
            self.assertEqual(benefit_state(value), "none", value)

    def test_missing_is_unknown(self):
        for value in (None, ""):
            self.assertEqual(benefit_state(value), "unknown", value)

    def test_unreadable_is_unknown_not_none(self):
        # A value we cannot read is a value we cannot call negative. Falling
        # to "none" here would tell a rep there is no benefit because a string
        # arrived where a number was expected.
        for value in ("n/a", "--", object(), [], {}):
            self.assertEqual(benefit_state(value), "unknown", value)


def _overview_cards():
    """The four cards out of user_detail, keyed by label, WITH the
    display.show check around each, so a render is what the page renders.

    user_detail is a page-sized template over managed=False tables; rendering
    the whole thing needs fixtures these assertions have no use for.
    """
    source = USER_DETAIL.read_text()
    blocks = re.findall(
        r"\{% if calculated_data\.display\.show\.\w+ %\}\s*"
        r'<div class="col-overview">.*?</div>\s*\{% endif %\}',
        source,
        re.DOTALL,
    )
    cards = {}
    for block in blocks:
        label = re.search(r'text-primary">([^<]+)</p>', block)
        if label:
            cards[label.group(1).strip()] = block
    return cards


LABELS = ("Time Savings", "Payment Reduction", "Rate Reduction", "Tax Difference")


class OverviewCardTests(SimpleTestCase):
    """templates/user_detail.html -- the DIFFERENCE row of four cards.

    2026-10-22 (product rule): a figure that is not a gain is not shown; its
    card goes. The soft-pull cards below keep the neutral wording (rep-only,
    with the override editor).
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.cards = _overview_cards()

    def _render(self, label, **overrides):
        block = "{% load humanize %}{% load filters %}" + self.cards[label]
        return Template(block).render(Context(_context(**overrides)))

    def test_all_four_cards_are_behind_a_show_check(self):
        self.assertEqual(set(self.cards), set(LABELS))

    def test_a_gain_still_prints_its_figure(self):
        expected = {
            "Time Savings": "5 Years",
            "Payment Reduction": "$585",
            "Rate Reduction": "1.250%",
            "Tax Difference": "$1,200",
        }
        for label, figure in expected.items():
            with self.subTest(label):
                html = self._render(label)
                self.assertIn(label, html)
                self.assertIn(figure, _visible_text(html))
                self.assertIn("border-primary", html)
                self.assertNotIn(WORDING, html)

    def test_a_loss_hides_the_card(self):
        losses = {
            "Time Savings": -9.5,
            "Payment Reduction": -233.73,
            "Rate Reduction": -0.67,
            "Tax Difference": -7.59,
        }
        for label, value in losses.items():
            with self.subTest(label):
                html = self._render(label, **{label: value})
                self.assertNotIn(label, html)
                self.assertNotIn("overview-card", html)
                self.assertNotIn(WORDING, html)
                self.assertEqual(_visible_text(html).strip(), "")

    def test_zero_hides_the_card(self):
        for label in LABELS:
            with self.subTest(label):
                self.assertNotIn(label, self._render(label, **{label: 0}))

    def test_a_missing_figure_hides_the_card(self):
        for label in LABELS:
            with self.subTest(label):
                self.assertNotIn(label, self._render(label, **{label: None}))

    def test_the_provenance_dot_comes_with_the_figure(self):
        context = _context()
        context["provenance"] = {"paymentReduction": "quoted"}
        block = (
            "{% load humanize %}{% load filters %}" + self.cards["Payment Reduction"]
        )
        html = Template(block).render(Context(context))
        self.assertIn("prov-line", html)


class OverviewCardIrrrlTests(SimpleTestCase):
    """2026-10-22: on an IRRRL quote the Payment Reduction card is the total
    and says so; the mortgage-only figure has its own card beside it."""

    def test_an_irrrl_card_names_the_total(self):
        context = _context()
        context["calculated_data"]["display"]["isIrrrl"] = True
        block = (
            "{% load humanize %}{% load filters %}"
            + _overview_cards()["Payment Reduction"]
        )
        html = Template(block).render(Context(context))
        self.assertIn("Total Monthly Reduction", html)
        self.assertIn("(includes debts paid with your skipped payments)", html)
        self.assertNotIn(">Payment Reduction<", html)

    def test_the_mortgage_card_has_its_own_check(self):
        source = USER_DETAIL.read_text()
        self.assertIn(
            "{% if calculated_data.display.isIrrrl and "
            "calculated_data.display.show.irrrlMortgagePaymentChange %}",
            source,
        )
        self.assertIn('data-figure="irrrl_mortgage_payment_reduction"', source)


class SoftPullPanelTests(SimpleTestCase):
    """templates/partials/soft_pull_benefits.html — the laurel-wreath cards."""

    def _render(self, **overrides):
        context = _context(**overrides)
        context["request"] = RequestFactory().get("/")
        return render_to_string("partials/soft_pull_benefits.html", context)

    def test_a_gain_still_prints_its_figure(self):
        html = self._render()
        for figure in ("5 Years", "$585", "1.250%", "$1,200"):
            self.assertIn(figure, html)
        self.assertNotIn(WORDING, html)

    def test_every_card_can_go_neutral_on_its_own(self):
        losses = {
            "Time Savings": -9.5,
            "Payment Reduction": -233.73,
            "rate_difference": -0.67,
            "Tax Difference": -7.59,
        }
        for label, value in losses.items():
            with self.subTest(label):
                html = self._render(**{label: value})
                self.assertEqual(html.count(WORDING), 1)
                self.assertEqual(html.count("soft-pull-benefit-card__value--muted"), 1)

    def test_a_mixed_file_shows_both_answers_at_once(self):
        # Production user 133783: time savings and payment reduction both
        # negative, tax benefit positive. This is why the neutral state is per
        # figure and not a banner across the file.
        html = self._render(**{"Time Savings": -9.5, "Payment Reduction": -233.73})
        self.assertEqual(html.count(WORDING), 2)
        self.assertIn("$1,200", html)

    def test_a_missing_figure_still_gets_the_em_dash(self):
        html = self._render(**{"Time Savings": None})
        self.assertIn("—", html)
        self.assertNotIn(WORDING, html)

    def test_no_negative_sign_reaches_a_card(self):
        html = self._render(
            **{
                "Time Savings": -9.5,
                "Payment Reduction": -233.73,
                "rate_difference": -0.67,
                "Tax Difference": -7.59,
            }
        )
        for chunk in re.findall(
            r'class="soft-pull-benefit-card__value[^"]*">(.*?)</p>', html, re.DOTALL
        ):
            self.assertNotIn("-", _visible_text(chunk))


class WordingLivesInOnePlaceTests(SimpleTestCase):
    """The sentence is a product decision; it should be changed once."""

    def test_only_the_partial_spells_it_out(self):
        offenders = []
        for path in TEMPLATES.rglob("*.html"):
            if path.name == "_no_benefit.html":
                continue
            if WORDING in path.read_text():
                offenders.append(str(path.relative_to(TEMPLATES)))
        self.assertEqual(offenders, [], f"inline the include instead: {offenders}")

    def test_the_partial_says_what_everyone_includes(self):
        rendered = render_to_string("partials/_no_benefit.html").strip()
        self.assertEqual(rendered, WORDING)
