"""A {# #} that spans lines is not a comment, and prints onto the page.

EXSTNGIMPL-377. Django's tag_re is not DOTALL, so `{# ... #}` is only a
comment when it opens and closes on ONE line. Spanning lines, it is literal
text.

This is not hypothetical: a ten-line {# #} written for EXSTNGIMPL-359 reached
main and beanstalk, and rendered its own text -- the ticket number, "78 of 80
sampled clients" and "$226,086" -- into the client-facing PDF. user_detail.html
already carried a comment warning about exactly this trap, which is how often
it catches people.

The rule is cheap to check mechanically, so it is checked here rather than
left to review.
"""

import os
import re
import unittest

from django.test import SimpleTestCase

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TEMPLATES = os.path.join(REPO, "templates")

#: `{#` with no closing `#}` before the end of its line.
_UNCLOSED = re.compile(r"\{#(?:(?!#\}).)*$")


def _template_files():
    for root, _dirs, files in os.walk(TEMPLATES):
        for name in files:
            if name.endswith(".html"):
                yield os.path.join(root, name)


class TemplateCommentsStayOnOneLineTests(SimpleTestCase):
    def test_no_template_opens_a_comment_it_does_not_close(self):
        offenders = []
        for path in sorted(_template_files()):
            with open(path, encoding="utf-8") as handle:
                for number, line in enumerate(handle, 1):
                    if _UNCLOSED.search(line.rstrip("\n")):
                        relative = os.path.relpath(path, REPO)
                        offenders.append(f"{relative}:{number}")
        self.assertEqual(
            offenders,
            [],
            "these open {# without closing it on the same line, so their text "
            "renders onto the page; use {% comment %}...{% endcomment %} "
            f"instead: {offenders[:10]}",
        )
