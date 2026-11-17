"""The HELOC / Second Mortgage row, and the encoding of the file it lives in.

Reported on client 171089: the row read three characters of garbage where a
dash belonged.

Two faults, one commit. `c8ae644d` (EXSTNGIMPL-315, the left-gutter pass) was
re-saved by a tool that had decoded the file as cp1252, so `user_detail.html`
gained a BOM and both of its em dashes turned into their cp1252 mojibake. The
dot-alignment suite measures pixel geometry through a browser and never reads
the text, which is exactly why three characters of garbage shipped to prod on
53% of clients' pages.

The dash itself was the second fault. It rendered whenever nothing at all was
known about a client's HELOC -- `heloc_balance` NULL, `non_mortgage_heloc_balances`
NULL, no soft-pull HELOC entries and no second mortgage, which is 119,519 of
225,462 clients. But the `Total With Mortgage` row directly beneath it already
counts an unknown HELOC as zero (`services.py`: `heloc_bal_for_mortgage = 0.0`
when provenance is `unknown`), so the dash made the row disagree with its own
total. The figure now reads $0 like every other row in the column and the
grey "Not available" dot -- which `provenance.resolve()` already returns for a
blank value -- carries the "we hold nothing here".

SimpleTestCase throughout: these render a template against a hand-built context
and read files off disk. Nothing touches the database.
"""

from pathlib import Path

from django.template.loader import render_to_string
from django.test import SimpleTestCase

from sales_app.figures import with_display
from sales_app import provenance

TEMPLATES_DIR = Path(__file__).resolve().parents[2] / "templates"

#: A UTF-8 file that was decoded as cp1252 and re-encoded produces these. The
#: first covers every 3-byte character (an em dash, a curly quote, an ellipsis);
#: the second covers the 2-byte ones (a non-breaking space, a degree sign).
MOJIBAKE_SIGNATURES = ("â€", "Ã‚")

ROW_LABEL = "Total HELOC / Second Mortgage"


class Blank(dict):
    """Zero for any key not set.

    user_detail.html renders dozens of figures through filters that raise on a
    missing key and this suite only cares about one row. Borrowed from
    test_leftover_debt_copy, including its caveat: the template iterates
    `calculatedData.items`, and Django tries the dict lookup before the
    attribute one, so real dict methods must still raise.
    """

    def __missing__(self, key):
        if hasattr(dict, key):
            raise KeyError(key)
        return 0


def render_row(balance, payment):
    """The one `<tr>` under test, rendered from the real template."""
    financial_data = Blank(
        helocSecondMortgageBalance=balance,
        helocSecondMortgageMonthlyPayment=payment,
    )
    html = render_to_string(
        "user_detail.html",
        {
            "user": Blank(user_id=171089, first_name="ADA", last_name="LOVELACE"),
            "client_level": 1,
            "calculated_data": with_display(
                {
                    "calculatedData": Blank(),
                    "financialData": financial_data,
                    "userData": Blank(),
                }
            ),
            # The real view passes provenance.map_for over the finished
            # financialData, so resolve() sees exactly what the row renders.
            "provenance": provenance.map_for(financial_data),
        },
    )
    start = html.index(ROW_LABEL)
    return html[start : html.index("</tr>", start)]


