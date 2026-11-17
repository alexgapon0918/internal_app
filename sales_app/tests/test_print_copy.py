"""Tests for EXSTNGIMPL-233 printed copy packs."""

import re
import unittest

from sales_app.client_types import (
    LEVEL_CASHOUT,
    LEVEL_CONVENTIONAL,
    LEVEL_DSCR,
    LEVEL_FHA,
    LEVEL_IRRRL,
    is_irrrl_level,
)
from sales_app.print_copy import (
    DEFAULT_PRINT_VARIANT,
    build_print_copy_context,
    get_print_copy,
    resolve_print_variant,
)


class PrintCopyTests(unittest.TestCase):
    def test_resolve_variant_dscr(self):
        self.assertEqual(resolve_print_variant(LEVEL_DSCR), "dscr")
        self.assertEqual(resolve_print_variant("5"), "dscr")

    def test_resolve_variant_fha(self):
        self.assertEqual(resolve_print_variant(LEVEL_FHA), "fha")

    def test_resolve_variant_va_is_only_for_va_levels(self):
        """EXSTNGIMPL-337: `None` used to assert "va" here.

        That assertion was the bug written down -- a level we cannot read is not
        evidence of a veteran, and 10,914 clients with a NULL level were being
        told to use a VA loan they do not hold.
        """
        self.assertEqual(resolve_print_variant(1), "va")  # cash-out, holds a VA loan
        self.assertEqual(resolve_print_variant(2), "va")  # IRRRL refinances a VA loan
        self.assertEqual(resolve_print_variant(None), DEFAULT_PRINT_VARIANT)

    def test_conventional_is_no_longer_book_only(self):
        """EXSTNGIMPL-337: this test used to assert the defect.

        A Conventional client got "conventional" in the book and "va" in every
        letter, spread and email. That is how the reported client's book read
        correctly while his letters did not.
        """
        for for_book in (True, False):
            self.assertEqual(
                resolve_print_variant(LEVEL_CONVENTIONAL, for_pdf_book=for_book),
                "conventional",
            )

    def test_for_pdf_book_no_longer_changes_anything(self):
        """The parameter is retained for one release and must be inert.

        Pinned because 39 of the 45 prepare_book_context call sites still omit
        it, and the whole defect was one document disagreeing with another.
        """
        for level in (1, 2, 3, 4, 5, 6, 7, None, "", "DSCR", 99):
            self.assertEqual(
                resolve_print_variant(level, for_pdf_book=True),
                resolve_print_variant(level, for_pdf_book=False),
                f"level {level!r} resolves differently by document",
            )

    def test_every_level_resolves_and_none_falls_to_va(self):
        """The table from the ticket, asserted."""
        expected = {
            1: "va",
            2: "va",
            3: "fha",
            4: "conventional",
            5: "dscr",
            6: "conventional",
            7: "conventional",
        }
        for level, variant in expected.items():
            self.assertEqual(resolve_print_variant(level), variant, f"level {level}")

        # Anything unreadable takes the base category, never VA.
        for junk in (None, "", "DSCR", "abc", 99, -1):
            self.assertEqual(
                resolve_print_variant(junk), DEFAULT_PRINT_VARIANT, f"input {junk!r}"
            )

    def test_no_non_va_pack_renders_a_va_string(self):
        """The leak Zaur reported, and the two dead keys that hid its size.

        `lender_badge` and `footer_agency_disclaimer` still say VA but are
        referenced by no template, so they cannot reach a client. Excluded here
        and listed for copywriting instead -- if either is ever wired, this test
        starts failing, which is the point.
        """
        never_rendered = {"lender_badge", "footer_agency_disclaimer"}
        va_word = re.compile(r"\bVA\b|\bveteran|Veterans Affairs", re.I)
        for level in (LEVEL_FHA, LEVEL_CONVENTIONAL, LEVEL_DSCR):
            copy = get_print_copy(level)
            for key, value in copy.items():
                if key in never_rendered or not isinstance(value, str):
                    continue
                self.assertIsNone(
                    va_word.search(value),
                    f"level {level} key {key!r} names VA: {value[:80]!r}",
                )

    def test_every_pack_names_its_product(self):
        """product_name is what the templates interpolate inline, so a pack
        missing it renders an empty sentence."""
        self.assertEqual(get_print_copy(1)["product_name"], "VA Loan")
        self.assertEqual(get_print_copy(LEVEL_FHA)["product_name"], "home loan")
        self.assertEqual(
            get_print_copy(LEVEL_CONVENTIONAL)["product_name"], "home loan"
        )
        self.assertEqual(get_print_copy(LEVEL_DSCR)["product_name"], "DSCR loan")

    def test_only_va_gets_the_veterans_emblem(self):
        """about_flag_image was the same file in all four packs and rendered by
        nothing; pdf_book.html reimplemented the choice as `client_type == 1`,
        which gave level-2 IRRRL clients -- VA borrowers -- the non-veteran
        plaque."""
        self.assertEqual(
            get_print_copy(1)["about_flag_image"], "images/one-page/flag.png"
        )
        self.assertEqual(
            get_print_copy(2)["about_flag_image"], "images/one-page/flag.png"
        )
        for level in (LEVEL_FHA, LEVEL_CONVENTIONAL, LEVEL_DSCR, None):
            self.assertEqual(
                get_print_copy(level)["about_flag_image"],
                "images/flag-fha.png",
                f"level {level} should not carry the veterans plaque",
            )

    def test_conventional_copy_uses_home_equity_framing(self):
        copy = get_print_copy(LEVEL_CONVENTIONAL, for_pdf_book=True)
        self.assertEqual(copy["benefit_title"], "Home Equity Analysis")
        self.assertEqual(copy["about_platform_audience"], "homeowners across America")
        self.assertIn("equity you've built", copy["about_strategy"])
        self.assertEqual(copy["about_badge_text"], "WE WORK FOR HOMEOWNERS")
        self.assertIn("80%", copy["cash_available_access"])
        self.assertIn("home loan actually", copy["make_it_happen_intro"])
        self.assertIn("conventional cash-out", copy["testimonial_primary_text"])
        self.assertNotIn("VA", copy["testimonial_primary_text"])

    def test_conventional_book_context_flags(self):
        ctx = build_print_copy_context(LEVEL_CONVENTIONAL, for_pdf_book=True)
        self.assertTrue(ctx["is_conventional_print"])
        self.assertTrue(ctx["show_homeowners_badge"])
        self.assertTrue(ctx["show_conventional_gather_docs"])
        self.assertFalse(ctx["show_about_flag"])
        self.assertFalse(ctx["show_faq_veterans_image"])

    def test_conventional_rebuttal_context_is_conventional(self):
        """Renamed from test_conventional_rebuttal_context_stays_va, which
        asserted that a Conventional client's rebuttal said VA."""
        ctx = build_print_copy_context(LEVEL_CONVENTIONAL, for_pdf_book=False)
        self.assertEqual(ctx["print_variant"], "conventional")
        self.assertTrue(ctx["is_conventional_print"])

    def test_dscr_copy_uses_property_framing(self):
        copy = get_print_copy(LEVEL_DSCR)
        self.assertEqual(copy["benefit_title"], "DSCR Benefit Analysis")
        self.assertIn("property owners", copy["about_audience"])
        self.assertEqual(copy["non_mortgage_debt_label"], "TOTAL NON-MORTGAGE DEBT")
        self.assertIn("DSCR loan structure", copy["pay_off_high_cost_lead"])
        self.assertIn("property equity", copy["builds_equity_phrase"])
        self.assertIn("DSCR loan specialists", copy["specialists_cta"])

    def test_va_copy_keeps_va_framing(self):
        copy = get_print_copy(1)
        self.assertEqual(copy["benefit_title"], "VA Benefit Analysis")
        self.assertIn("veterans", copy["about_audience"])
        self.assertIn("VA loan", copy["pay_off_high_cost_lead"])

    def test_build_context_flags(self):
        dscr = build_print_copy_context(LEVEL_DSCR)
        self.assertTrue(dscr["is_dscr_print"])
        self.assertTrue(dscr["show_split_mortgage_rows"])
        self.assertFalse(dscr["show_about_flag"])
        self.assertFalse(dscr["show_va_legal_blocks"])

        va = build_print_copy_context(1)
        self.assertFalse(va["is_dscr_print"])
        self.assertTrue(va["show_about_flag"])
        self.assertTrue(va["show_va_legal_blocks"])


