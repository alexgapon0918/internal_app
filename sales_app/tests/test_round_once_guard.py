"""Templates print figures; they never compute or round them (2026-10-21).

Rates and APR print to 3 decimals, dollars whole, months and years whole, and
every figure is rounded once, in sales_app/figures.py: engine figures through
calculated_data.display, anything else through the display-rule filters
(whole, rate3, pct1, years_whole, payments_left). A template that does its own
add / sub / mul / div / abs or floatformat prints its own version of a number,
which is how one client's book, letter and portal disagreed.

This fails on any such filter in any template under templates/, unless the
exact tag is in ALLOWED with the reason it has to stay.
"""

import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

from sales_app import figures

TEMPLATES = Path(settings.BASE_DIR) / "templates"

TAG = re.compile(r"\{\{.*?\}\}|\{%.*?%\}", re.S)
# Arithmetic (django-mathfilters and the house add_numbers / max) and
# per-template rounding.
FORBIDDEN = re.compile(
    r"\|\s*(add|sub|mul|div|abs|intdiv|mod|add_numbers|max|floatformat)\b"
)

# (template, regex over the whitespace-normalised tag, reason).
ALLOWED = [
    (
        r"pagination\.html|user_list\.html",
        r"page_obj\.(?:paginator\.num_pages|number)\|add:\"-?\d\"",
        "pagination window: page numbers, not a figure",
    ),
    (
        r"pdf_book\.html|rebuttals\.html|fourth_letter\.html",
        r"^\{\{ (?:percent_year|remaing_percent)\|add:\d+ \}\}$",
        "CSS left offset of the payoff-timeline label (layout, never printed)",
    ),
    (
        r"pdf_book\.html",
        r"^\{% with mortgate_percentage=calculated_data\.financialData\."
        r"mortgageMonthlyPayment\|div:calculated_data\.calculatedData\."
        r"totalMonthlyPayment\|mul:50 %\}$",
        "half-scale CSS bar width on the budget page (layout, never printed)",
    ),
    (
        r"partials/email/_body_dscr\.html",
        r"^\{\{ dscr_portfolio\.doors\|add:1\|ordinal \}\}$",
        '"your 4th door": a count of properties, not a money, rate or term',
    ),
    (
        r"user_detail\.html",
        r"\{\{ ins\.homeownersInsuranceModel\.factor\|floatformat:2 \}\}",
        "the insurance model's calibration multiplier (x 1.12), not a figure",
    ),
]


def offenders():
    found = []
    for path in sorted(TEMPLATES.rglob("*.html")):
        name = path.relative_to(TEMPLATES).as_posix()
        text = path.read_text(encoding="utf-8")
        for match in TAG.finditer(text):
            tag = " ".join(match.group(0).split())
            if not FORBIDDEN.search(tag):
                continue
            if any(
                re.fullmatch(files, name) and re.search(pattern, tag)
                for files, pattern, _reason in ALLOWED
            ):
                continue
            line = text.count("\n", 0, match.start()) + 1
            found.append(f"{name}:{line}: {tag}")
    return found


class NoTemplateMathTests(SimpleTestCase):
    def test_no_template_computes_or_rounds_a_figure(self):
        self.assertEqual(
            offenders(),
            [],
            "Read the figure from calculated_data.display (add a key to "
            "sales_app/figures.py if it is new), or a display-rule filter for "
            "figures outside the engine result. Never floatformat or "
            "add/sub/mul/div in a template.",
        )

    def test_every_allowance_still_matches_something(self):
        """A stale allowance would quietly let the next offender through."""
        for files, pattern, reason in ALLOWED:
            hits = [
                tag
                for path in TEMPLATES.rglob("*.html")
                if re.fullmatch(files, path.relative_to(TEMPLATES).as_posix())
                for tag in (
                    " ".join(m.group(0).split())
                    for m in TAG.finditer(path.read_text(encoding="utf-8"))
                )
                if re.search(pattern, tag)
            ]
            with self.subTest(reason=reason):
                self.assertTrue(hits, f"allowance matches nothing: {pattern}")

    def test_the_guard_sees_a_violation(self):
        tag = "{{ calculated_data.calculatedData.totalMonthlyPayment|floatformat:0 }}"
        self.assertTrue(FORBIDDEN.search(tag))
        self.assertTrue(FORBIDDEN.search("{{ a|sub:b }}"))
        self.assertFalse(FORBIDDEN.search("{{ calculated_data.display.x|intcomma }}"))


