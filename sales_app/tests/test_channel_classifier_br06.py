"""BR-6 (EXSTNGIMPL-522): DTC / relationship / hybrid classifier.

Jev is never called for real: it is off by default, there is no key, and the
tests that switch it on mock requests.post.
"""

import logging
from datetime import date, timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings

from sales_app.models import BrokerCompany, BrokerRep, ChannelLabelLog, ClosedLoan
from sales_app.routing.channel import (
    classify_by_rules,
    classify_company,
    classify_rep,
    jev_enabled,
    override_label,
    production_signals,
)

AS_OF = date(2026, 10, 1)
FAKE_KEY = "ts-test-key-never-logged"


def signals(n=20, refi=0.9, states=3, county=0.2, licensed=4):
    return {
        "fundings_24m": n,
        "refinance_share": refi,
        "states_closed": states,
        "top_county_share": county,
        "licensed_states": licensed,
    }


class RuleTests(TestCase):
    def test_refi_heavy_spread_out_lo_is_dtc(self):
        label, confidence, points = classify_by_rules(signals())
        self.assertEqual((label, points), ("dtc", 4))
        self.assertGreaterEqual(confidence, Decimal("0.60"))

    def test_purchase_heavy_local_lo_is_relationship(self):
        label, _c, points = classify_by_rules(
            signals(refi=0.2, states=1, county=0.8, licensed=1)
        )
        self.assertEqual((label, points), ("relationship", -4))

    def test_mixed_signals_with_enough_data_is_hybrid(self):
        label, _c, _p = classify_by_rules(
            signals(refi=0.5, states=2, county=0.3, licensed=2)
        )
        self.assertEqual(label, "hybrid")

    def test_thin_or_weak_evidence_is_unclear_never_guessed(self):
        self.assertEqual(classify_by_rules(signals(n=3))[0], "unclear")
        self.assertEqual(
            classify_by_rules(signals(n=6, refi=0.5, states=2, county=0.3, licensed=2))[
                0
            ],
            "unclear",
        )