class NoHardcodedProgramNameTests(unittest.TestCase):
    """EXSTNGIMPL-337: the guard that was missing.

    `second_letter.html` was created in Nov 2025, two months after the Sept 2025
    FHA pass, and shipped with unguarded "Use your VA Loan" copy because nothing
    stopped it. Four documents were in that state when this ticket was filed.

    This walks every template and fails on a VA literal that is not inside a
    `print_copy` expression or a variant guard. Adding a document no longer
    means remembering the pattern -- the test remembers it.
    """

    # Client-facing templates live here; each exemption below is a decision, not
    # a convenience, and each says why.
    EXEMPT = {
        # IRRRL *is* a VA product. This document is only reachable for level 2.
        "pdf_irrrl.html",
        # Rep-facing portal forms, not client artifacts. "VA Loan Date" is a
        # field label, and both carry <option value="VA">Virginia</option>.
        "user_edit.html",
        "add_new_client.html",
        # Quick Register (Epic 1; replaced the unreleased Quick create): the
        # same rep-facing intake, shortened. It names "VA loan date" as a field
        # the title can fill, tells the REP the program defaults to VA cash-out
        # on VA evidence, and carries the same Virginia option.
        "quick_register.html",
        # Same category, added by EXSTNGIMPL-339: the client-type chip in the
        # action bar and the badge in the client list. Both are portal chrome
        # a REP reads, and both now say "VA Cash-Out" because that ticket split
        # the old single Cash-Out in two. Telling the two apart is the point --
        # a rep who cannot see which one a client is cannot pick correctly, and
        # picking correctly is what keeps VA copy off non-VA clients in the
        # documents this guard actually polices.
        "user_action_buttons.html",
        "user_table_row.html",
    }

    # A quoted client testimonial naming their own VA refinance. Rewording
    # someone's attributed statement is a copywriting and compliance decision,
    # not a code one -- raised with jane on the ticket. Remove this exemption
    # when she supplies per-program testimonials.
    KNOWN_UNRESOLVED = {
        ("one_pagers.html", "exceptional service for my VA refinance"),
    }

    def test_no_client_facing_template_hardcodes_a_program_name(self):
        import pathlib

        va_word = re.compile(r"\bVA\b|\bveteran", re.I)
        # Fine on the line itself: a copy lookup, a variant test, or the
        # Virginia <option> / "VA Loan Date" field label.
        inline_ok = re.compile(
            r"print_copy\.|print_variant\s*==|show_va_|is_dscr_print|"
            r"value=\"VA\"|user\.state|VA Loan Date"
        )
        # Guards that make an enclosing block program-specific. A VA literal
        # inside one of these -- including in its {% else %} branch, which is
        # how the VA fallback is written -- is correct, not a leak.
        block_guard = re.compile(
            r"print_variant|is_dscr_print|is_conventional_print|show_va_legal_blocks|"
            r"show_about_flag|show_faq_veterans_image|show_homeowners_badge|"
            # vaFundingFee earns its place here rather than an EXEMPT entry:
            # va_funding_fee_rate() returns 0.0 for every level that is not
            # VA cash-out or IRRRL, so a truthy fee IS a VA product -- a
            # stricter program test than most names above. Exempting the
            # whole of soft_pull.html would have silenced this guard for a
            # 5,000-line template to admit one row (EXSTNGIMPL-293).
            # is_va_product is exactly client_level in (VA cash-out, IRRRL),
            # computed in the view so the template does not compare levels
            # inline. Admitting bare client_level here would also admit
            # level 3 and 5 blocks and weaken the guard for the whole of
            # soft_pull.html; this names the one program (EXSTNGIMPL-384).
            r"show_\w+_gather_docs|client_type|vaFundingFee|is_va_product|"
            # ISA-07: irrrlNtb (VA's IRRRL net tangible benefit test) is set
            # for level 2 alone and is None for every other product, so a
            # block that tests it is IRRRL-only -- the same reasoning as
            # vaFundingFee. irrrl_ntb is the name the notice partial takes.
            r"irrrlNtb|irrrl_ntb"
        )
        open_if = re.compile(r"\{%\s*if\b[^%]*%\}")
        end_if = re.compile(r"\{%\s*endif\s*%\}")
        # A {% comment %} block is stripped by the template engine and cannot
        # reach a client, so a VA literal inside one is not copy. Skipped
        # rather than reworded around: notes explaining WHY a block is
        # VA-only have to be able to say "VA". HTML comments are deliberately
        # NOT skipped -- those do ship, inside the rendered document.
        open_comment = re.compile(r"\{%\s*comment\b[^%]*%\}")
        end_comment = re.compile(r"\{%\s*endcomment\s*%\}")

        offenders = []
        for path in sorted(pathlib.Path("templates").rglob("*.html")):
            if path.name in self.EXEMPT:
                continue
            # Stack of booleans: does each open {% if %} test a variant?
            stack = []
            in_comment = False
            for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
                if in_comment:
                    if end_comment.search(line):
                        in_comment = False
                    continue
                # A comment opened and closed on one line: drop just that
                # span, so the rest of the line is still inspected.
                line = re.sub(
                    r"\{%\s*comment\b[^%]*%\}.*?\{%\s*endcomment\s*%\}", "", line
                )
                if open_comment.search(line):
                    in_comment = True
                    continue
                for tag in open_if.finditer(line):
                    stack.append(bool(block_guard.search(tag.group(0))))
                for _ in end_if.finditer(line):
                    if stack:
                        stack.pop()
                if not va_word.search(line) or inline_ok.search(line):
                    continue
                if any(stack):  # inside a program-specific block
                    continue
                if any(
                    path.name == f and frag in line for f, frag in self.KNOWN_UNRESOLVED
                ):
                    continue
                offenders.append(f"{path}:{n}: {line.strip()[:100]}")

        self.assertEqual(
            offenders,
            [],
            "hardcoded VA copy — route it through print_copy:\n" + "\n".join(offenders),
        )


