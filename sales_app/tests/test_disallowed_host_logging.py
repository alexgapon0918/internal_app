"""A rejected Host header is routine traffic, not an application error.

Internet-wide scanners probe this host constantly. On 2026-09-02 one sent 110
requests in two seconds, every one carrying a bogus Host header
('75-101-152-199.cprapid.com') while sweeping for PHP webshells. Django
refused all 110 -- the control working exactly as intended -- but logged each
refusal at ERROR with a full traceback, writing roughly 1,500 lines of
apparent crash reports in two seconds.

That buries genuine errors, reads as an outage to anyone opening the logs, and
is billed by CloudWatch per byte. The refusals themselves are still recorded
by nginx with IP, path and 400 status, which is how that burst was traced, so
silencing the duplicate Python tracebacks loses no forensic detail.
"""

import logging
import sys

from django.test import SimpleTestCase, override_settings


@override_settings(ALLOWED_HOSTS=["team.goodloan.ai"], DEBUG=False)
class TestDisallowedHostIsNotLoggedAsAnError(SimpleTestCase):
    def test_a_bogus_host_header_is_still_refused(self):
        # The security control itself must not change: only the logging does.
        response = self.client.get("/", HTTP_HOST="75-101-152-199.cprapid.com")

        self.assertEqual(response.status_code, 400)

    def test_no_error_record_reaches_the_configured_handlers(self):
        # Asserted against the `django` tree, not the DisallowedHost logger
        # itself: assertNoLogs attaches its own handler and resets the level
        # on whichever logger it is given, so pointing it at the logger under
        # test would override the configuration and could never pass. The
        # property that matters is that nothing arrives where the console and
        # error_console handlers are mounted.
        with self.assertNoLogs("django", level="ERROR"):
            self.client.get("/wso.php", HTTP_HOST="75-101-152-199.cprapid.com")

    def test_a_one_line_warning_still_records_the_refusal(self):
        # The traceback goes; the fact does not. Each refusal is still logged,
        # as a single WARNING line with no exc_info, so a rejected host stays
        # visible without masquerading as a crash.
        #
        # Until ISA-18 this asserted on django.request's "Bad Request" line.
        # Django 5.2 logs a SuspiciousOperation once, to django.security.*
        # only, so the one-line record now comes from that logger's filter.
        with self.assertLogs(
            "django.security.DisallowedHost", level="WARNING"
        ) as captured:
            self.client.get("/wso.php", HTTP_HOST="75-101-152-199.cprapid.com")

        self.assertEqual(len(captured.records), 1)
        record = captured.records[0]
        self.assertEqual(record.levelno, logging.WARNING)
        self.assertIn("75-101-152-199.cprapid.com", record.getMessage())
        self.assertIsNone(record.exc_info)

    def test_a_scanner_burst_emits_no_error_records_at_all(self):
        # The shape of the real incident: many paths, one bogus host.
        paths = [
            "/wso.php",
            "/aaa.php",
            "/wp-comments-post.php",
            "/adminfuns.php",
            "/wp-admin/network/plugins.php",
        ]

        with self.assertNoLogs("django.security", level="ERROR"):
            for path in paths:
                self.client.get(path, HTTP_HOST="75-101-152-199.cprapid.com")

    def test_the_logger_is_configured_to_one_line_it(self):
        # Belt and braces: assertNoLogs would also pass if Django stopped
        # raising DisallowedHost altogether, which would be a security
        # regression rather than a fix. Pin the configuration itself: no
        # propagation to the error handlers, stdout only, through the filter
        # that strips the traceback.
        from sales_app.log_filters import OneLineWarning

        logger = logging.getLogger("django.security.DisallowedHost")

        self.assertFalse(logger.propagate)
        self.assertTrue(logger.handlers)
        for handler in logger.handlers:
            self.assertIs(getattr(handler, "stream", None), sys.stdout)
        self.assertTrue(any(isinstance(f, OneLineWarning) for f in logger.filters))

    def test_other_security_warnings_are_untouched(self):
        # Only DisallowedHost is silenced. Its siblings must keep reporting --
        # this is the check that stops the fix being widened by accident.
        sibling = logging.getLogger("django.security.SuspiciousFileOperation")

        self.assertLessEqual(sibling.getEffectiveLevel(), logging.ERROR)
