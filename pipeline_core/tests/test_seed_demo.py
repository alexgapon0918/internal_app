"""The staging demo seed: made-up prospects on the pilot org."""

from collections import Counter
from io import StringIO
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase

from pipeline_core.management.commands import seed_god_view_demo
from pipeline_core.models import Opportunity, StageEvent
from pipeline_core.stages import Stage
from pipeline_core.tests.helpers import make_rep
from sales_app.models import BrokerCompany, Lender


class SeedDemoTests(TestCase):
    databases = {"default", "for_auth"}

    def setUp(self):
        self.om = BrokerCompany.objects.create(name="OM Mortgage LLC")
        self.lender = Lender.objects.create(name="GoodLoan")
        self.reps = [make_rep(self.om)[1] for _ in range(3)]

    def seed(self, lender=True):
        return seed_god_view_demo.seed(
            self.om, self.reps, self.lender if lender else None
        )

    def test_dry_run_writes_nothing(self):
        out = StringIO()
        call_command("seed_god_view_demo", stdout=out)
        self.assertIn("Dry run", out.getvalue())
        self.assertFalse(Opportunity.objects.exists())

    def test_needs_the_pilot_org(self):
        with self.assertRaises(CommandError):
            call_command(
                "seed_god_view_demo", "--company", "Nobody LLC", stdout=StringIO()
            )
        with self.assertRaises(CommandError):
            call_command("seed_god_view_demo", "--lender", "Nobody", stdout=StringIO())

    def test_commit_on_a_local_database(self):
        out = StringIO()
        call_command(
            "seed_god_view_demo", "--commit", "--lender", "GoodLoan", stdout=out
        )
        self.assertIn("Seeded.", out.getvalue())
        self.assertEqual(Opportunity.objects.count(), 6)

    def test_stages_owners_and_household(self):
        self.seed()
        stages = Counter(Opportunity.objects.values_list("current_stage", flat=True))
        for stage in (
            Stage.CLOSED,
            Stage.ENDED,
            Stage.PRE_APPROVED,
            Stage.CONDITIONALLY_APPROVED,
        ):
            self.assertEqual(stages[stage], 1, stage)
        self.assertEqual(
            set(Opportunity.objects.values_list("owner", flat=True)),
            {rep.pk for rep in self.reps},
        )
        self.assertFalse(Opportunity.objects.exclude(broker_company=self.om).exists())
        couple = Opportunity.objects.get(
            current_stage=Stage.CONDITIONALLY_APPROVED
        ).household
        self.assertEqual(couple.memberships.count(), 2)

    def test_lender_feed_source_and_submission(self):
        self.seed()
        sources = set(
            StageEvent.objects.filter(stage=Stage.SUBMITTED_TO_LENDER).values_list(
                "source", flat=True
            )
        )
        self.assertEqual(sources, {"los:goodloan"})
        pre_submission = Opportunity.objects.get(
            lender=self.lender, submitted_to_lender_at__isnull=True
        )
        self.assertEqual(pre_submission.current_stage, Stage.CAM_OPENED)

    def test_rerun_is_idempotent(self):
        self.seed()
        counts = (Opportunity.objects.count(), StageEvent.objects.count())
        self.seed()
        self.assertEqual(
            counts, (Opportunity.objects.count(), StageEvent.objects.count())
        )

    def test_demo_clients_are_unreachable(self):
        from sales_app.models import Users

        self.seed()
        for email, phone in Users.objects.values_list("email", "phone_number"):
            self.assertTrue(email.endswith("@example.com"))
            self.assertRegex(phone, r"^614555010\d$")


class RegisteredInCITests(SimpleTestCase):
    def test_pipeline_core_tests_run_in_ci(self):
        workflow = Path(settings.BASE_DIR, ".github", "workflows", "ci-cd.yml")
        lines = workflow.read_text().splitlines()
        start = next(
            i for i, line in enumerate(lines) if "python manage.py test" in line
        )
        end = next(i for i in range(start, len(lines)) if "--noinput" in lines[i])
        named = {line.strip().rstrip("\\").strip() for line in lines[start + 1 : end]}
        self.assertIn("pipeline_core.tests", named)
