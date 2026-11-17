"""The Save handler itself, run as JavaScript.

EXSTNGIMPL-366. The bug was a ReferenceError in soft_pull.html: the success
branch read `newEntryRows`, a const belonging to another function, so every
successful save ended in "Error saving changes. Please try again." The ten
Python tests beside this file cover the server and would all have passed
while the page was broken -- which is how the defect reached production and
was then closed file by file.

So these run the real handler. The source is extracted from the template and
evaluated with ONLY the globals the page genuinely defines elsewhere (listed
in run_save_handler.mjs). Anything else it reaches for raises ReferenceError,
exactly as it did in the browser, and the scenario fails.

Node is present on the GitHub runner image. If it is missing the tests skip
loudly rather than passing on nothing.
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

from django.test import SimpleTestCase

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TEMPLATE = os.path.join(REPO, "templates", "soft_pull.html")
HARNESS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "js", "run_save_handler.mjs")
NODE = shutil.which("node")

# Skipping is right on a laptop without node. In CI it is a hole: a skip
# counts as a pass, so the suite would go green while these -- the only tests
# that can see a defect in the page at all -- ran nothing. That is the same
# "CI passes while the page is broken" failure this ticket was filed for.
# GitHub Actions sets CI=true, so there a missing node fails loudly instead.
RUNNING_IN_CI = os.environ.get("CI", "").lower() in ("1", "true", "yes")


def extract_save_handler():
    """The text of saveAllChanges, straight out of the template."""
    with open(TEMPLATE, encoding="utf-8") as handle:
        source = handle.read()
    start = source.index("            async function saveAllChanges() {")
    # the function's own closing brace, at its indentation
    end = source.index("\n            }\n", start) + len("\n            }\n")
    return source[start:end]


@unittest.skipIf(
    NODE is None and not RUNNING_IN_CI,
    "node is not installed; the page handler cannot be exercised",
)
class TheSaveHandlerTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        if NODE is None:
            raise AssertionError(
                "node is required to exercise the soft-pull save handler and is "
                "not on PATH. These are the only tests that can see a defect in "
                "the page, so in CI this is a failure, not a skip."
            )
        super().setUpClass()
        cls.handler = extract_save_handler()
        cls._dir = tempfile.TemporaryDirectory()
        cls.handler_path = os.path.join(cls._dir.name, "handler.js")
        with open(cls.handler_path, "w", encoding="utf-8") as handle:
            handle.write(cls.handler)

    @classmethod
    def tearDownClass(cls):
        cls._dir.cleanup()
        super().tearDownClass()

    def run_scenario(self, scenario):
        result = subprocess.run(
            [NODE, HARNESS, self.handler_path, scenario],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(
            result.returncode, 0,
            f"harness failed for {scenario}:\n{result.stderr[-2000:]}",
        )
        return json.loads(result.stdout)

    # --- the bug this ticket was filed for ---

    def test_a_save_that_worked_does_not_report_a_failure(self):
        outcome = self.run_scenario("ok")
        self.assertFalse(
            outcome["saveFailureShown"],
            f"the server said success and the rep was told otherwise: {outcome['alerts']}",
        )
        self.assertIsNone(outcome["threw"], outcome["threw"])

    def test_a_save_that_worked_says_so(self):
        outcome = self.run_scenario("ok")
        self.assertEqual(len(outcome["confirmations"]), 1, outcome)
        self.assertEqual(outcome["confirmations"][0]["tone"], "success")

    def test_the_handler_reaches_for_nothing_the_page_does_not_define(self):
        """The guard against the original defect returning. A reference to a
        variable belonging to another function shows up here as a
        ReferenceError, whatever its name is."""
        outcome = self.run_scenario("ok")
        reference_errors = [e for e in outcome["consoleErrors"] if "ReferenceError" in e]
        self.assertEqual(reference_errors, [], outcome["consoleErrors"])

    # --- ordering: stamping must survive the risky step ---

    def test_rows_are_stamped_even_when_the_panel_swap_throws(self):
        """The panel swap parses server HTML and is the likeliest step to
        fail. It used to run first, so a failure there left every new row
        carrying its temp id -- and the next Save filed them all again
        (EXSTNGIMPL-341)."""
        outcome = self.run_scenario("panel-swap-throws")
        self.assertEqual(len(outcome["stampedRows"]), 1, outcome)
        stamped = outcome["stampedRows"][0]
        self.assertEqual(str(stamped.get("data-entry-id")), "7")
        self.assertNotIn("data-temp-id", stamped)

    def test_a_failed_panel_swap_is_not_reported_as_a_failed_save(self):
        outcome = self.run_scenario("panel-swap-throws")
        self.assertFalse(outcome["saveFailureShown"], outcome["alerts"])

    def test_a_failed_panel_swap_warns_that_the_figures_are_stale(self):
        """The swap has its own catch so the handler can carry on and say
        something useful. Without it the failure escapes to the outer handler,
        which can only manage a generic "refresh the page" alert -- and the
        panel is left showing last save's numbers either way."""
        outcome = self.run_scenario("panel-swap-throws")
        self.assertEqual(len(outcome["confirmations"]), 1, outcome)
        self.assertEqual(outcome["confirmations"][0]["tone"], "warning")
        self.assertIn("out of date", outcome["confirmations"][0]["message"])

    # --- a stale panel must not be silent ---

    def test_the_rep_is_warned_when_the_figures_are_out_of_date(self):
        """success: true with benefits_refreshed: false used to leave last
        save's numbers on screen with a plain 'Changes saved' beside them."""
        outcome = self.run_scenario("stale-panel")
        self.assertEqual(len(outcome["confirmations"]), 1, outcome)
        confirmation = outcome["confirmations"][0]
        self.assertEqual(confirmation["tone"], "warning")
        self.assertIn("out of date", confirmation["message"])

    # --- real failures still read as failures ---

    def test_a_rejected_save_reports_the_servers_reason(self):
        outcome = self.run_scenario("server-rejects")
        self.assertTrue(outcome["saveFailureShown"], outcome)
        self.assertTrue(any("Cash amount" in a for a in outcome["alerts"]), outcome["alerts"])
        self.assertEqual(outcome["confirmations"], [])

    def test_an_http_error_reports_a_failure(self):
        outcome = self.run_scenario("http-500")
        self.assertTrue(outcome["saveFailureShown"], outcome)
        self.assertEqual(outcome["confirmations"], [])

    def test_an_unreachable_server_reports_a_failure(self):
        """What a rep sees when the server is down -- a genuine failure, and
        the one in the console log on this ticket."""
        outcome = self.run_scenario("network-down")
        self.assertTrue(outcome["saveFailureShown"], outcome)
        self.assertEqual(outcome["confirmations"], [])

    def test_a_broken_page_refresh_does_not_claim_the_save_failed(self):
        outcome = self.run_scenario("display-breaks")
        self.assertFalse(outcome["saveFailureShown"], outcome["alerts"])
        self.assertTrue(any("saved" in a.lower() for a in outcome["alerts"]), outcome["alerts"])

    # --- EXSTNGIMPL-382: the summary panel ---

    def test_a_save_hands_the_stored_details_back_to_the_panel(self):
        outcome = self.run_scenario("details-saved")
        self.assertIsNone(outcome["threw"], outcome["threw"])
        self.assertEqual(
            outcome["panelApplied"],
            [{"inputs": {"email": "new@example.com"}, "displays": {"email": "new@example.com"}}],
        )
        self.assertEqual(outcome["confirmations"][0]["tone"], "success")

    def test_a_rejected_field_is_shown_beside_the_field_not_in_an_alert(self):
        outcome = self.run_scenario("field-rejected")
        self.assertEqual(
            outcome["fieldErrors"],
            [{"field": "email", "message": "A client with this email already exists."}],
        )
        self.assertEqual(outcome["alerts"], [])
        self.assertEqual(outcome["confirmations"], [])
        self.assertEqual(outcome["panelApplied"], [])

    def test_a_rejection_with_no_field_still_alerts(self):
        outcome = self.run_scenario("server-rejects")
        self.assertEqual(outcome["fieldErrors"], [])
        self.assertTrue(outcome["saveFailureShown"], outcome)