# Product rule (2026-10-22): a "sooner / saved" figure that is not a gain is
# not printed. Every print of one sits inside {% if ...display.show.<key> %}.
SAVINGS_PRINT = re.compile(
    r"\{\{[^}]*calculated_data\.display\.(?:abs\.|compact\.)?(%s)\b[^}]*\}\}"
    % "|".join(figures.SAVINGS_FIGURES)
)
SHOW_ALLOWED = {
    # Rep-facing benefit cards with the override editor: a loss prints the
    # neutral "No benefit at current rates" (EXSTNGIMPL-325) so the rep can
    # still type over it; never a negative number.
    "partials/soft_pull_benefits.html": "rep override cards, neutral wording",
    # Included only behind the check; the next test asserts every include.
    "partials/ssp_savings_equation_row.html": "included behind its show-check",
}


def unguarded_savings_prints():
    """file:line: tag for every savings figure printed outside its show-check."""
    found = []
    for path in sorted(TEMPLATES.rglob("*.html")):
        name = path.relative_to(TEMPLATES).as_posix()
        if name in SHOW_ALLOWED:
            continue
        text = path.read_text(encoding="utf-8")
        stack = []  # [kind, condition of the current branch]
        for match in TAG.finditer(text):
            tag = " ".join(match.group(0).split())
            block = re.match(r"\{%\s*(\w+)(.*?)%\}$", tag)
            if block:
                word, rest = block.group(1), block.group(2)
                if word in ("if", "for", "with", "block", "comment", "spaceless"):
                    # A with-alias of a savings figure counts as the figure.
                    aliases = (
                        dict(
                            re.findall(
                                r"(\w+)=calculated_data\.display\.(?:abs\.|compact\.)?(%s)\b"
                                % "|".join(figures.SAVINGS_FIGURES),
                                rest,
                            )
                        )
                        if word == "with"
                        else {}
                    )
                    whole = (
                        re.findall(r"(\w+)=calculated_data\.display(?=\s|$)", rest)
                        if word == "with"
                        else []
                    )
                    stack.append([word, rest if word == "if" else "", aliases, whole])
                elif word == "elif" and stack:
                    stack[-1][1] = rest
                elif word == "else" and stack:
                    stack[-1][1] = "else"
                elif word.startswith("end") and stack:
                    stack.pop()
                continue
            # An alias of the whole display dict ({% with dd=...display %}).
            for frame in stack:
                for alias in frame[3]:
                    tag = re.sub(
                        r"(?<![\w.])%s\." % alias, "calculated_data.display.", tag
                    )
            keys = SAVINGS_PRINT.findall(tag)
            if "calculated_data.display.irrrlEquation" in tag:
                keys.append("paymentReduction")  # the IRRRL payment breakdown
            if re.search(r"\{\{\s*savings_equation\.(total|before_tax)\b", tag):
                keys.append("totalMonthlySavingsWithTaxes")  # the same saving
            if tag.startswith("{{"):
                head = re.match(r"\{\{\s*(\w+)", tag)
                for frame in stack:
                    if head and head.group(1) in frame[2]:
                        keys.append(frame[2][head.group(1)])
            for key in keys:
                shown = f"display.show.{key}"
                if not any(
                    shown in cond and f"not {shown}" not in cond
                    for _, cond, _aliases, _whole in stack
                ):
                    line = text.count("\n", 0, match.start()) + 1
                    found.append(f"{name}:{line}: {tag}")
    return found


class SavingsFiguresAreShowCheckedTests(SimpleTestCase):
    def test_every_savings_figure_is_inside_its_show_check(self):
        self.assertEqual(
            unguarded_savings_prints(),
            [],
            "Wrap the line, sentence or tile in "
            "{% if calculated_data.display.show.<key> %}: a zero or negative "
            "sooner/saved figure is not printed (2026-10-22).",
        )

    def test_the_savings_equation_is_only_included_behind_its_check(self):
        for path in TEMPLATES.rglob("*.html"):
            text = path.read_text(encoding="utf-8")
            for match in re.finditer(r"ssp_savings_equation_row\.html", text):
                before = text[: match.start()]
                opened = before.rfind(
                    "{% if calculated_data.display.show.totalMonthlySavingsWithTaxes %}"
                )
                with self.subTest(path=path.name):
                    self.assertGreater(opened, before.rfind("{% endif %}"))


class SoftPullScriptReadsTheEngineTests(SimpleTestCase):
    """The cash-available boxes convert with the engine's payment per dollar;
    no rate of their own, and no fallback when the engine has none."""

    def test_no_fallback_rate_or_term(self):
        source = (TEMPLATES / "soft_pull.html").read_text(encoding="utf-8")
        self.assertNotIn("0.0675", source)
        self.assertNotIn("|| 360", source)
        self.assertNotIn("Math.pow", source)
        self.assertIn("data-payment-per-dollar", source)
