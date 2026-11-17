"""A rep must be able to see which rows a credit report stands behind.

EXSTNGIMPL-341. jane, 2026-09-15, on how far a household pull should overwrite
the individual data: "you can mark manual input and verified input -- so the
rep can tick or untick them."

That answer replaces deletion with judgement, which is why nothing here
deletes. The tick is the include/exclude control every row already has; what
was missing is the half that tells the rep which is which before they use it.

THREE states, though jane named two. Production on 2026-09-15:

    source            rows    carrying a vendor token
    (null)          11,364                          0
    prefi              479                        479
    manual              35                          0
    prefi_property       1                          1

The 11,364 predate provenance being recorded. "Manual" would be false -- nobody
typed them in the portal. "Verified" would be worse: it asserts a credit report
backs a figure that has none, and that is the one direction a rep must never be
misled in. They render no marker at all, the same way _provenance_dot renders
nothing for an untracked field.
"""

from django.test import SimpleTestCase

from sales_app.models import SoftPullEntry
from sales_app.softpull_origin import (
    MANUAL,
    UNKNOWN,
    VERIFIED,
    entry_origin,
    entry_origin_label,
)


def _entry(**kwargs):
    return SoftPullEntry(**kwargs)


class OriginTests(SimpleTestCase):
    def test_a_pulled_row_is_verified(self):
        self.assertEqual(
            entry_origin(_entry(client_token="prefi_abc", source="prefi")), VERIFIED
        )

    def test_a_token_alone_is_enough(self):
        """The token is issued by the pull and is what makes a re-pull
        idempotent, so it is evidence in its own right."""
        self.assertEqual(entry_origin(_entry(client_token="prefi_abc")), VERIFIED)

    def test_the_property_path_counts_as_verified(self):
        self.assertEqual(
            entry_origin(_entry(source="prefi_property", client_token="t")), VERIFIED
        )

    def test_a_rep_typed_row_is_manual(self):
        self.assertEqual(entry_origin(_entry(source="manual")), MANUAL)

    def test_a_legacy_row_is_neither(self):
        """11,364 of these. Claiming either would be a lie."""
        self.assertEqual(entry_origin(_entry()), UNKNOWN)
        self.assertEqual(entry_origin(_entry(source="")), UNKNOWN)
        self.assertEqual(entry_origin(_entry(source=None)), UNKNOWN)

    def test_evidence_beats_the_label(self):
        """A row carrying both: the token is evidence, source is a label."""
        self.assertEqual(
            entry_origin(_entry(client_token="prefi_abc", source="manual")), VERIFIED
        )

    def test_an_unrecognised_source_is_unknown_not_manual(self):
        self.assertEqual(entry_origin(_entry(source="imported_2024")), UNKNOWN)

    def test_case_and_padding_do_not_matter(self):
        self.assertEqual(entry_origin(_entry(source="  Manual ")), MANUAL)
        self.assertEqual(entry_origin(_entry(source="PREFI")), VERIFIED)

    def test_dict_rows_work_too(self):
        """The household page passes rows through entry_as_dict."""
        self.assertEqual(entry_origin({"client_token": "t"}), VERIFIED)
        self.assertEqual(entry_origin({"source": "manual"}), MANUAL)
        self.assertEqual(entry_origin({}), UNKNOWN)

    def test_none_is_unknown_not_a_crash(self):
        self.assertEqual(entry_origin(None), UNKNOWN)


class LabelTests(SimpleTestCase):
    def test_the_two_marked_states_have_words(self):
        self.assertEqual(entry_origin_label(_entry(client_token="t")), "Verified")
        self.assertEqual(entry_origin_label(_entry(source="manual")), "Manual")

    def test_an_unknown_row_has_nothing_to_say(self):
        self.assertEqual(entry_origin_label(_entry()), "")

    def test_no_label_names_a_source(self):
        """EXSTNGIMPL-315 carries George Kartozia's instruction that provenance
        must not reveal where data comes from. "Manual" and "Verified" say
        whether a human keyed the row, never which bureau or vendor produced
        it -- keep it that way."""
        from sales_app.softpull_origin import LABELS

        forbidden = ("prefi", "experian", "equifax", "transunion", "bureau",
                     "vendor", "credit report")
        for label in LABELS.values():
            for word in forbidden:
                with self.subTest(label=label, word=word):
                    self.assertNotIn(word, label.lower())


