"""EXSTNGIMPL-385 on the shared engine: one PainPointProfile per household, the
score_painpoints command, the client page's Pain Point Impact panel, and the
student-loan badge now fed by the engine (EXSTNGIMPL-302)."""

import io
from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app import pain_points
from sales_app.models import (
    FinancialMetrics,
    FinancialStatus,
    Household,
    HouseholdMember,
    PainPointProfile,
    Users,
)

# A fictional client with heavy card debt and many payments.
CARD_HEAVY = dict(
    home_market_value=425_000,
    purchase_price=300_000,
    mortgage_overall_balance=212_000,
    mortgage_monthly_payment=2_012,
    mortgage_current_rate=D("6.25"),
    mortgage_term_length=360,
    monthly_payment=6_900,
    current_balances=320_000,
    resolving_debt=95_000,
    student_loan_balance=120_000,
    new_term_with_goodloan=360,
    level=1,
)


def _fake(**fs):
    user = SimpleNamespace(pk=1, birth_date="197003", state="TX", fico=690)
    return user, SimpleNamespace(
        **{f.name: None for f in FinancialStatus._meta.fields} | CARD_HEAVY | fs
    )


class EngineProfileTests(SimpleTestCase):
    def test_impact_ranks_every_pain_point_with_evidence(self):
        fields = pain_points.profile_fields(
            pain_points.score_client(*_fake(), as_of=date(2026, 10, 23))
        )
        self.assertTrue(fields["rules_version"].endswith("-v14"))
        by_key = {p["key"]: p for p in fields["pain_points"]}
        scores = [by_key[k]["score"] for k in fields["impact"]]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertIn("$95,000", by_key["High Credit Card Debt"]["evidence"])
        # FICO 690 is above the ramp's start; FICO and student loans both rank when they qualify
        self.assertIn("Student Loan Debt", fields["impact"])
        low = pain_points.profile_fields(
            pain_points.score_client(
                SimpleNamespace(pk=1, birth_date="197003", state="TX", fico=600),
                _fake()[1],
            )
        )
        self.assertIn("Very Low FICO Score", low["impact"])

    def test_fico_age_and_state_never_move_the_money_rank(self):
        user, fs = _fake()
        a = pain_points.profile_fields(
            pain_points.score_client(user, fs, as_of=date(2026, 10, 23))
        )
        other = SimpleNamespace(pk=1, birth_date="194001", state="FL", fico=520)
        b = pain_points.profile_fields(
            pain_points.score_client(other, fs, as_of=date(2026, 10, 23))
        )
        wording = {
            "Very Low FICO Score",
            "Close To Retirement",
            "Location",
            "Frequent Refinancer",
        }
        self.assertEqual(
            [k for k in a["impact"] if k not in wording],
            [k for k in b["impact"] if k not in wording],
        )
        self.assertIn("Very Low FICO Score", b["impact"])

    def test_blank_balances_are_unknown_not_zero(self):
        user, fs = _fake(
            resolving_debt=None, monthly_payment=None, current_balances=None
        )
        fields = pain_points.profile_fields(pain_points.score_client(user, fs))
        card = next(
            p for p in fields["pain_points"] if p["key"] == "High Credit Card Debt"
        )
        self.assertIsNone(card["score"])
        self.assertEqual(fields["pain_points"][-1]["score"], None)  # unknowns sort last

    def test_low_consolidatable_debt_is_flagged_from_the_file(self):
        user, fs = _fake(
            resolving_debt=4_000,
            personal_finance_total_balance=3_000,
            student_loan_balance=0,
        )
        low = pain_points.score_client(user, fs)
        self.assertNotEqual(low.fit.status, "suppress")  # rules v13: never hidden
        self.assertEqual([f["key"] for f in low.fit.flags], ["low_consolidatable_debt"])
        user, fs = _fake(resolving_debt=4_000, personal_finance_total_balance=40_000)
        self.assertEqual(pain_points.score_client(user, fs).fit.flags, [])

    def test_badge_level_comes_from_the_engine_rules(self):
        self.assertEqual(pain_points.STUDENT_LOAN_PAIN_TIER, D("50000"))
        self.assertEqual(pain_points.STUDENT_LOAN_PAIN_MAX_LEVEL, 20)
        with mock.patch.object(
            pain_points, "student_loan", return_value={"level": 7}
        ) as engine:
            self.assertEqual(pain_points.student_loan_pain_level(60_000), 7)
        engine.assert_called_once()


