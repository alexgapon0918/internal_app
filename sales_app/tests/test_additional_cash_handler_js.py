"""The Additional-cash boxes, as the page actually runs them.

EXSTNGIMPL-359. The capture reads the cash box after the two boxes sync, and
sends '' for a cleared field so apply_requested_cash_out clears the stored
request. Review pointed out that the sync defeats it: both boxes are filled
from parseMoney, which answers 0 for "", so clearing the /mo box wrote a
literal "0" into the cash box and the capture read that back.

Measured on this branch before the fix:

    clear the cash box   ->  captured ''   (the intended withdraw)
    clear the /mo box    ->  captured 0    (cashBox had become "0")

So the '' branch was unreachable from /mo -- the box a rep is most likely to
clear, since it is the one they type a payment into. The rep also saw "0"
appear in a field they had just emptied.

What it did NOT do is leave the request standing. 0 and NULL are
indistinguishable downstream: the engine floors the value at 0,
build_cash_available_block takes the saved-request branch only on
`requested > 0`, and the template row is gated on truthiness -- see
test_no_request_changes_nothing for the engine half. The bug was the dead
branch and the phantom "0", not a surviving request.

These drive the real listener body and money helpers, extracted from the
template, because none of this is reachable from Python.
"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest

from django.test import SimpleTestCase

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TEMPLATE = os.path.join(REPO, "templates", "soft_pull.html")
HARNESS = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "js", "run_additional_cash.mjs"
)
NODE = shutil.which("node")

# Skipping is fine on a laptop without node; in CI it is a silent hole, and
# these are the only tests that can see a defect in the page at all. GitHub
# Actions sets CI=true, so there the absence of node fails loudly instead.
RUNNING_IN_CI = os.environ.get("CI", "").lower() in ("1", "true", "yes")

HELPERS = ("parseMoney", "additionalPaymentFromCash", "cashFromAdditionalPayment")


def _function_source(source, name):
    start = source.index(f"                function {name}(")
    end = source.index("\n                }\n", start) + len("\n                }\n")
    return source[start:end]


def _listener_body(source):
    anchor = "                    row.querySelectorAll('.cash-available-input').forEach(function(input) {"
    start = source.index(anchor)
    open_marker = "input.addEventListener('input', function() {"
    body_start = source.index(open_marker, start) + len(open_marker)
    end = source.index("\n                        });\n", body_start)
    return source[body_start:end]


def build_bundle(path):
    with open(TEMPLATE, encoding="utf-8") as handle:
        source = handle.read()
    parts = [_function_source(source, name) for name in HELPERS]
    parts.append(
        "export function handleInput(input, row) {\n" + _listener_body(source) + "\n}\n"
    )
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(parts))


@unittest.skipIf(
    NODE is None and not RUNNING_IN_CI,
    "node is not installed; the page handler cannot be exercised",
)
class TheAdditionalCashBoxesTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        if NODE is None:
            raise AssertionError(
                "node is required to exercise the soft-pull page handler and is "
                "not on PATH. These are the only tests that can see a defect in "
                "the page, so in CI this is a failure, not a skip."
            )
        super().setUpClass()
        cls._dir = tempfile.TemporaryDirectory()
        cls.bundle = os.path.join(cls._dir.name, "bundle.mjs")
        build_bundle(cls.bundle)

    @classmethod
    def tearDownClass(cls):
        cls._dir.cleanup()
        super().tearDownClass()

    def edit(self, field, typed, other_start="999", per_dollar="0.0063206802"):
        result = subprocess.run(
            [NODE, HARNESS, self.bundle, field, typed, other_start, per_dollar],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(
            result.returncode, 0, f"harness failed:\n{result.stderr[-2000:]}"
        )
        outcome = json.loads(result.stdout)
        self.assertIsNone(outcome["threw"], outcome["threw"])
        return outcome

    # --- the reported defect ---

    def test_clearing_the_payment_box_withdraws_the_request(self):
        """This is the one review found: it captured 0, because the sync had
        already written "0" into the cash box it reads."""
        outcome = self.edit("additional_payment", "")
        self.assertEqual(outcome["captured"], "")
        self.assertEqual(outcome["capturedType"], "string")

    def test_clearing_the_payment_box_empties_the_cash_box(self):
        """And the rep stops seeing a figure they just deleted."""
        self.assertEqual(self.edit("additional_payment", "")["cashBox"], "")

    def test_clearing_the_cash_box_still_withdraws_the_request(self):
        """The path that already worked, kept honest."""
        outcome = self.edit("additional_cash", "")
        self.assertEqual(outcome["captured"], "")
        self.assertEqual(outcome["capturedType"], "string")

    def test_clearing_the_cash_box_empties_the_payment_box(self):
        self.assertEqual(self.edit("additional_cash", "")["paymentBox"], "")

    def test_whitespace_counts_as_cleared(self):
        for field in ("additional_cash", "additional_payment"):
            with self.subTest(field=field):
                self.assertEqual(self.edit(field, "   ")["captured"], "")

    # --- what still has to work ---

    def test_editing_either_box_marks_the_form_as_changed(self):
        """Without this Save has nothing to send."""
        for field in ("additional_cash", "additional_payment"):
            for typed in ("", "250"):
                with self.subTest(field=field, typed=typed):
                    self.assertTrue(self.edit(field, typed)["markedChanged"])

    def test_a_typed_amount_is_captured_as_a_number(self):
        outcome = self.edit("additional_cash", "40000")
        self.assertEqual(outcome["captured"], 40000)
        self.assertEqual(outcome["capturedType"], "number")

    def test_a_typed_payment_fills_and_captures_the_cash_box(self):
        outcome = self.edit("additional_payment", "250")
        self.assertNotEqual(outcome["cashBox"], "")
        self.assertGreater(outcome["captured"], 0)

    def test_an_explicit_zero_is_kept_as_zero(self):
        """A typed 0 is not the same keystroke as a cleared box, even though
        the server stores one as 0 and the other as NULL, and the engine
        cannot tell them apart."""
        outcome = self.edit("additional_cash", "0")
        self.assertEqual(outcome["captured"], 0)
        self.assertEqual(outcome["capturedType"], "number")

    def test_the_engine_factor_converts_cash_to_a_payment(self):
        """$40,000 at the engine's payment per dollar (6.5%, 360 months)."""
        self.assertEqual(self.edit("additional_cash", "40000")["paymentBox"], "253")

    def test_no_rate_on_file_leaves_the_other_box_empty(self):
        """No 6.75% fallback: without the engine's rate there is no figure."""
        outcome = self.edit("additional_cash", "40000", per_dollar="")
        self.assertEqual(outcome["paymentBox"], "")
        self.assertEqual(outcome["captured"], 40000)