class MarkupKeysNeedSafeTests(unittest.TestCase):
    """A copy key carrying markup must be rendered with `|safe`.

    Written because moving one_pagers' officer bio into `print_copy.george_bio`
    escaped its `<br>` and put a literal "&lt;br&gt;" in front of the client --
    a defect the swap introduced and only a rendered check caught. The existing
    HTML-bearing keys (snapshot_page_disclaimer, cash_page_disclaimer,
    yearly_equity_intro) were already piped through `|safe`; this stops the next
    one being forgotten.
    """

    def test_keys_containing_markup_are_rendered_safe(self):
        import pathlib

        from sales_app.print_copy import _COPY_PACKS

        markup_keys = {
            key
            for pack in _COPY_PACKS.values()
            for key, value in pack().items()
            if isinstance(value, str) and "<" in value
        }
        self.assertTrue(markup_keys, "expected some keys to carry markup")

        offenders = []
        for path in sorted(pathlib.Path("templates").rglob("*.html")):
            text = path.read_text(errors="replace")
            for key in markup_keys:
                for match in re.finditer(
                    r"\{\{\s*print_copy\." + re.escape(key) + r"\s*([^}]*)\}\}", text
                ):
                    if "safe" not in match.group(1):
                        line = text[: match.start()].count("\n") + 1
                        offenders.append(
                            f"{path}:{line}: print_copy.{key} without |safe"
                        )

        self.assertEqual(
            offenders,
            [],
            "markup-bearing copy keys rendered without |safe (the client sees "
            "&lt;br&gt;):\n" + "\n".join(offenders),
        )