class MarkerRenderTests(SimpleTestCase):
    """The chip itself, rendered."""

    def _render(self, entry):
        from django.template.loader import render_to_string

        return render_to_string(
            "partials/_softpull_origin_marker.html", {"entry": entry}
        ).strip()

    def test_a_verified_row_is_marked(self):
        html = self._render(_entry(client_token="prefi_abc"))
        self.assertIn("Verified", html)
        self.assertIn("softpull-origin--verified", html)

    def test_a_manual_row_is_marked(self):
        html = self._render(_entry(source="manual"))
        self.assertIn("Manual", html)
        self.assertIn("softpull-origin--manual", html)

    def test_an_unknown_row_renders_nothing(self):
        """Not an empty chip, not a grey one -- nothing. An empty element would
        still occupy the lane and read as a state."""
        self.assertEqual(self._render(_entry()), "")

    def test_the_marker_is_on_every_persisted_row_in_the_page(self):
        """Every server-rendered entry row, in every accordion.

        An earlier version of this test counted `soft-pull-account-name`
        sites instead. HELOC, 2nd-mortgage and student rows do not carry that
        class -- they label themselves differently -- so the test could not
        see the four rows that were in fact missing the marker, and passed.
        Anchor on the row itself, which every category does share.
        """
        from pathlib import Path

        from django.conf import settings

        source = Path(settings.BASE_DIR, "templates", "soft_pull.html").read_text()
        lines = source.splitlines()

        unmarked = []
        for i, line in enumerate(lines):
            if 'data-entry-id="{{ entry.id }}"' not in line:
                continue
            block = "\n".join(lines[i:i + 12])
            if "_softpull_origin_marker.html" not in block:
                unmarked.append(i + 1)

        self.assertEqual(
            unmarked, [], f"soft_pull.html rows with no origin marker: {unmarked}"
        )
        # The two JS-built name columns carry it through the helper instead.
        self.assertIn("softPullOriginMarker(row)", source)

    def test_every_accordion_renders_the_marker(self):
        """Guards the gap by category rather than by count: a new accordion
        added without the marker fails here even if every existing one has it.
        """
        import re
        from pathlib import Path

        from django.conf import settings

        source = Path(settings.BASE_DIR, "templates", "soft_pull.html").read_text()
        lines = source.splitlines()
        heads = [
            (i, m.group(1))
            for i, line in enumerate(lines)
            if (m := re.search(r'id="accordion([A-Z]\w*)"', line))
        ]
        self.assertTrue(heads, "no accordions found -- the page was restructured")
        heads.append((len(lines), "END"))

        missing = [
            name
            for (start, name), (end, _) in zip(heads, heads[1:])
            if "_softpull_origin_marker.html" not in "\n".join(lines[start:end])
        ]
        self.assertEqual(missing, [], f"accordions with no origin marker: {missing}")

    def test_a_hand_added_row_declares_itself_manual_in_the_dom(self):
        """Otherwise it carries no origin until the next reload, and the marker
        would read it as unknown -- which means something else entirely."""
        from pathlib import Path

        from django.conf import settings

        source = Path(settings.BASE_DIR, "templates", "soft_pull.html").read_text()
        self.assertIn("newRow.dataset.source = 'manual';", source)


class TheBadgeSurvivesAnInlineEditTests(SimpleTestCase):
    """The row must carry enough for the JS to rebuild its own badge.

    saveAccordionRow() rewrites the name column after an inline edit and calls
    softPullOriginMarker(row), which reads dataset.source and
    dataset.clientToken. _softpull_prefi_attrs.html used to emit data-source
    only inside {% if entry.client_token %} -- so a manual row, which has no
    token by definition, carried neither. Its "Manual" badge rendered on load
    and then vanished the moment a rep edited the row, until the next reload.
    """

    def _attrs(self, entry):
        from django.template.loader import render_to_string

        return render_to_string(
            "partials/_softpull_prefi_attrs.html", {"entry": entry}
        )

    def test_a_manual_row_carries_its_source(self):
        html = self._attrs(_entry(source="manual"))
        self.assertIn('data-source="manual"', html)

    def test_a_manual_row_still_carries_no_token(self):
        """The Pre-Fi dedup selects on [data-client-token]. Emitting a token
        for a manual row would put it in that set and let the next pull treat
        it as an already-seen vendor account."""
        html = self._attrs(_entry(source="manual"))
        self.assertNotIn("data-client-token", html)

    def test_a_vendor_row_keeps_both(self):
        html = self._attrs(_entry(source="prefi", client_token="prefi_abc"))
        self.assertIn('data-source="prefi"', html)
        self.assertIn('data-client-token="prefi_abc"', html)

    def test_an_untracked_row_carries_neither(self):
        """11,364 rows predate provenance. They must stay unlabelled in the
        DOM too, or the JS would have something to read and would claim one."""
        html = self._attrs(_entry())
        self.assertNotIn("data-source", html)
        self.assertNotIn("data-client-token", html)

    def test_the_js_and_python_rules_agree_on_what_the_dom_now_carries(self):
        """Both sides decide Manual/Verified from the same two facts. If the
        template stops emitting one of them, the badge the page rebuilds stops
        matching the badge the server rendered."""
        from pathlib import Path

        from django.conf import settings

        source = Path(settings.BASE_DIR, "templates", "soft_pull.html").read_text()
        self.assertIn("dataset.source", source)
        self.assertIn("dataset.clientToken", source)
