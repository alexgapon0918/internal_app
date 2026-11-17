"""The Dev group's "See the math" toggle (sales_app/show_the_math.py).

Gate tests use a plain user, never a superuser: a superuser passes every
permission check, so it proves nothing about the gate (see test_dnc_admin).
"""

import ast
import re
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.template import Context, Template
from django.test import SimpleTestCase, TestCase

from sales_app import show_the_math, surface_parity, views
from sales_app.models import BaseRate
from sales_app.tests.test_one_quote_debt_rule import _client, _portal
from sales_app.tests.test_surface_parity import BASE_RATES, FIXTURES

ROOT = Path(settings.BASE_DIR)
# The client page and the partials it includes.
TEMPLATES = [
    ROOT / "templates" / "user_detail.html",
    *(ROOT / "templates" / "partials").glob("*.html"),
]

# Printed on the page but read straight from the record or a view, so they
# carry the toggle only if the registry ever gains an "Input:" line for them.
INPUTS = {"homeMarketValue", "possibleDisability"}

# Figures whose steps cannot reproduce the engine from what the page exposes,
# on the fixtures named, with the reason. The toggle still shows the steps and
# the engine's value; it just cannot close the sum.
_TICKED_CARDS = (
    "the engine prices the ticked accounts' card balance; the page carries "
    "today's (all accounts), and no figure splits the unticked balance by category"
)
_DSCR_ESCROW = (
    "the door's taxes, insurance and HOA are not on the plan or portfolio row"
)
NOT_REPRODUCIBLE = {
    "totalCreditCardInterestWithQuickRepay": ({"ticked_unticked"}, _TICKED_CARDS),
    "totalCreditCardInterestWithCurrentHabits": ({"ticked_unticked"}, _TICKED_CARDS),
    "totalInterestToBePaid": ({"ticked_unticked"}, _TICKED_CARDS),
    "dscrPlan.dscr_ratio": ({"dscr"}, _DSCR_ESCROW),
    "dscrProperty.pitia": ({"dscr"}, _DSCR_ESCROW),
}


class ExplainTests(SimpleTestCase):
    def setUp(self):
        self._saved = dict(show_the_math.MATH)

    def tearDown(self):
        show_the_math.MATH.clear()
        show_the_math.MATH.update(self._saved)

    def explain(self, steps, calculated, result=None, scope=None):
        show_the_math.MATH["k"] = (steps, "x.py:1")
        return show_the_math.explain("k", {"calculatedData": calculated}, result, scope)

    def test_each_step_shows_its_numbers_and_result(self):
        math = self.explain(
            ("# a note", "sub = a + b", "k = round(sub / 3, 2)"),
            {"a": 2100, "b": 800.5, "k": 966.83},
        )
        self.assertEqual(
            [line["text"] for line in math["lines"]],
            [
                "a note",
                "sub = 2,100 + 800.5 = 2,900.50",
                "k = round(2,900.50 ÷ 3, 2) = 966.83",
            ],
        )
        self.assertEqual(math["check"], "match")

    def test_a_different_engine_value_is_a_mismatch(self):
        math = self.explain(("k = a * 2",), {"a": 2, "k": 5})
        self.assertEqual((math["check"], math["result"]), ("mismatch", "5"))

    def test_a_step_that_cannot_run_says_why(self):
        math = self.explain(("k = a + b",), {"a": None, "b": 1, "k": 1})
        self.assertEqual(math["check"], "error")
        self.assertIn("can't compute", math["lines"][-1]["text"])

    def test_engine_helpers_run_with_live_inputs(self):
        math = self.explain(
            (
                "r = calculate_effective_monthly_rate(total_interest=i, principal=p)",
                "k = round(r * 12, 5)",
            ),
            {"i": 108279.89815287098, "p": 340000.0, "k": 0.01932},
        )
        self.assertEqual(math["check"], "match")
        self.assertIn(
            "total_interest=108,279.90, principal=340,000", math["lines"][0]["text"]
        )

    def test_dotted_names_read_the_scope_then_calculated_data(self):
        math = self.explain(
            ("total = offer.pi + escrow + newRateGoodLoan",),
            {"newRateGoodLoan": 1},
            result=1501,
            scope={"offer": {"pi": 1200}, "escrow": 300},
        )
        self.assertEqual(math["lines"][0]["text"], "total = 1,200 + 300 + 1 = 1,501")
        self.assertEqual(math["check"], "match")

    def test_steps_cannot_reach_outside_the_language(self):
        for expr in ("k = a.__class__()", "k = (lambda: 1)()", "k = open('x')"):
            math = self.explain((expr,), {"a": 1, "k": 1})
            self.assertEqual(math["check"], "error", expr)

    def test_notes_alone_mark_an_input(self):
        math = self.explain(("# read from the credit report",), {"k": 42})
        self.assertEqual((math["check"], math["result"]), ("input", "42"))

    def test_unknown_key_has_no_math(self):
        self.assertIsNone(show_the_math.explain("noSuchFigure", {}))