class CopyContextReachesEveryTemplateTests(unittest.TestCase):
    """A template that guards on print_variant must be given one.

    Found on 2026-09-10, in this ticket's own work. `book_email_template.html`
    was fixed to render its "VA Credit Analysts" line only for VA clients:

        {% if print_variant == 'va' %}VA {% endif %}Credit Analysts

    ...but `generate_book_email_view` never built the copy context, so
    `print_variant` was simply undefined. Django resolves an unknown variable
    in `{% if %}` to falsy, so the branch was False for EVERY client -- and
    the guard silently stripped the VA wording from actual VA borrowers, which
    is the opposite of jane's rule ("VA should see VA version, non-VA should
    see non-VA version"). A guard on an unset variable is not a guard, and it
    fails in the direction nobody notices: no exception, no missing key, just
    quiet wrong copy.

    This walks views.py and pins the invariant: if a function renders a
    template that reads the copy system, that function must build the copy
    context. Structural rather than rendered, because the failure is an
    ABSENCE -- there is no output to assert on.
    """

    # Anything that resolves per-program copy or a per-program flag.
    COPY_SYSTEM = re.compile(
        r"print_copy\.|print_variant|is_dscr_print|is_conventional_print|"
        r"show_va_legal_blocks|show_about_flag|show_faq_veterans_image|"
        r"show_homeowners_badge|show_\w+_gather_docs|show_split_mortgage_rows"
    )
    BUILDERS = ("prepare_book_context", "build_print_copy_context")

    def _templates_needing_context(self):
        """Top-level template names whose own file, or any partial they
        include, reads the copy system."""
        import pathlib

        root = pathlib.Path("templates")
        needs = set()
        for path in root.rglob("*.html"):
            text = path.read_text(errors="replace")
            if self.COPY_SYSTEM.search(text):
                needs.add(path.name)
        # An include inherits its parent's context, so a parent that pulls in
        # a copy-system partial needs the context too.
        for _ in range(4):  # include chains are shallow; iterate to closure
            for path in root.rglob("*.html"):
                text = path.read_text(errors="replace")
                if path.name in needs:
                    continue
                if any(f'"{name}"' in text or f"'{name}'" in text for name in needs):
                    needs.add(path.name)
        return needs

    def test_every_view_rendering_such_a_template_builds_the_context(self):
        import ast
        import pathlib

        needs = self._templates_needing_context()
        # Sanity: if this set ever empties, the test stops asserting anything.
        self.assertIn("pdf_book.html", needs)
        self.assertIn("book_email_template.html", needs)

        source = pathlib.Path("sales_app/views.py").read_text()
        tree = ast.parse(source)

        offenders = []
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            body = ast.get_source_segment(source, node) or ""
            rendered = {
                name for name in needs if f'"{name}"' in body or f"'{name}'" in body
            }
            if not rendered:
                continue
            if any(builder in body for builder in self.BUILDERS):
                continue
            offenders.append(f"{node.name}() renders {sorted(rendered)}")

        self.assertEqual(
            offenders,
            [],
            "these views render per-program copy without building it, so "
            "every {% if print_variant %} in those templates is silently "
            "False:\n" + "\n".join(offenders),
        )