class TestTemplateEncoding(SimpleTestCase):
    """Every template is UTF-8, has no BOM, and carries no mojibake.

    A guard, not a unit test: it is cheap, it covers all 43 templates, and it
    is the check that would have stopped c8ae644d.
    """

    def templates(self):
        return sorted(TEMPLATES_DIR.rglob("*.html"))

    def test_there_are_templates_to_check(self):
        # A wrong TEMPLATES_DIR would make every assertion below vacuous.
        self.assertGreater(len(self.templates()), 20)

    def test_every_template_is_valid_utf8(self):
        for path in self.templates():
            with self.subTest(template=path.name):
                try:
                    path.read_bytes().decode("utf-8")
                except UnicodeDecodeError as exc:
                    self.fail(f"{path} is not valid UTF-8: {exc}")

    def test_no_template_starts_with_a_byte_order_mark(self):
        # Django opens templates as plain utf-8, not utf-8-sig, so a BOM is
        # rendered into the response rather than stripped.
        for path in self.templates():
            with self.subTest(template=path.name):
                self.assertFalse(
                    path.read_bytes().startswith(b"\xef\xbb\xbf"),
                    f"{path} begins with a UTF-8 BOM",
                )

    def test_no_template_contains_mojibake(self):
        for path in self.templates():
            text = path.read_bytes().decode("utf-8", "replace")
            for signature in MOJIBAKE_SIGNATURES:
                with self.subTest(template=path.name, signature=signature):
                    self.assertNotIn(
                        signature,
                        text,
                        f"{path} contains cp1252 mojibake -- it was saved by a "
                        f"tool that decoded it with the wrong encoding",
                    )


class TestTemplateCommentsDoNotLeak(SimpleTestCase):
    """No `{# #}` comment may span lines -- Django renders those to the page.

    `django.template.base.tag_re` is compiled without re.DOTALL, so `{#.*?#}`
    cannot match across a newline and a two-line hash comment is never
    tokenised as a comment: it is emitted as literal text. Three templates
    were doing it, and one of them (the HELOC box added to user_edit.html the
    day before this fix) was printing its own explanation under the label.
    `{% comment %}` is the multi-line form and is unaffected.
    """

    def test_no_hash_comment_spans_more_than_one_line(self):
        for path in sorted(TEMPLATES_DIR.rglob("*.html")):
            text = path.read_bytes().decode("utf-8")
            for number, line in enumerate(text.splitlines(), 1):
                if "{#" in line and "#}" not in line:
                    self.fail(
                        f"{path}:{number} opens a {{# #}} comment that does not "
                        f"close on the same line, so Django renders it to the "
                        f"page. Use {{% comment %}} instead:\n  {line.strip()}"
                    )


class TestHelocRowWhenNothingIsKnown(SimpleTestCase):
    """Nothing on file reads $0 with a grey dot, never a dash."""

    def setUp(self):
        self.row = render_row(None, None)

    def test_balance_and_payment_both_read_zero(self):
        self.assertEqual(self.row.count("$0<"), 2)

    def test_no_dash_of_any_kind_is_rendered(self):
        self.assertNotIn("—", self.row)  # the em dash it used to print
        self.assertNotIn("â€", self.row)  # and its mojibake
        self.assertNotIn(">-<", self.row)

    def test_the_unknown_is_carried_by_a_grey_not_available_dot(self):
        self.assertEqual(self.row.count('title="Not available"'), 2)
        self.assertEqual(self.row.count(provenance.UNAVAILABLE.colour), 2)

    def test_the_figures_sit_in_the_alignment_slot_like_every_other_row(self):
        # EXSTNGIMPL-315's rule: a figure in this column starts on the shared
        # left edge. The dash was bare markup and sat outside the slot.
        self.assertEqual(self.row.count('class="prov-figure"'), 2)


class TestHelocRowWhenSomethingIsKnown(SimpleTestCase):
    """The reported case must not cost the row its normal behaviour."""

    def test_a_real_balance_still_shows_with_its_sourced_dot(self):
        row = render_row(53006.0, 412.5)
        self.assertIn("$53,006", row)
        self.assertIn("$413", row)  # whole dollars, half up
        self.assertEqual(row.count(provenance.FILE.colour), 2)
        self.assertNotIn(provenance.UNAVAILABLE.colour, row)

    def test_a_confirmed_zero_is_indistinguishable_in_the_figure(self):
        # A rep who types 0 into the new HELOC box and a client we know
        # nothing about both read $0. Only the dot tells them apart, which
        # is the whole point of the dot.
        row = render_row(0.0, 0.0)
        self.assertEqual(row.count("$0<"), 2)
