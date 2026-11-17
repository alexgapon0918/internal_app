"""BR-3 (EXSTNGIMPL-518): production profile per loan officer and product.

The three sample LOs below were counted by hand; the expected figures in each
test are that hand count (as of 2026-10-01: last 12 months starts after
2025-10-01, last 90 days after 2026-07-03, the 90 before after 2026-04-04).
"""

from datetime import date
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import TestCase

from sales_app.models import (
    BrokerCompany,
    BrokerRep,
    ClosedLoan,
    PlatformRole,
    ProductionProfile,
)
from sales_app.org_scope import visible_routing_rows
from sales_app.routing.importer import import_tape, prepare, read_table
from sales_app.routing.profiles import profile_for, recompute_profiles

AS_OF = date(2026, 10, 1)


def make_user(username):
    return get_user_model().objects.create_user(username=username, password="x")


def d(text):
    return date.fromisoformat(text) if text else None


class ProfileFixture(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.om = BrokerCompany.objects.create(name="OM Mortgage LLC")
        users = {}
        reps = {}
        for name, nmls, states in (
            ("a", "111", ["FL", "TX"]),
            ("b", "222", ["GA"]),
            ("c", "333", ["VA"]),
        ):
            users[name] = make_user(f"lo_{name}")
            PlatformRole.objects.create(
                user_id=users[name].pk, username=f"lo_{name}", role=PlatformRole.REP
            )
            reps[name] = BrokerRep.objects.create(
                user_id=users[name].pk,
                username=f"lo_{name}",
                nmls_id=nmls,
                licensed_states=states,
                broker_company=cls.om,
            )
        cls.users, cls.reps = users, reps
        rows = [
            # rep, product, amount, state, county, submitted, funded, outcome
            (
                "a",
                "fha_cash_out",
                "300000",
                "TX",
                "Harris",
                "2026-08-01",
                "2026-09-10",
                "funded",
            ),
            (
                "a",
                "fha_cash_out",
                "200000",
                "FL",
                "Orange",
                "2026-04-01",
                "2026-05-01",
                "funded",
            ),
            (
                "a",
                "fha_cash_out",
                "100000",
                "TX",
                "Harris",
                "2025-03-01",
                "2025-04-01",
                "funded",
            ),
            (
                "a",
                "fha_cash_out",
                "150000",
                "TX",
                "Harris",
                "2026-06-01",
                "",
                "withdrawn",
            ),
            (
                "a",
                "va_cash_out",
                "400000",
                "TX",
                "Dallas",
                "2026-01-01",
                "2026-02-01",
                "funded",
            ),
            (
                "b",
                "fha_cash_out",
                "250000",
                "GA",
                "Fulton",
                "2026-07-01",
                "2026-08-20",
                "funded",
            ),
            ("b", "fha_cash_out", "260000", "GA", "Fulton", "2026-02-01", "", "denied"),
            (
                "b",
                "fha_cash_out",
                "270000",
                "GA",
                "Fulton",
                "2026-09-01",
                "",
                "in_process",
            ),
            (
                "c",
                "va_cash_out",
                "350000",
                "VA",
                "Fairfax",
                "2026-03-01",
                "2026-04-05",
                "funded",
            ),
            (
                "c",
                "va_cash_out",
                "450000",
                "VA",
                "Fairfax",
                "2026-06-01",
                "2026-07-11",
                "funded",
            ),
        ]
        for rep, product, amount, state, county, sub, fund, outcome in rows:
            ClosedLoan.objects.create(
                broker_company=cls.om,
                broker_rep=reps[rep],
                rep_nmls_id=reps[rep].nmls_id,
                product=product,
                amount=Decimal(amount),
                state=state,
                county=county,
                submitted_on=d(sub),
                funded_on=d(fund),
                outcome=outcome,
            )
        recompute_profiles(cls.om, as_of=AS_OF)


class HandCountTests(ProfileFixture):
    def metrics(self, rep, product):
        return profile_for(self.reps[rep], product).metrics

    def test_lo_a_fha_matches_hand_count(self):
        m = self.metrics("a", "fha_cash_out")
        self.assertEqual(m["units_12m"], 2)
        self.assertEqual(m["volume_12m"], "500000.00")
        self.assertEqual(m["units_24m"], 3)
        self.assertEqual(m["volume_24m"], "600000.00")
        self.assertEqual((m["units_last_90d"], m["units_prior_90d"]), (1, 1))
        self.assertEqual(m["specialty_share"], "0.6667")
        self.assertEqual((m["resolved_12m"], m["funded_of_submitted_12m"]), (3, 2))
        self.assertEqual(m["pull_through"], "0.6667")
        self.assertEqual(m["median_submit_to_fund_days"], 35)
        self.assertEqual(m["company_pull_through"], "0.6000")
        self.assertEqual(m["company_median_submit_to_fund_days"], 40)
        self.assertEqual(m["states"], {"FL": 1, "TX": 2})
        self.assertEqual(m["counties"], {"FL:Orange": 1, "TX:Harris": 2})
        self.assertEqual(m["licensed_states"], ["FL", "TX"])
        self.assertEqual(m["last_funded_on"], "2026-09-10")

    def test_lo_b_fha_matches_hand_count(self):
        m = self.metrics("b", "fha_cash_out")
        self.assertEqual(m["units_12m"], 1)
        self.assertEqual(m["volume_12m"], "250000.00")
        self.assertEqual(m["specialty_share"], "1.0000")
        # The in-process loan is left out of pull-through.
        self.assertEqual((m["resolved_12m"], m["funded_of_submitted_12m"]), (2, 1))
        self.assertEqual(m["pull_through"], "0.5000")
        self.assertEqual(m["median_submit_to_fund_days"], 50)
        self.assertEqual((m["units_last_90d"], m["units_prior_90d"]), (1, 0))

    def test_lo_c_has_va_profile_and_no_fha_row(self):
        m = self.metrics("c", "va_cash_out")
        self.assertEqual(m["units_12m"], 2)
        self.assertEqual(m["volume_12m"], "800000.00")
        self.assertEqual(m["median_submit_to_fund_days"], 37.5)
        self.assertEqual(m["states"], {"VA": 2})
        self.assertIsNone(profile_for(self.reps["c"], "fha_cash_out"))
        self.assertEqual(self.metrics("c", "all")["units_12m"], 2)

    def test_all_products_row_sums_the_lo(self):
        m = self.metrics("a", "all")
        self.assertEqual(m["units_12m"], 3)
        self.assertEqual(m["volume_12m"], "900000.00")
        self.assertEqual(m["specialty_share"], "1.0000")


class ScopeTests(ProfileFixture):
    def test_lo_sees_only_own_profiles(self):
        own = visible_routing_rows(self.users["a"], ProductionProfile.objects.all())
        self.assertEqual({p.broker_rep_id for p in own}, {self.reps["a"].pk})

    def test_user_without_role_sees_no_profiles(self):
        other = make_user("tm1")
        self.assertFalse(
            visible_routing_rows(other, ProductionProfile.objects.all()).exists()
        )

    def test_broker_owner_sees_every_om_profile(self):
        jason = make_user("jason")
        PlatformRole.objects.create(
            user_id=jason.pk,
            username="jason",
            role=PlatformRole.BROKER_OWNER,
            broker_company=self.om,
        )
        seen = visible_routing_rows(jason, ProductionProfile.objects.all())
        self.assertEqual(
            {p.broker_rep_id for p in seen}, {r.pk for r in self.reps.values()}
        )


class RecomputeOnImportTests(ProfileFixture):
    def test_profiles_recompute_on_each_import(self):
        tape = (
            "loan_id,rep_nmls_id,product,amount,state,county,submitted_on,funded_on,outcome\n"
            "N1,333,FHA cash-out,300000,VA,Fairfax,2026-08-01,2026-09-01,Funded\n"
        ).encode()
        header, rows = read_table(tape, "t.csv")
        import_tape(prepare(header, rows, {}), self.om, file_name="t.csv")
        # Profiles are rebuilt as of today; the new loan creates C's FHA row.
        self.assertIsNotNone(profile_for(self.reps["c"], "fha_cash_out"))
        self.assertEqual(
            profile_for(self.reps["c"], "fha_cash_out").as_of, date.today()
        )


class DemoSeedTests(TestCase):
    def test_demo_seed_is_deterministic_and_idempotent(self):
        call_command("seed_routing_demo", "--as-of", "2026-10-21", stdout=StringIO())
        first = list(
            ClosedLoan.objects.order_by("source_loan_id").values_list(
                "source_loan_id", "amount", "outcome"
            )
        )
        call_command("seed_routing_demo", "--as-of", "2026-10-21", stdout=StringIO())
        second = list(
            ClosedLoan.objects.order_by("source_loan_id").values_list(
                "source_loan_id", "amount", "outcome"
            )
        )
        self.assertEqual(first, second)
        self.assertEqual(len(first), 600)
        self.assertEqual(BrokerRep.objects.count(), 8)
        self.assertEqual(
            sorted({s for r in BrokerRep.objects.all() for s in r.licensed_states}),
            ["FL", "GA", "NC", "TX", "VA"],
        )
        amounts = [a for _id, a, _o in first]
        self.assertGreaterEqual(min(amounts), Decimal("150000"))
        self.assertLessEqual(max(amounts), Decimal("900000"))

    def test_demo_seed_refuses_a_non_local_database(self):
        with patch.dict(
            settings.DATABASES["default"], {"HOST": "db.example.rds.amazonaws.com"}
        ):
            with self.assertRaises(CommandError):
                call_command("seed_routing_demo", stdout=StringIO())
        self.assertFalse(ClosedLoan.objects.exists())
