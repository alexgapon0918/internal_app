"""EXSTNGIMPL-299: the DSCR demo seed (Zaur, comment 17302).

Pins the three things that make the seed safe to hand to someone else: it
writes nothing without --commit, each client lands on the verdict it exists
to demonstrate, and a re-run replaces rather than duplicates.
"""

from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from sales_app import dscr
from sales_app.management.commands.seed_dscr_demo_clients import CLIENTS
from sales_app.models import FinancialStatus, PropertyEntry, SoftPullEntry, Users

EMAILS = [c["email"] for c in CLIENTS]


def seed(*args):
    call_command("seed_dscr_demo_clients", *args, stdout=StringIO())


def verdict_for(email):
    uid = Users.objects.get(email=email).user_id
    return dscr.dashboard_context(uid)["verdict"]


class TestDryRun(TestCase):
    def test_nothing_is_written_without_commit(self):
        seed()
        self.assertFalse(Users.objects.filter(email__in=EMAILS).exists())


class TestSeededClients(TestCase):
    def setUp(self):
        seed("--commit")

    def test_every_client_is_a_dscr_client(self):
        for email in EMAILS:
            fs = FinancialStatus.objects.get(user__email=email)
            self.assertEqual(fs.level, 5)

    def test_marcus_qualifies_on_the_books_own_figures(self):
        """Four doors, $9,770 rent, $5,531 payments -- the DSCR book's example."""
        uid = Users.objects.get(email="dscr-demo-marcus@example.com").user_id
        coverage = dscr.dscr_ratio(uid)
        self.assertEqual(coverage["gross_rent"], Decimal("9770"))
        self.assertEqual(coverage["debt_service"], Decimal("5531"))
        self.assertEqual(verdict_for("dscr-demo-marcus@example.com")["status"], "qualifies")

    def test_dana_takes_the_no_ratio_route(self):
        v = verdict_for("dscr-demo-dana@example.com")
        self.assertEqual(v["status"], "no_ratio")
        self.assertLess(v["ratio"], Decimal("1"))

    def test_priya_is_provisional_on_a_pi_basis(self):
        self.assertEqual(verdict_for("dscr-demo-priya@example.com")["status"], "provisional")

    def test_each_client_carries_business_debt_the_pull_never_sees(self):
        for email in EMAILS:
            uid = Users.objects.get(email=email).user_id
            self.assertGreater(dscr.debt_split(uid)["business"]["count"], 0)

    def test_contact_details_cannot_reach_a_real_person(self):
        for user in Users.objects.filter(email__in=EMAILS):
            self.assertTrue(user.email.endswith("@example.com"))
            self.assertEqual(user.phone_number[3:6], "555")

    def test_a_rerun_replaces_rather_than_duplicates(self):
        before = (
            Users.objects.filter(email__in=EMAILS).count(),
            PropertyEntry.objects.count(),
            SoftPullEntry.objects.count(),
        )
        seed("--commit")
        after = (
            Users.objects.filter(email__in=EMAILS).count(),
            PropertyEntry.objects.count(),
            SoftPullEntry.objects.count(),
        )
        self.assertEqual(before, after)