class NoSilentEmailInheritanceTests(unittest.TestCase):
    """A new email key may not reach the other packs by deepcopy alone.

    Zaur, reviewing EXSTNGIMPL-337: `email_process_impact` and
    `email_escrow_note` were added to `_va_copy()`, overridden in
    `_dscr_copy()`, and left alone in `_fha_copy()` and `_conventional_copy()`
    -- "so they silently inherit the VA versions verbatim".

    He was right about the mechanism. The *output* happened to be correct,
    because jane's Conventional email carries those two sentences word for
    word as VA's and she put FHA with Conventional -- but nothing in the file
    said so, and "correct by decision" read exactly like "nobody looked".

    That is this ticket's own root cause in miniature. From his root-cause
    comment: VA became the catch-all because each new loan type was carved out
    as an exception and everything else fell through. A key added to
    `_va_copy()` inherits that habit for free.

    So each pack now names its value, and this test keeps it that way: every
    `email_*` key must appear literally in every pack's own source. It is
    deliberately scoped to `email_*` and not to all 62 keys -- jane reviewed
    the 28 inherited ones on 2026-09-10 and confirmed they are program-neutral,
    so demanding declarations there would be churn, not safety.
    """

    PACKS = ("_va_copy", "_fha_copy", "_dscr_copy", "_conventional_copy")

    @staticmethod
    def _pack_source(name):
        import inspect

        from sales_app import print_copy

        return inspect.getsource(getattr(print_copy, name))

    def _email_keys(self):
        from sales_app.client_types import LEVEL_CASHOUT

        return sorted(
            k for k in get_print_copy(LEVEL_CASHOUT) if k.startswith("email_")
        )

    def test_there_are_email_keys_to_check(self):
        # If the prefix ever changes, every assertion below passes vacuously.
        self.assertEqual(
            self._email_keys(), ["email_escrow_note", "email_process_impact"]
        )

    def test_every_pack_states_every_email_key(self):
        missing = [
            f"{pack} does not set {key}"
            for pack in self.PACKS
            for key in self._email_keys()
            if f'"{key}"' not in self._pack_source(pack)
        ]
        self.assertEqual(
            missing,
            [],
            "these packs would take the VA wording by deepcopy without anyone "
            "choosing it -- set the key explicitly, to the shared constant if "
            "the text is genuinely the same:\n" + "\n".join(missing),
        )

    def test_the_shared_sentences_are_defined_once(self):
        """Three packs share the text; only one copy of it may exist.

        The other way to satisfy the test above is to paste the sentence into
        each pack, which trades a silent-inheritance bug for a drift bug: jane
        changes the wording, someone updates two of the three.
        """
        from pathlib import Path

        from django.conf import settings

        source = Path(settings.BASE_DIR, "sales_app", "print_copy.py").read_text()
        for fragment in (
            "ensuring minimal impact on your daily schedule.",
            "In addition to your cash-out proceeds, you will receive a full escrow ",
        ):
            with self.subTest(fragment=fragment[:40]):
                self.assertEqual(source.count(fragment), 1, fragment)

    def test_dscr_still_says_something_different(self):
        """The keys exist because DSCR needed its own. Guard that they earn it."""
        from sales_app.client_types import LEVEL_CASHOUT, LEVEL_DSCR

        va = get_print_copy(LEVEL_CASHOUT)
        dscr = get_print_copy(LEVEL_DSCR)
        for key in self._email_keys():
            with self.subTest(key=key):
                self.assertNotEqual(dscr[key], va[key])
        self.assertIn("tenants", dscr["email_process_impact"])

    def test_fha_and_conventional_match_what_jane_wrote(self):
        from sales_app.client_types import (
            LEVEL_CASHOUT,
            LEVEL_CONVENTIONAL,
            LEVEL_FHA,
            LEVEL_HELOC,
            LEVEL_PURCHASE,
        )

        va = get_print_copy(LEVEL_CASHOUT)
        # HELOC, Purchase and NULL reach this through the Conventional pack.
        for level in (LEVEL_FHA, LEVEL_CONVENTIONAL, LEVEL_HELOC, LEVEL_PURCHASE, None):
            pack = get_print_copy(level)
            for key in self._email_keys():
                with self.subTest(level=level, key=key):
                    self.assertEqual(pack[key], va[key])


