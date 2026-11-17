"""The Mortgage History "Loan Type" row must not assert VA for every client.

`user_detail.html` carried a hardcoded `<p>VA Loan</p>` from the static mockup
commit 36eab2a4 -- never bound to a variable, so all 225,462 clients were told
they hold a VA loan. It survived a year because ~90% of the book is level 1/2
(VA cash-out and IRRRL), where the string happens to be true. It is wrong for
the 6,342 FHA, 6,287 HELOC and 11,090 level-NULL clients (EXSTNGIMPL-315).

SimpleTestCase: renders the template against a hand-built context, never touches
the database. Same approach as test_leftover_debt_copy.
"""

from django.template.loader import render_to_string
from django.test import SimpleTestCase


class Blank(dict):
    """Zero for any key not set.

    user_detail.html renders dozens of figures through filters that raise on a
    missing key; this suite only cares about the Loan Type row.
    """

    def __missing__(self, key):
        # user_detail.html iterates `calculatedData.items`; Django tries the
        # dict lookup first, so real dict methods must still raise and fall
        # through to attribute lookup.
        if hasattr(dict, key):
            raise KeyError(key)
        return 0


def context(**overrides):
    base = {
        "user": Blank(user_id=353235, first_name="DEMO", last_name="CLIENT"),
        "client_level": 1,
        "calculated_data": {
            "calculatedData": Blank(),
            "financialData": Blank(),
            "userData": Blank(),
        },
    }
    base.update(overrides)
    return base


class MortgageHistoryLoanTypeTests(SimpleTestCase):
    def render(self, **overrides):
        return render_to_string("user_detail.html", context(**overrides))

    def test_fha_client_is_not_told_they_hold_a_va_loan(self):
        # jane's reported case: user 353235 is level 3, page said VA Loan.
        html = self.render(client_level=3, current_loan_type="FHA Loan")
        self.assertIn("FHA Loan", html)
        self.assertNotIn("VA Loan", html)

    def test_va_client_still_shows_va_loan(self):
        html = self.render(client_level=1, current_loan_type="VA Loan")
        self.assertIn("VA Loan", html)

    def test_unknown_loan_type_renders_placeholder_not_a_guess(self):
        # level 4 HELOC / level NULL: the first mortgage type is genuinely unknown.
        html = self.render(client_level=4, current_loan_type="")
        self.assertNotIn("VA Loan", html)
        self.assertIn("Loan Type", html)

    def test_view_forgetting_the_key_does_not_reinstate_the_literal(self):
        # Guards the one untested line: if the context key is ever dropped, the
        # row must go blank rather than silently reassert VA.
        html = self.render(client_level=3)
        self.assertNotIn("VA Loan", html)
