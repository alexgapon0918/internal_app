"""A printed QR code must be gated on the same condition as the login beside it.

EXSTNGIMPL-318 gated every book-pack login on ``has_cognito_account``, but the
QR in the two artifacts that carry one (`simple_qr_pdf.html`, where it IS the
artifact, and `pdf.component.html`) was still built from a hardcoded
``https://www.goodloan.ai/register`` for every client. goodloan.ai has no
register page -- its router redirects /register to /login -- so for the 207
users with no Cognito account the code dropped them at exactly the door the
withheld credentials could not open, directly under copy telling them the login
is not set up yet.

``qr_target_url`` is the single place that choice is made; these tests keep it
that way, because a QR and the sentence under it drifting apart is what the
gate was for.
"""

import ast
import inspect

from django.test import SimpleTestCase

from sales_app import views
from sales_app.views import REGISTER_URL, SITE_URL, qr_target_url


class QrTargetUrlTest(SimpleTestCase):
    def test_account_holder_gets_the_login_path(self):
        self.assertEqual(qr_target_url(True), REGISTER_URL)

    def test_no_account_never_gets_the_login_path(self):
        """The whole point: no /register, and nothing else login-shaped."""
        target = qr_target_url(False)
        self.assertEqual(target, SITE_URL)
        self.assertNotIn("/register", target)
        self.assertNotIn("/login", target)

    def test_the_two_targets_differ(self):
        self.assertNotEqual(qr_target_url(True), qr_target_url(False))


class NoHardcodedQrTargetTest(SimpleTestCase):
    """No view may build a QR from a literal URL again.

    Both call sites read the same flag today; this is what stops the third one
    from copying the old two lines instead of calling ``qr_target_url``.
    """

    def _qr_calls(self):
        tree = ast.parse(inspect.getsource(views))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "generate_qr_code"
            ):
                yield node

    def test_generate_qr_code_is_called_somewhere(self):
        """Guards the scan below against silently passing on zero matches."""
        self.assertGreaterEqual(len(list(self._qr_calls())), 2)

    def test_no_call_site_passes_a_literal_url(self):
        for call in self._qr_calls():
            for arg in call.args:
                with self.subTest(line=call.lineno):
                    self.assertNotIsInstance(
                        arg,
                        ast.Constant,
                        msg=(
                            f"sales_app/views.py:{call.lineno} builds a QR from a "
                            "literal URL; it must go through qr_target_url() so the "
                            "code matches the login copy printed beside it"
                        ),
                    )

    def test_register_url_is_defined_once(self):
        source = inspect.getsource(views)
        self.assertEqual(source.count('"https://www.goodloan.ai/register"'), 0)
        self.assertEqual(source.count('f"{SITE_URL}/register"'), 1)
