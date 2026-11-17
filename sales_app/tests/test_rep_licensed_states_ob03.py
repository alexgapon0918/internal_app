"""OB-3 (EXSTNGIMPL-495): licensed states on the loan officer record.

Covers the model rule (an active LO needs an NMLS ID and a valid state),
transfers (only a licensed, active LO can receive one; a telemarketer never
can), the admin checklist, the pilot seed and the migration's reversibility.
"""

import importlib
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase

from sales_app.admin import BrokerRepForm
from sales_app.models import BrokerCompany, BrokerRep
from sales_app.org_scope import can_receive_transfer


def make_user(username):
    return get_user_model().objects.create_user(username=username, password="x")


class LicensedStatesModelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.om = BrokerCompany.objects.create(name="OM Mortgage LLC")

    def rep(self, username="lo1", **fields):
        fields.setdefault("broker_company", self.om)
        return BrokerRep(user_id=make_user(username).pk, username=username, **fields)

    def test_defaults_to_no_states(self):
        rep = self.rep()
        rep.save()
        rep.refresh_from_db()
        self.assertEqual(rep.licensed_states, [])

    def test_clean_normalises_case_order_and_duplicates(self):
        rep = self.rep(nmls_id="111", licensed_states=["tx", "FL", "TX "])
        rep.clean()
        self.assertEqual(rep.licensed_states, ["FL", "TX"])

    def test_clean_rejects_unknown_state(self):
        rep = self.rep(nmls_id="111", licensed_states=["TX", "ZZ"])
        with self.assertRaises(ValidationError) as ctx:
            rep.clean()
        self.assertIn("ZZ", str(ctx.exception))

    def test_active_lo_needs_nmls_id(self):
        rep = self.rep(licensed_states=["TX"])
        with self.assertRaises(ValidationError) as ctx:
            rep.clean()
        self.assertIn("nmls_id", ctx.exception.message_dict)

    def test_active_lo_needs_a_state(self):
        rep = self.rep(nmls_id="111")
        with self.assertRaises(ValidationError) as ctx:
            rep.clean()
        self.assertIn("licensed_states", ctx.exception.message_dict)

    def test_inactive_lo_may_have_no_states(self):
        self.rep(active=False).clean()

    def test_is_licensed_in_ignores_case(self):
        rep = self.rep(licensed_states=["TX"])
        self.assertTrue(rep.is_licensed_in("tx"))
        self.assertFalse(rep.is_licensed_in("FL"))
        self.assertFalse(rep.is_licensed_in(None))


class TransferTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        om = BrokerCompany.objects.create(name="OM Mortgage LLC")
        cls.lo = make_user("lo1")
        BrokerRep.objects.create(
            user_id=cls.lo.pk,
            username="lo1",
            nmls_id="111",
            licensed_states=["FL", "TX"],
            broker_company=om,
        )
        cls.gone = make_user("lo2")
        BrokerRep.objects.create(
            user_id=cls.gone.pk,
            username="lo2",
            nmls_id="222",
            licensed_states=["TX"],
            broker_company=om,
            active=False,
        )
        cls.telemarketer = make_user("tm1")

    def test_licensed_lo_can_receive_in_their_states_only(self):
        self.assertTrue(can_receive_transfer(self.lo.pk, "TX"))
        self.assertTrue(can_receive_transfer(self.lo.pk, "fl"))
        self.assertFalse(can_receive_transfer(self.lo.pk, "GA"))

    def test_telemarketer_never_receives_a_transfer(self):
        for state in ("TX", "FL", "GA"):
            self.assertFalse(can_receive_transfer(self.telemarketer.pk, state))

    def test_inactive_lo_cannot_receive(self):
        self.assertFalse(can_receive_transfer(self.gone.pk, "TX"))

    def test_blank_state_never_matches(self):
        self.assertFalse(can_receive_transfer(self.lo.pk, ""))
        self.assertFalse(can_receive_transfer(self.lo.pk, None))


class AdminFormTests(TestCase):
    def test_checklist_saves_a_list_of_codes(self):
        om = BrokerCompany.objects.create(name="OM Mortgage LLC")
        user = make_user("lo1")
        form = BrokerRepForm(
            data={
                "user_id": user.pk,
                "username": "lo1",
                "full_name": "",
                "nmls_id": "111",
                "broker_company": om.pk,
                "licensed_states": ["TX", "GA"],
                "channel_type": "unclear",
                "active": "on",
                "created_at": "2026-10-21 12:00:00",
            }
        )
        self.assertTrue(form.is_valid(), form.errors)
        rep = form.save()
        rep.refresh_from_db()
        self.assertEqual(rep.licensed_states, ["GA", "TX"])

    def test_active_lo_without_state_is_rejected_in_admin(self):
        om = BrokerCompany.objects.create(name="OM Mortgage LLC")
        form = BrokerRepForm(
            data={
                "user_id": make_user("lo1").pk,
                "username": "lo1",
                "nmls_id": "111",
                "broker_company": om.pk,
                "active": "on",
                "created_at": "2026-10-21 12:00:00",
            }
        )
        self.assertFalse(form.is_valid())
        self.assertIn("licensed_states", form.errors)


class SeedTests(TestCase):
    def test_seed_sets_states_and_is_idempotent(self):
        make_user("alice")
        make_user("bob")
        args = ["--reps", "alice:111:TX|fl,bob:222:GA|ZZ"]
        err = StringIO()
        call_command("seed_pilot_org", *args, stdout=StringIO(), stderr=err)
        call_command("seed_pilot_org", *args, stdout=StringIO(), stderr=StringIO())
        alice = BrokerRep.objects.get(username="alice")
        bob = BrokerRep.objects.get(username="bob")
        self.assertEqual(alice.licensed_states, ["FL", "TX"])
        self.assertEqual(bob.licensed_states, ["GA"])
        self.assertIn("ZZ", err.getvalue())
        self.assertEqual(BrokerRep.objects.count(), 2)

    def test_seed_without_states_still_works(self):
        make_user("alice")
        call_command(
            "seed_pilot_org",
            "--reps",
            "alice:111",
            stdout=StringIO(),
            stderr=StringIO(),
        )
        self.assertEqual(BrokerRep.objects.get(username="alice").licensed_states, [])


class MigrationTests(TestCase):
    def test_migration_is_reversible(self):
        module = importlib.import_module(
            "sales_app.migrations.0071_rep_licensed_states_ob03"
        )
        for op in module.Migration.operations:
            self.assertTrue(op.reversible, op)
