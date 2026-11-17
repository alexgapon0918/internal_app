"""The five envelopes and the one-pagers are offered to VA clients only.

EXSTNGIMPL-337. jane, 2026-09-10, asked for these hidden for non-VA clients,
menu-only. The set is the ENVELOPES, not the letters: all five envelopes --
Book, PullOut, Postcard #1, Legal Page, Postcard #2 -- plus the one-pagers.

Three things these tests pin down, because each is a decision someone could
reasonably undo by accident:

1. WHICH items. Every LETTER stays. Book, Short Book, PullOut, both postcards
   and the legal page "go according to levels", so a non-VA client keeps all
   of them and loses only the envelopes that would carry them. An earlier pass
   had this the other way round -- gating the postcards and the legal page and
   keeping two envelopes -- so the direction is worth asserting explicitly.
2. MENU-ONLY. The views are deliberately NOT gated. A rep with a saved URL can
   still open the page, the same way Spread Small and Spread Big's neighbours
   are hidden today. A future reader who "finishes the job" by adding a
   decorator would be changing jane's decision, not completing it.
3. The restriction is NOT about content. The letters and one-pagers became
   program-aware in 1af42b0 -- a HELOC client's one-pager says "home loan" --
   and the envelopes never carried program wording at all; they are addressing
   and branding. The restriction is a product choice pending per-program
   versions.

Rendered through the real template rather than asserted on its source: the
gate is one {% if %} wrapping seven items, and a source check would pass just
as happily if the block were emitted empty or the filter silently returned
None for every level.
"""

import re

from django.template import Context, Template
from django.test import SimpleTestCase

from sales_app.client_types import (
    LEVEL_CASHOUT,
    LEVEL_CONVENTIONAL,
    LEVEL_DSCR,
    LEVEL_FHA,
    LEVEL_HELOC,
    LEVEL_IRRRL,
    LEVEL_PURCHASE,
    offers_va_only_materials,
)

VA_LEVELS = (LEVEL_CASHOUT, LEVEL_IRRRL)
NON_VA_LEVELS = (LEVEL_FHA, LEVEL_HELOC, LEVEL_DSCR, LEVEL_CONVENTIONAL,
                 LEVEL_PURCHASE, None)

# Purchase (7) is a special case that predates this ticket: the template drops
# the Marketing and Book-Email menus for it entirely, because Purchase clients
# are portal-only with no book, dashboard or rebuttals (client_types module
# docstring). It belongs in NON_VA_LEVELS for the predicate -- it must not get
# postcards -- but not in the "keeps everything else" checks, where there IS
# nothing else. Kept separate rather than dropped so the exclusion stays
# visible and gets its own assertion below.
LEVELS_WITH_A_MARKETING_MENU = tuple(
    level for level in NON_VA_LEVELS if level != LEVEL_PURCHASE
)

# Menu labels, exactly as a rep reads them.
GATED = ("Book Envelope", "PullOut Envelope", "Postcard #1 Envelope",
         "Legal Page Envelope", "Postcard #2 Envelope", "One Pagers")
ALWAYS = ("Book", "Rebuttal", "PullOut", "Postcard #1",
          "Legal Page", "Postcard #2", "QR Code", "Main Email", "Book Email",
          "Spread Big", "PDF Preview")

# EXSTNGIMPL-288. jane: "let's strip the long book from DSCR clients, only
# leave updated DSCR book available". So "Book" is in ALWAYS -- every level has
# one, the DSCR level's just points somewhere else -- and "Short Book" is the
# item DSCR alone loses. One item fewer means one divider fewer, which is why
# the separator count below is not uniform across non-VA levels.
SHORT_BOOK_LEVELS = tuple(
    level for level in LEVELS_WITH_A_MARKETING_MENU if level != LEVEL_DSCR
)


class StubUser:
    user_id = 4242


def _menu(level):
    """The action bar as rendered for a client at `level`.

    The template gates on permissions too, so the stub grants everything: this
    file is about the level rule, and a missing permission would hide the whole
    dropdown and make every assertion below vacuously pass.
    """
    template = Template(
        "{% include 'user_action_buttons.html' %}"
    )
    return template.render(Context({
        "user": StubUser(),
        "client_level": level,
        "perms": {"auth_app": _AllPerms()},
    }))


class _AllPerms(dict):
    def __getitem__(self, key):
        return True

    def __contains__(self, key):
        return True


class PredicateTests(SimpleTestCase):
    def test_va_levels_get_the_materials(self):
        for level in VA_LEVELS:
            self.assertTrue(offers_va_only_materials(level), level)

    def test_no_other_level_does(self):
        for level in NON_VA_LEVELS:
            self.assertFalse(offers_va_only_materials(level), level)

    def test_a_string_level_still_resolves(self):
        # client_level comes off a managed=False column; "1" happens.
        self.assertTrue(offers_va_only_materials("1"))
        self.assertFalse(offers_va_only_materials("6"))

    def test_junk_is_not_va(self):
        for level in ("", "cashout", [], {}, object()):
            self.assertFalse(offers_va_only_materials(level), level)