class RegistryTests(SimpleTestCase):
    maxDiff = None

    def test_every_figure_on_the_client_page_has_math(self):
        keys = {
            key
            for template in TEMPLATES
            for key in re.findall(r'see_the_math "([\w.]+)"', template.read_text())
        }
        self.assertTrue(keys)
        self.assertEqual(sorted(keys - INPUTS - show_the_math.MATH.keys()), [])

    def test_every_figure_the_portal_calculates_has_math(self):
        # The Dev role sees the math for ALL calculated fields: a new engine
        # key without a formula fails here and names itself.
        with _client():
            calculated = _portal()
        self.assertEqual(sorted(calculated.keys() - show_the_math.MATH.keys()), [])

    def test_every_entry_is_runnable_steps_ending_in_the_figure(self):
        bad = []
        for key, (steps, source) in show_the_math.MATH.items():
            lines = [line for line in steps if not line.startswith("#")]
            if not steps or not re.fullmatch(r"\w+\.py:\d+", source):
                bad.append(key)
                continue
            if not lines:  # an input: notes only, say where it is read from
                continue
            for line in lines:
                name, _, expr = line.partition("=")
                try:
                    ast.parse(expr.strip(), mode="eval")
                except SyntaxError:
                    bad.append(f"{key}: {line}")
            if lines[-1].split("=", 1)[0].strip() != key.rsplit(".", 1)[-1]:
                bad.append(f"{key}: last step is not the figure")
        self.assertEqual(bad, [])


class LiveMathTests(TestCase):
    """Every toggle on the client page reproduces the engine's figure.

    The client page rendered as a Dev user for each surface-parity client
    (FHA with unticked debt, FHA MIP, VA cash-out, IRRRL, HELOC, DSCR, a rep's
    rate override, blank FICO). A step list that no longer adds up to what the
    engine shows -- the engine changed, or the steps were wrong -- fails here.
    """

    databases = ["default", "for_auth"]
    maxDiff = None

    def test_every_toggle_matches_the_engine(self):
        for client_type, rate in BASE_RATES.items():
            BaseRate.objects.update_or_create(
                client_type=client_type, defaults={"base_rate": D(rate)}
            )
        ids = {name: build() for name, (build, _level) in FIXTURES.items()}
        views._set_file_base_rate(ids["rate_override"], 0.055, "live-math-test")
        dev = get_user_model().objects.create_user("mathdev", password="x")
        dev.groups.add(Group.objects.get(name="Dev"))

        seen, wrong, fixture = set(), [], {"name": None}
        real = show_the_math.explain

        def check(key, calculated_data, result=None, scope=None):
            math = real(key, calculated_data, result, scope)
            if math:
                seen.add(key)
                excused = fixture["name"] in NOT_REPRODUCIBLE.get(key, ((), ""))[0]
                if math["check"] not in ("match", "input") and not excused:
                    wrong.append(
                        f"{fixture['name']} {key}: {math['check']} -- "
                        + " | ".join(line["text"] for line in math["lines"][-2:])
                        + f" (engine {math['result']})"
                    )
            return math

        with patch.object(show_the_math, "explain", check), patch.object(
            surface_parity, "_rep", return_value=dev
        ), surface_parity.read_only():
            for name, user_id in ids.items():
                fixture["name"] = name
                surface_parity.SURFACES["portal"][0](user_id)

        self.assertEqual(sorted(set(wrong)), [])
        # Enough of the registry ran for the check to mean something.
        self.assertGreater(len(seen), 250)


class GateTests(TestCase):
    databases = ["default", "for_auth"]

    def render(self, show_math):
        template = Template(
            '{% load filters %}{% see_the_math "effectiveRateWithGoodLoan" %}'
        )
        context = {
            "show_math": show_math,
            "calculated_data": {
                "calculatedData": {"effectiveRateWithGoodLoan": "5.123%"}
            },
        }
        return template.render(Context(context))

    def test_migration_made_the_dev_group(self):
        group = Group.objects.get(name="Dev")
        self.assertEqual(
            list(group.permissions.values_list("codename", flat=True)),
            ["can_see_the_math"],
        )

    def test_only_the_dev_group_is_allowed(self):
        rep = get_user_model().objects.create_user("rep", password="x")
        dev = get_user_model().objects.create_user("dev", password="x")
        dev.groups.add(Group.objects.get(name="Dev"))
        self.assertFalse(show_the_math.allowed(rep))
        self.assertTrue(show_the_math.allowed(dev))
        # The surface-parity checker renders as an unsaved user.
        self.assertFalse(show_the_math.allowed(get_user_model()(username="x")))
        self.assertFalse(show_the_math.allowed(None))

    def test_the_toggle_renders_only_where_the_client_page_asks(self):
        # Books, letters and emails share these partials and never set show_math.
        self.assertEqual(self.render(False), "")
        html = self.render(True)
        self.assertIn("See the math", html)
        self.assertIn("5.123%", html)

    def test_the_client_page_view_sets_the_flag(self):
        source = (ROOT / "sales_app" / "views.py").read_text()
        self.assertIn(
            'context["show_math"] = show_the_math.allowed(request.user)', source
        )
