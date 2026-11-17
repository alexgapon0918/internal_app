"""Choosing who to fetch, and stopping when the allowance runs out.

The selection logic is pure so it can be tested without a vendor or a users
table. The command wires it to the queryset.

TestCase: PropertyRecord is managed=True and the cooldown reads it.
"""

from datetime import datetime, timedelta, timezone as dt_timezone

from django.test import SimpleTestCase, TestCase

from sales_app.completeness.fetch import (
    COOLDOWN_DAYS,
    NOT_FOUND_COOLDOWN_DAYS,
    needs_fetch,
    plan_fetch,
)
from sales_app.models import PropertyRecord

NOW = datetime(2026, 8, 17, 12, 0, tzinfo=dt_timezone.utc)


class NeedsFetchTests(SimpleTestCase):
    def test_a_client_with_no_record_needs_one(self):
        self.assertTrue(needs_fetch(None, NOW))

    def test_a_recent_hit_is_skipped(self):
        record = PropertyRecord(outcome="hit", fetched_at=NOW - timedelta(days=10))
        self.assertFalse(needs_fetch(record, NOW))

    def test_a_stale_hit_is_refetched(self):
        record = PropertyRecord(
            outcome="hit", fetched_at=NOW - timedelta(days=COOLDOWN_DAYS + 1)
        )
        self.assertTrue(needs_fetch(record, NOW))

    def test_a_recent_miss_is_skipped_for_longer(self):
        """An address does not start resolving; re-asking is pure waste."""
        record = PropertyRecord(
            outcome="not_found", fetched_at=NOW - timedelta(days=COOLDOWN_DAYS + 1)
        )
        self.assertFalse(needs_fetch(record, NOW))

    def test_a_very_stale_miss_is_eventually_retried(self):
        record = PropertyRecord(
            outcome="not_found",
            fetched_at=NOW - timedelta(days=NOT_FOUND_COOLDOWN_DAYS + 1),
        )
        self.assertTrue(needs_fetch(record, NOW))

    def test_refresh_overrides_the_cooldown(self):
        record = PropertyRecord(outcome="hit", fetched_at=NOW)
        self.assertTrue(needs_fetch(record, NOW, refresh=True))

    def test_an_error_is_always_retried(self):
        """An error means we never got an answer, not that there is none."""
        record = PropertyRecord(outcome="error", fetched_at=NOW)
        self.assertTrue(needs_fetch(record, NOW))


class PlanFetchTests(TestCase):
    def test_caps_at_the_remaining_allowance(self):
        plan = plan_fetch([1, 2, 3, 4, 5], remaining=2, max_calls=None, now=NOW)
        self.assertEqual(plan.to_call, [1, 2])
        self.assertEqual(plan.skipped_for_budget, 3)

    def test_max_calls_can_be_stricter_than_the_allowance(self):
        plan = plan_fetch([1, 2, 3, 4, 5], remaining=100, max_calls=2, now=NOW)
        self.assertEqual(plan.to_call, [1, 2])

    def test_the_allowance_wins_when_it_is_stricter(self):
        plan = plan_fetch([1, 2, 3, 4, 5], remaining=1, max_calls=4, now=NOW)
        self.assertEqual(plan.to_call, [1])

    def test_no_allowance_left_plans_nothing(self):
        plan = plan_fetch([1, 2, 3], remaining=0, max_calls=None, now=NOW)
        self.assertEqual(plan.to_call, [])
        self.assertEqual(plan.skipped_for_budget, 3)

    def test_clients_on_cooldown_are_dropped_before_the_cap(self):
        PropertyRecord.objects.create(
            user_id=2, address_used="X", outcome="hit", fetched_at=NOW
        )
        plan = plan_fetch([1, 2, 3], remaining=10, max_calls=None, now=NOW)
        self.assertEqual(plan.to_call, [1, 3])
        self.assertEqual(plan.skipped_for_cooldown, 1)
