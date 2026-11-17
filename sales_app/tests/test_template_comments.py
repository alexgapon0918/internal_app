"""A Django `{# #}` comment is one line only. Multi-line ones print.

`{# ... #}` is matched by a regex that does not span newlines, so a comment
written across two lines is not a comment: the engine renders it, and the note
you wrote for the next developer goes out on a client's PDF.

This has happened twice in production templates. `pdf.component.html` carried
an internal note -- "78 of 80 sampled clients ... $226,086" -- into the client
book (EXSTNGIMPL-325), and the second letter's page 4 printed a note about a
CSS margin (EXSTNGIMPL-290).

`{% comment %} ... {% endcomment %}` is the multi-line form and is unaffected.
The rule is only about `{# #}`.

Source, not rendered, on purpose: a template that is never rendered by another
test would slip through, and the defect is visible in the source.
"""

import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

TEMPLATES = Path(settings.BASE_DIR) / "templates"

#: `{#` with no closing `#}` on the same line. Django will not treat it as a
#: comment, so everything up to the eventual `#}` renders.
UNCLOSED = re.compile(r"\{#(?![^\n]*#\})")


def _offenders():
    found = []
    for path in sorted(TEMPLATES.rglob("*.html")):
        try:
            text = path.read_text()
        except UnicodeDecodeError:
            continue  # binary-ish fixture, not a template we author
        for number, line in enumerate(text.splitlines(), start=1):
            if UNCLOSED.search(line):
                found.append(
                    f"{path.relative_to(TEMPLATES)}:{number}: {line.strip()[:70]}"
                )
    return found


class CommentsDoNotReachTheReaderTests(SimpleTestCase):
    def test_no_template_opens_a_comment_it_does_not_close(self):
        offenders = _offenders()
        self.assertEqual(
            offenders,
            [],
            "a {# #} comment must open and close on one line, or Django "
            "renders it -- use {% comment %}/{% endcomment %} instead:\n  "
            + "\n  ".join(offenders),
        )

    def test_the_check_catches_the_shape_it_is_for(self):
        """Guards the regex: a passing suite should mean the rule holds, not
        that the pattern stopped matching."""
        self.assertTrue(UNCLOSED.search("{# opened here"))
        self.assertTrue(UNCLOSED.search("    {# a note that runs on"))
        self.assertFalse(UNCLOSED.search("{# closed on the same line #}"))
        self.assertFalse(UNCLOSED.search("{% comment %}"))
        # Two on one line, both closed.
        self.assertFalse(UNCLOSED.search("{# one #} and {# two #}"))