class ClassifierFixture(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.om = BrokerCompany.objects.create(name="OM Mortgage LLC")

        def rep(n, states):
            return BrokerRep.objects.create(
                user_id=3000 + n,
                username=f"lo{n}",
                nmls_id=str(n),
                licensed_states=states,
                broker_company=cls.om,
            )

        cls.dtc = rep(1, ["FL", "GA", "NC", "TX"])
        cls.thin = rep(2, ["TX"])
        cls.mixed = rep(3, ["FL", "TX"])
        for i in range(20):
            cls.loan(cls.dtc, "fha_cash_out", ["TX", "FL", "GA"][i % 3], f"C{i % 5}", i)
        for i in range(6):
            cls.loan(
                cls.mixed,
                "other" if i % 2 else "fha_cash_out",
                "TX",
                f"C{i % 3}",
                i,
                purpose="purchase" if i % 2 else "cash_out",
            )
        cls.loan(cls.thin, "fha_cash_out", "TX", "Harris", 1)
        cls.manager = get_user_model().objects.create_user(
            username="jason", password="x"
        )

    @classmethod
    def loan(cls, rep, product, state, county, i, purpose="cash_out"):
        funded = AS_OF - timedelta(days=10 + 20 * i)
        ClosedLoan.objects.create(
            broker_company=cls.om,
            broker_rep=rep,
            rep_nmls_id=rep.nmls_id,
            product=product,
            purpose=purpose,
            amount=Decimal("250000"),
            state=state,
            county=county,
            submitted_on=funded - timedelta(days=30),
            funded_on=funded,
            outcome="funded",
        )


class ClassifyTests(ClassifierFixture):
    def test_signals_come_from_the_los_own_fundings(self):
        s = production_signals(self.dtc, AS_OF)
        self.assertEqual(s["fundings_24m"], 20)
        self.assertEqual(s["refinance_share"], 1.0)
        self.assertEqual(s["states_closed"], 3)
        self.assertEqual(s["licensed_states"], 4)

    def test_every_label_shows_source_and_confidence_and_is_logged(self):
        classify_company(self.om, AS_OF)
        self.dtc.refresh_from_db()
        self.assertEqual(
            (self.dtc.channel_type, self.dtc.channel_source), ("dtc", "rules")
        )
        self.assertIsNotNone(self.dtc.channel_confidence)
        self.thin.refresh_from_db()
        self.assertEqual(
            (self.thin.channel_type, self.thin.channel_source), ("unclear", "rules")
        )
        self.assertTrue(
            ChannelLabelLog.objects.filter(broker_rep=self.dtc, new_type="dtc").exists()
        )

    def test_jev_is_off_by_default_and_never_called(self):
        self.assertFalse(jev_enabled())
        with patch("sales_app.routing.channel.requests.post") as post:
            classify_rep(self.mixed, AS_OF)
        post.assert_not_called()

    @override_settings(ROUTING_JEV_ENABLED=True, TYPESAFE_API_KEY=FAKE_KEY)
    def test_jev_answers_only_unclear_cases(self):
        response = MagicMock()
        response.json.return_value = {
            "answers": {
                "channel": {
                    "type": "choice",
                    "choice": "relationship",
                    "confidence": 0.82,
                    "probabilities": {
                        "relationship": 0.82,
                        "dtc": 0.1,
                        "hybrid": 0.06,
                        "unclear": 0.02,
                    },
                }
            }
        }
        with patch(
            "sales_app.routing.channel.requests.post", return_value=response
        ) as post:
            classify_rep(self.dtc, AS_OF)  # clear by rules: no call
            post.assert_not_called()
            classify_rep(self.mixed, AS_OF)  # unclear by rules: one call
        post.assert_called_once()
        kwargs = post.call_args.kwargs
        self.assertEqual(kwargs["json"]["model"], "jev-latest")
        self.assertEqual(
            set(kwargs["json"]["questions"]["channel"]["criteria"]),
            {"dtc", "relationship", "hybrid", "unclear"},
        )
        self.assertNotIn(FAKE_KEY, repr(kwargs["json"]))
        self.mixed.refresh_from_db()
        self.assertEqual(
            (
                self.mixed.channel_type,
                self.mixed.channel_source,
                self.mixed.channel_confidence,
            ),
            ("relationship", "jev", Decimal("0.820")),
        )

    @override_settings(ROUTING_JEV_ENABLED=True, TYPESAFE_API_KEY=FAKE_KEY)
    def test_low_confidence_jev_answer_stays_unclear(self):
        response = MagicMock()
        response.json.return_value = {
            "answers": {
                "channel": {
                    "type": "choice",
                    "choice": "dtc",
                    "confidence": 0.41,
                    "probabilities": {},
                }
            }
        }
        with patch("sales_app.routing.channel.requests.post", return_value=response):
            classify_rep(self.mixed, AS_OF)
        self.mixed.refresh_from_db()
        self.assertEqual(
            (self.mixed.channel_type, self.mixed.channel_source), ("unclear", "jev")
        )

    @override_settings(ROUTING_JEV_ENABLED=True, TYPESAFE_API_KEY=FAKE_KEY)
    def test_api_key_never_reaches_logs(self):
        with patch(
            "sales_app.routing.channel.requests.post",
            side_effect=RuntimeError(f"boom Authorization: Bearer {FAKE_KEY}"),
        ), self.assertLogs("sales_app.routing.channel", level=logging.WARNING) as logs:
            classify_rep(self.mixed, AS_OF)
        self.assertNotIn(FAKE_KEY, "\n".join(logs.output))
        self.mixed.refresh_from_db()
        self.assertEqual(self.mixed.channel_type, "unclear")

    def test_override_wins_and_is_logged(self):
        classify_company(self.om, AS_OF)
        override_label(
            self.dtc, "relationship", self.manager, note="Works realtor referrals"
        )
        classify_company(self.om, AS_OF)  # rules never replace an override
        self.dtc.refresh_from_db()
        self.assertEqual(
            (
                self.dtc.channel_type,
                self.dtc.channel_source,
                self.dtc.channel_confidence,
            ),
            ("relationship", "override", Decimal("1.000")),
        )
        log = ChannelLabelLog.objects.filter(new_source="override").get()
        self.assertEqual(
            (log.old_type, log.new_type, log.actor_username, log.note),
            ("dtc", "relationship", "jason", "Works realtor referrals"),
        )

    def test_override_refuses_unknown_label(self):
        with self.assertRaises(ValueError):
            override_label(self.dtc, "cold-caller", self.manager)

    def test_command_classifies_a_company(self):
        out = StringIO()
        call_command("classify_channels", "--company", "OM Mortgage LLC", stdout=out)
        self.assertIn("3 loan officers", out.getvalue())