class IrrrlIsNotJustVaTests(unittest.TestCase):
    """EXSTNGIMPL-290: the second letter's cover page differs for an IRRRL.

    LEVEL_CASHOUT and LEVEL_IRRRL both resolve to the "va" copy pack, which is
    correct -- an IRRRL refinances a VA loan, and every word of the pack holds
    for both. So every `show_*` flag answers the same for the two, and none of
    them can carry a difference that is about the LEVEL rather than the
    program. `is_irrrl` is that flag.

    The trap this guards: writing the cover switch against `print_variant ==
    "va"` or `show_about_flag`, which would put the IRRRL cover on VA cash-out
    clients too.
    """

    def test_only_level_two_is_an_irrrl(self):
        self.assertTrue(is_irrrl_level(LEVEL_IRRRL))
        for other in (LEVEL_CASHOUT, LEVEL_FHA, LEVEL_DSCR, LEVEL_CONVENTIONAL):
            with self.subTest(level=other):
                self.assertFalse(is_irrrl_level(other))

    def test_an_unreadable_level_is_not_an_irrrl(self):
        """Same rule as is_dscr_level: unknown is not a claim."""
        for junk in (None, "", "IRRRLS", "abc", [], {}):
            with self.subTest(level=junk):
                self.assertFalse(is_irrrl_level(junk))

    def test_the_two_va_levels_share_a_pack_but_not_this_flag(self):
        cashout = build_print_copy_context(LEVEL_CASHOUT)
        irrrl = build_print_copy_context(LEVEL_IRRRL)

        # Same pack, same every variant-derived flag...
        self.assertEqual(cashout["print_variant"], irrrl["print_variant"])
        self.assertEqual(cashout["print_copy"], irrrl["print_copy"])
        for flag in (
            "show_about_flag",
            "show_faq_veterans_image",
            "show_va_legal_blocks",
            "is_dscr_print",
            "is_conventional_print",
        ):
            with self.subTest(flag=flag):
                self.assertEqual(cashout[flag], irrrl[flag])

        # ...and this is the one that separates them.
        self.assertFalse(cashout["is_irrrl"])
        self.assertTrue(irrrl["is_irrrl"])

    def test_every_level_gets_the_flag(self):
        """Absent would read as falsy in a template, which is the same as
        False -- but silently. Assert it is always present."""
        for level in (
            None,
            LEVEL_CASHOUT,
            LEVEL_IRRRL,
            LEVEL_FHA,
            LEVEL_DSCR,
            LEVEL_CONVENTIONAL,
            99,
        ):
            with self.subTest(level=level):
                self.assertIn("is_irrrl", build_print_copy_context(level))