class MenuTests(SimpleTestCase):
    def test_a_va_client_sees_everything(self):
        for level in VA_LEVELS:
            menu = _menu(level)
            for label in GATED + ALWAYS:
                with self.subTest(level=level, label=label):
                    self.assertIn(f">{label}</a>", menu)

    def test_a_non_va_client_loses_exactly_the_six(self):
        for level in NON_VA_LEVELS:
            menu = _menu(level)
            for label in GATED:
                with self.subTest(level=level, label=label):
                    self.assertNotIn(f">{label}</a>", menu)

    def test_a_non_va_client_keeps_every_letter(self):
        # The failure this catches: gating a LETTER. Every letter goes by
        # level, so hiding one takes a working document off a rep for ~10% of
        # clients and fixes nothing.
        for level in LEVELS_WITH_A_MARKETING_MENU:
            menu = _menu(level)
            for label in ALWAYS:
                with self.subTest(level=level, label=label):
                    self.assertIn(f">{label}</a>", menu)

    def test_short_book_survives_everywhere_except_dscr(self):
        for level in SHORT_BOOK_LEVELS:
            with self.subTest(level=level):
                self.assertIn(">Short Book</a>", _menu(level))
        self.assertNotIn(">Short Book</a>", _menu(LEVEL_DSCR))

    def test_no_stray_separators_are_left_behind(self):
        # The envelopes are interleaved with the letters, so each guard has to
        # swallow the divider AHEAD of it. Get that wrong and a non-VA menu
        # renders doubled rules between the letters and a dangling one at the
        # bottom. Counting is the check: six items hidden, six dividers gone.
        va = _menu(LEVEL_CASHOUT).count("dropdown-divider")
        for level in SHORT_BOOK_LEVELS:
            with self.subTest(level=level):
                self.assertEqual(_menu(level).count("dropdown-divider"), va - 6)
        # DSCR drops Short Book too, so it is one item and one rule lighter.
        self.assertEqual(_menu(LEVEL_DSCR).count("dropdown-divider"), va - 7)

    def test_no_two_separators_ever_sit_together(self):
        # The visual symptom of the bug above, asserted directly.
        for level in (LEVEL_CASHOUT,) + LEVELS_WITH_A_MARKETING_MENU:
            with self.subTest(level=level):
                collapsed = " ".join(_menu(level).split())
                self.assertNotIn(
                    '<div class="dropdown-divider"></div> '
                    '<div class="dropdown-divider"></div>',
                    collapsed,
                )


class PurchaseClientTests(SimpleTestCase):
    """Purchase keeps the behaviour it had before this ticket: no marketing.

    Here so that the exclusion above is asserted rather than assumed. If a
    later change gave Purchase a Marketing menu, the postcard rule would have
    to be re-checked against it, and this test is what says so.
    """

    def test_purchase_gets_no_marketing_menu_at_all(self):
        menu = _menu(LEVEL_PURCHASE)
        for label in ("Book", "Short Book", "Rebuttal", "PullOut") + GATED:
            with self.subTest(label=label):
                self.assertNotIn(f">{label}</a>", menu)

    def test_purchase_still_gets_the_portal_only_actions(self):
        menu = _menu(LEVEL_PURCHASE)
        self.assertIn(">Main Email</a>", menu)
        self.assertIn("Property Data", menu)


class MenuOnlyTests(SimpleTestCase):
    """The pages stay reachable. jane asked for menu-only, in those words."""

    def test_no_view_is_gated_on_the_postcard_rule(self):
        from pathlib import Path

        from django.conf import settings

        source = Path(settings.BASE_DIR, "sales_app", "views.py").read_text()
        for name in ("offers_va_only_materials", "holds_va_loan"):
            self.assertNotIn(
                name,
                source,
                f"{name} in views.py means the pages are being blocked, not "
                f"hidden -- jane asked for menu-only on 2026-09-10",
            )


class DscrBookTests(SimpleTestCase):
    """EXSTNGIMPL-288. jane, 2026-09-17: "let's strip the long book from DSCR
    clients, only leave updated DSCR book available", confirmed as one book,
    not two.

    The label stays "Book" for every level, so a label-only assertion would
    pass whichever page it opened. These check the URL.
    """

    def _book_hrefs(self, level):
        menu = _menu(level)
        return re.findall(r'href="([^"]+)"[^>]*>Book</a>', menu)

    def test_a_dscr_client_gets_the_dscr_book(self):
        self.assertEqual(self._book_hrefs(LEVEL_DSCR), ["/user/4242/pdf_dscr_book/"])

    def test_every_other_level_keeps_the_general_book(self):
        for level in SHORT_BOOK_LEVELS + VA_LEVELS:
            with self.subTest(level=level):
                self.assertEqual(self._book_hrefs(level), ["/user/4242/pdf_book/"])

    def test_a_dscr_client_is_offered_exactly_one_book(self):
        """The point of the change: one Book, not Book plus Short Book."""
        menu = _menu(LEVEL_DSCR)
        self.assertEqual(menu.count('>Book</a>'), 1)
        self.assertEqual(menu.count('>Short Book</a>'), 0)

    def test_the_general_book_pages_stay_reachable(self):
        """Menu-only, like the VA gate. A rep with a saved URL can still open
        the long book for a DSCR client -- nothing here gates the view."""
        from sales_app import views
        for name in ("generate_pdf_book", "generate_pdf_short_book"):
            view = getattr(views, name)
            self.assertFalse(
                any("dscr" in str(c).lower() for c in
                    getattr(view, "__wrapped__", view).__code__.co_names),
                f"{name} looks level-gated; the decision was menu-only",
            )