def _client(user_id, **fs):
    Users.objects.create(
        user_id=user_id,
        first_name="Pat",
        last_name=str(user_id),
        email=f"{user_id}@example.com",
        state="TX",
        fico=690,
    )
    FinancialStatus.objects.create(
        user_id=user_id, created_at=date.today(), **(CARD_HEAVY | fs)
    )
    FinancialMetrics.objects.create(
        user_id=user_id,
        open_accounts_count=22,
        credit_card_utilization=70,
        debt_to_income=48,
    )


def _link(*user_ids):
    household = Household.objects.create()
    for i, uid in enumerate(sorted(user_ids)):
        HouseholdMember.objects.create(
            household=household,
            user_id=uid,
            role="primary" if i == 0 else "spouse",
            link_source="manual",
        )
    return household


def _run(*args):
    out = io.StringIO()
    call_command("score_painpoints", *args, stdout=out)
    return out.getvalue()


class ScoreCommandTests(TestCase):
    def setUp(self):
        _client(910001)
        _client(910002, resolving_debt=10_000)
        _client(910003)
        self.household = _link(910002, 910003)

    def test_dry_run_writes_nothing_and_names_no_client(self):
        out = _run()
        self.assertEqual(PainPointProfile.objects.count(), 0)
        self.assertIn("would write 2 profiles", out)
        self.assertIn("Dry run", out)
        self.assertNotIn("Pat", out)

    def test_commit_writes_one_profile_per_household(self):
        _run("--commit")
        self.assertEqual(PainPointProfile.objects.count(), 2)
        single = PainPointProfile.objects.get(user_id=910001)
        linked = PainPointProfile.objects.get(household=self.household)
        self.assertIn("High Credit Card Debt", single.impact)
        self.assertNotIn(
            "High Credit Card Debt", linked.impact
        )  # scored on the primary, 910002
        self.assertTrue(single.rules_version.endswith("-v14"))
        _run("--commit")
        self.assertEqual(PainPointProfile.objects.count(), 2)  # idempotent

    def test_a_client_linked_since_loses_the_single_profile(self):
        _run("--commit")
        _link(910001)
        _run("--commit")
        self.assertFalse(PainPointProfile.objects.filter(user_id=910001).exists())


@override_settings(SECURE_SSL_REDIRECT=False)
class ClientPagePanelTests(TestCase):
    databases = ["default", "for_auth"]

    def setUp(self):
        for target, value in (
            ("auth_app.signals.DEBUG", True),
            ("sales_app.completeness.store.fetch_and_store", None),
        ):
            p = mock.patch(target, value) if value is not None else mock.patch(target)
            p.start()
            self.addCleanup(p.stop)
        rep = get_user_model().objects.create_user(
            username="pp-rep", password="Str0ngPass!234"
        )
        self.client.force_login(rep)
        device = TOTPDevice.objects.create(user=rep, name="default", confirmed=True)
        p = mock.patch("sales_app.middleware.devices_for_user", return_value=[device])
        p.start()
        self.addCleanup(p.stop)

    def _page(self, user_id):
        response = self.client.get(reverse("user_detail", args=(user_id,)))
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_scored_client_shows_ranked_impact_with_evidence(self):
        _client(920001)
        _run("--commit", "--user-id", "920001")
        html = self._page(920001)
        self.assertIn('data-testid="pain-point-impact"', html)
        self.assertIn('data-pain="High Credit Card Debt"', html)
        self.assertIn("$95,000", html)
        self.assertIn('data-pain="Student Loan Debt"', html)

    def test_unscored_client_has_no_panel_and_badge_still_shows(self):
        _client(920002)
        html = self._page(920002)
        self.assertNotIn('data-testid="pain-point-impact"', html)
        self.assertIn("Student Loans $120,000 · 2x", html)

    # Rules v13: don't suppress but flag. A low-debt client keeps the rank and shows the reason.

    def test_low_debt_client_is_ranked_and_flagged_not_hidden(self):
        _client(930001, resolving_debt=4_000, personal_finance_total_balance=2_000)
        _run("--commit", "--user-id", "930001")
        profile = PainPointProfile.objects.get(user_id=930001)
        self.assertEqual([f["key"] for f in profile.flags], ["low_consolidatable_debt"])
        html = self._page(930001)
        self.assertIn('data-flag="low_consolidatable_debt"', html)
        self.assertIn("lead with rate, term or cash-out", html)
        self.assertIn('data-pain="High Monthly Payments"', html)

    def test_no_flag_no_chip(self):
        _client(930002)
        _run("--commit", "--user-id", "930002")
        self.assertNotIn("data-flag=", self._page(930002))