class IrrrlFirstYearImpactTests(unittest.TestCase):
    """EXSTNGIMPL-290: the IRRRL letter's third headline figure.

    Vlad set the definition on 2026-10-15 -- a year of the payment reduction
    plus the cash returned at closing -- after the design's own mock was found
    not to reconcile: $14,171 beside a $208 reduction and $11,299 of cash
    implies $239/mo, so the figure in the comp is illustrative rather than a
    formula to read off.

    Built from two figures pdf_irrrl.html already prints, so nothing new is
    asserted about the client.
    """

    def _impact(self, reduction, cash):
        """services.py's own function, not a copy of the arithmetic.

        This used to re-type `reduction * 12 + cash`, which passes whatever
        services does and so proved nothing about the figure the letter
        prints. EXSTNGIMPL-290 review.
        """
        from sales_app.services import first_year_financial_impact_irrrl

        return first_year_financial_impact_irrrl(reduction, cash)

    def test_it_is_a_year_of_the_reduction_plus_the_cash(self):
        self.assertAlmostEqual(self._impact(208.0, 11299.0), 13795.0, places=2)

    def test_a_missing_reduction_counts_as_no_saving(self):
        """None is not an error here: it is a year of nothing, plus the cash."""
        self.assertAlmostEqual(self._impact(None, 11299.0), 11299.0, places=2)

    def test_a_negative_reduction_makes_it_smaller_not_floored(self):
        """205287's real shape: the reduction is -$28.26.

        The figure is NOT floored in services -- a year of a worse payment is
        genuinely less money -- because the letter gates what it shows. A
        floor here would print a confident number for a client it does not
        hold for.
        """
        impact = self._impact(-28.255057972365194, 10268.660581029315)
        self.assertAlmostEqual(impact, 9929.60, places=1)
        self.assertLess(impact, 10268.660581029315)

    def test_the_cash_at_closing_can_outweigh_a_worse_payment(self):
        """Why the letter cannot gate on this total alone.

        205287 again: the payment is $28.26 WORSE every month, and the figure
        is still +$9,929.60, because five escrows and two deferred payments
        dwarf a year of the difference. A card that gates on the total prints
        "$9,930 -- payment savings + liquidity" for a client whose payment
        went up, beside a timeline that says "No benefit" about that same
        payment. Hence the reduction gate in both templates.
        """
        impact = self._impact(-28.255057972365194, 10268.660581029315)
        self.assertGreater(impact, 0)
