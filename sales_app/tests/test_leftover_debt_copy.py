"""The leftover-debt badge and copy must not blame LTV on an IRRRL.

`leftover_debt` carries two unrelated meanings (services.py:749-758): on a
cash-out it is the portion of debt the LTV cap would not cover, but on a level 2
IRRRL the LTV cap is explicitly skipped and leftover is instead the client's
entire non-mortgage balance, which a VA streamline cannot consolidate. Both
surfaces used to gate purely on `leftoverPayment > 0` and call the result "LTV
limited", so every IRRRL client with non-mortgage debt was told the wrong reason
-- and raising the home value, the obvious response to an LTV cap, moved nothing.

ISA-07: an IRRRL's leftover is now the debt its skipped payments and escrow
refund do not pay off, and the total above it contains it, as for every other
product. The IRRRL wording follows: "DEBT STILL OWED", "includes $X debt not
paid off by skipped payments (IRRRL)".

SimpleTestCase: these render templates against a hand-built context and never
touch the database.
"""

import re

from django.template.loader import render_to_string
from django.test import SimpleTestCase

from sales_app.figures import with_display

LEVEL_CASHOUT = 1
LEVEL_IRRRL = 2


class Blank(dict):
    """Zero for any key not set.

    These templates render dozens of figures through filters that raise on a
    missing key, and this suite only cares about the leftover-debt block.
    """

    def __missing__(self, key):
        # user_detail.html iterates `calculatedData.items`; Django tries the
        # dict lookup first, so real dict methods must still raise and fall
        # through to attribute lookup.
        if hasattr(dict, key):
            raise KeyError(key)
        return 0


def context(level, leftover_payment):
    return {
        # user_detail.html reverses several {% url %}s off the user id.
        "user": Blank(user_id=154, first_name="ANNETTE", last_name="BAINES"),
        "client_level": level,
        "calculated_data": with_display(
            {
                "calculatedData": Blank(
                    leftoverPayment=leftover_payment,
                    newTotalPaymentGoodLoan=3694.47,
                ),
                "financialData": Blank(),
                "userData": Blank(),
            }
        ),
    }


class TestDashboardBadge(SimpleTestCase):
    def render(self, level, leftover_payment):
        return render_to_string("user_detail.html", context(level, leftover_payment))

    def test_cashout_with_leftover_is_ltv_limited(self):
        html = self.render(LEVEL_CASHOUT, 1975.43)
        self.assertIn("LTV LIMITED", html)
        self.assertIn("leftover debt (LTV limited)", html)
        self.assertNotIn("DEBT STILL OWED", html)

    def test_irrrl_with_leftover_is_not_blamed_on_ltv(self):
        html = self.render(LEVEL_IRRRL, 1975.43)
        self.assertIn("DEBT STILL OWED", html)
        self.assertIn("debt not paid off by skipped payments (IRRRL)", html)
        self.assertNotIn("LTV LIMITED", html)
        self.assertNotIn("LTV limited", html)

    def test_no_badge_without_leftover(self):
        for level in (LEVEL_CASHOUT, LEVEL_IRRRL):
            with self.subTest(level=level):
                html = self.render(level, 0)
                self.assertNotIn("LTV LIMITED", html)
                self.assertNotIn("DEBT STILL OWED", html)


class TestClientEmailCopy(SimpleTestCase):
    """EXSTNGIMPL-328 removed leftover-debt callouts from the client email.

    The old template named leftover payments (and briefly blamed LTV). The new
    copy only recaps non-mortgage debt, so leftover-specific lines must stay gone.
    """

    def render(self, level, leftover_payment):
        return render_to_string("email_template.html", context(level, leftover_payment))

    def test_leftover_line_names_no_reason(self):
        for level in (LEVEL_CASHOUT, LEVEL_IRRRL):
            with self.subTest(level=level):
                html = self.render(level, 1975.43)
                self.assertNotIn("LTV limited", html)
                self.assertNotIn("Leftover Debt Payment", html)
                self.assertNotIn("Other Debt Payments", html)
                self.assertIn("non-mortgage consumer debt", html)

    def test_only_payment_sentence_stays_suppressed_when_debt_continues(self):
        html = self.render(LEVEL_IRRRL, 1975.43)
        self.assertNotIn("only payment you are responsible for", html)

    def test_only_payment_sentence_returns_when_all_debt_is_covered(self):
        html = self.render(LEVEL_CASHOUT, 0)
        self.assertNotIn("only payment you are responsible for", html)
        self.assertNotIn("Other Debt Payments", html)


class TestTheLeftoverLinePrefix(SimpleTestCase):
    """EXSTNGIMPL-377 review: nothing checked "includes" versus "+".

    The ticket made newTotalPaymentGoodLoan the TOTAL -- then only for
    products that are not IRRRL, so an IRRRL read "+ $X debt not included".
    Since ISA-07 total_new_liability_payment adds the leftover for IRRRL too
    (the debt its skipped payments do not pay off), so every product reads
    "includes", and only the label differs:

        capped product   includes $X leftover debt (LTV limited)
        IRRRL            includes $X debt not paid off by skipped payments (IRRRL)

    Reading "+" where the figure already contains the amount makes a rep add
    it twice.
    """

    def render(self, level, leftover_payment=1975.43):
        return render_to_string("user_detail.html", context(level, leftover_payment))

    def _line(self, html):
        """The leftover line, as one whitespace-collapsed string."""
        marker = (
            "leftover debt (LTV limited)"
            if "leftover debt (LTV limited)" in html
            else "debt not paid off by skipped payments (IRRRL)"
        )
        index = html.index(marker)
        return re.sub(
            r"\s+", " ", re.sub(r"<[^>]+>", " ", html[index - 400 : index + 60])
        )

    def test_a_capped_product_says_the_total_already_contains_it(self):
        line = self._line(self.render(LEVEL_CASHOUT))
        self.assertIn("includes", line)
        self.assertNotIn("+ $", line)

    def test_an_irrrl_total_contains_it_too(self):
        """ISA-07: the IRRRL total now carries the debt still owed."""
        line = self._line(self.render(LEVEL_IRRRL))
        self.assertIn("includes", line)
        self.assertNotIn("+ $", line)

    def test_each_branch_still_carries_its_own_label(self):
        """The prefix changed; the labels must not have."""
        self.assertIn("leftover debt (LTV limited)", self.render(LEVEL_CASHOUT))
        self.assertIn(
            "debt not paid off by skipped payments (IRRRL)", self.render(LEVEL_IRRRL)
        )

    def test_the_amount_and_its_dot_appear_once(self):
        """The first fix for this branched the whole line and emitted the
        provenance dot twice, which the dot census caught."""
        for level in (LEVEL_CASHOUT, LEVEL_IRRRL):
            with self.subTest(level=level):
                line = self._line(self.render(level))
                self.assertEqual(line.count("1,975"), 1)  # whole dollars
