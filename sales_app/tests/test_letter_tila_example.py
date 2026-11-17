"""ISA-14 -- letters 2-5 and the one-pagers print the computed TILA example.

Each of them closed on a typed example: "The proposed payment is based on a
$250,000 loan amount, a 30-year fixed term, 4.750% interest rate, and 5.890%
APR". It named no payment, never followed the base rate, and could not be
reproduced -- 5.890% APR on 4.750% implies about $29,900 of finance charges the
text never mentions. The books already print the computed example from
sales_app/tila_example.py (EXSTNGIMPL-389); the letters and one-pagers now
include the same partial, so all print documents carry one example.

SimpleTestCase: renders against the hand-built context from
test_book_pack_credentials, never touches the database.
"""

import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.template.loader import render_to_string
from django.test import SimpleTestCase

from sales_app.tests.test_book_pack_credentials import context
from sales_app.tila_example import build_tila_example

TEMPLATES = Path(settings.BASE_DIR) / "templates"
VIEWS = Path(settings.BASE_DIR) / "sales_app" / "views.py"

# How many disclosure blocks each document prints: one per letter, one per day
# on the one-pagers.
DOCUMENTS = {
    "second_letter.html": 1,
    "third_letter.html": 1,
    "fourth_letter.html": 1,
    "fifth_letter.html": 1,
    "one_pagers.html": 5,
}

# Fragments of the old typed example. Any one of them in rendered output means
# the static example came back.
OLD_EXAMPLE = ("5.890%", "4.750%", "$250,000 loan amount")


def _render(template, base_rate):
    return render_to_string(
        template, context(tila_example=build_tila_example(base_rate))
    ).replace("\xa0", " ")


class RenderedLetterTests(SimpleTestCase):
    def test_old_static_example_never_renders(self):
        for template in DOCUMENTS:
            for rate in (0.07, None):
                with self.subTest(template=template, rate=rate):
                    html = _render(template, rate)
                    for fragment in OLD_EXAMPLE:
                        self.assertNotIn(fragment, html)

    def test_each_block_prints_the_computed_example_with_a_payment(self):
        for template, blocks in DOCUMENTS.items():
            with self.subTest(template=template):
                html = _render(template, 0.07)
                self.assertEqual(
                    html.count(
                        "Example: A $300,000 loan with a 30-year fixed rate of "
                        "7.000% (7.409% APR) would result in 360 monthly payments "
                        "of $1,996, excluding taxes and insurance."
                    ),
                    blocks,
                )
                self.assertEqual(
                    html.count(
                        "The advertised rate of 7.000% assumes prepaid finance "
                        "charges (closing costs) of 4% of the loan amount."
                    ),
                    blocks,
                )

    def test_no_base_rate_prints_the_static_computed_example(self):
        """$300k at 6.750% with 4% prepaid finance charges: $1,946 at 7.153% APR."""
        for template, blocks in DOCUMENTS.items():
            with self.subTest(template=template):
                html = _render(template, None)
                self.assertEqual(
                    html.count(
                        "6.750% (7.153% APR) would result in 360 monthly payments of $1,946"
                    ),
                    blocks,
                )

    def test_the_rest_of_the_disclosure_is_kept(self):
        for template, blocks in DOCUMENTS.items():
            with self.subTest(template=template):
                html = _render(template, 0.07)
                self.assertEqual(
                    html.count(
                        "This is not a government offer and not made on behalf of your current lender."
                    ),
                    blocks,
                )
                self.assertEqual(
                    html.count("Subject to underwriting approval."), blocks
                )


class TemplateSourceTests(SimpleTestCase):
    def test_no_template_types_the_old_example(self):
        for path in TEMPLATES.rglob("*.html"):
            text = path.read_text(encoding="utf-8")
            with self.subTest(path=str(path.relative_to(TEMPLATES))):
                for fragment in OLD_EXAMPLE:
                    self.assertNotIn(fragment, text)

    def test_each_block_uses_the_shared_partial(self):
        for template, blocks in DOCUMENTS.items():
            text = (TEMPLATES / template).read_text(encoding="utf-8")
            with self.subTest(template=template):
                for part in ("payment", "points"):
                    self.assertEqual(
                        text.count(
                            f'{{% include "partials/print_legal_tila_example.html" with part="{part}" %}}'
                        ),
                        blocks,
                    )


class RenderPathTests(SimpleTestCase):
    """The partial prints blanks without `tila_example`, so every path that
    renders these documents must build its context with prepare_book_context,
    which is where `tila_example` is set."""

    def test_every_view_rendering_a_document_uses_prepare_book_context(self):
        tree = ast.parse(VIEWS.read_text(encoding="utf-8"))
        renderers = {}
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef):
                continue
            strings = {
                n.value
                for n in ast.walk(node)
                if isinstance(n, ast.Constant) and isinstance(n.value, str)
            }
            calls = {
                n.func.id
                for n in ast.walk(node)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
            }
            for template in DOCUMENTS:
                if template in strings:
                    renderers.setdefault(template, []).append(node.name)
                    with self.subTest(template=template, view=node.name):
                        self.assertIn("prepare_book_context", calls)
        # The interactive view and the bulk generator, for each document.
        for template in DOCUMENTS:
            with self.subTest(template=template):
                self.assertGreaterEqual(len(renderers.get(template, [])), 2)

    def test_prepare_book_context_sets_the_example_from_the_base_rate(self):
        from sales_app.utils.pdf_utils import prepare_book_context

        def financial_data(level, base_rate):
            def get(_user_id):
                return {
                    "user": SimpleNamespace(user_id=1, birth_date="197001"),
                    "financial_status": SimpleNamespace(
                        requested_cash_out=None,
                        disability_verified=None,
                        va_funding_fee_exempt=None,
                    ),
                    "calculated_data": {
                        "userData": {},
                        "financialData": {"level": level},
                        "calculatedData": {
                            "baseGoodloanRate": base_rate,
                            "remainingTermCurrentMortgage": 300,
                            "termGoodLoanSavingsApplied": 200,
                        },
                    },
                }

            return get

        credentials = {
            "username_database": "u",
            "password_database": "p",
            "has_cognito_account": True,
        }
        # The input gate (CALC-09) has its own tests; this hand-built context
        # carries only what the example needs.
        with patch(
            "sales_app.views.generate_credentials", return_value=credentials
        ), patch("sales_app.input_requirements.require"):
            ctx = prepare_book_context(1, financial_data(1, 0.07))
            self.assertEqual(ctx["tila_example"]["payment_display"], "$1,996")
            self.assertTrue(ctx["tila_example"]["from_base_rate"])

            ctx = prepare_book_context(1, financial_data(1, None))
            self.assertEqual(ctx["tila_example"]["payment_display"], "$1,946")
            self.assertFalse(ctx["tila_example"]["from_base_rate"])
