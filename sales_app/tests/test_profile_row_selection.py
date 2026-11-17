"""The profile page must show the client's NEWEST financial_status row.

Owner decision 2026-08-17, restated 2026-08-18: "it must show new data."

``get_user_financial_data`` used ``user.financialstatus_set.first()``.
FinancialStatus declares no Meta ordering, so Django's ``.first()`` falls back
to ``order_by('pk')`` on an unordered queryset and returns the LOWEST
financial_status_id -- the OLDEST row. The dashboard meanwhile ranks by
``-created_at``, so the same client's savings figure and profile page were
built from different rows.

``_soft_pull_entries_for`` deliberately replicated the old rule so the two
could not drift apart; its docstring said so. Both move together here.

Real ORM against isa_test_db -- FinancialStatus is managed=False but the table
exists there. See test_completeness_selection.py's module docstring.
"""

from datetime import date
from decimal import Decimal

from django.test import TestCase

from sales_app.models import FieldProvenance, FinancialStatus, Users
from sales_app.provenance import ESTIMATED, FILE
from sales_app.views import _soft_pull_entries_for, get_user_financial_data


class ProfileShowsTheNewestRowTests(TestCase):
    UID = 9301

    def setUp(self):
        Users.objects.create(
            user_id=self.UID,
            first_name="Test",
            last_name="User9301",
            address="1 Test St",
            zip_code="92101",
            city="San Diego",
            state="CA",
            email="test9301@example.com",
            phone_number="6195550101",
        )
        # created first, so the LOWER id -- this is what the page used to show
        self.oldest = FinancialStatus.objects.create(
            user_id=self.UID,
            created_at=date(2024, 3, 1),
            new_term_with_goodloan=180,
            level=1,
            home_market_value=Decimal("300000.00"),
            purchase_price=Decimal("300000.00"),
            lender="OLD BUREAU LENDER",
        )
        self.newest = FinancialStatus.objects.create(
            user_id=self.UID,
            created_at=date(2026, 1, 22),
            new_term_with_goodloan=180,
            level=1,
            home_market_value=Decimal("450000.00"),
            purchase_price=Decimal("300000.00"),
            lender="NEW BUREAU LENDER",
        )

    def test_the_profile_uses_the_newest_row(self):
        data = get_user_financial_data(self.UID)
        self.assertEqual(
            data["financial_status"].financial_status_id,
            self.newest.financial_status_id,
        )

    def test_the_profile_does_not_use_the_oldest_row(self):
        """Named separately: this is the bug, and it should fail loudly."""
        data = get_user_financial_data(self.UID)
        self.assertNotEqual(
            data["financial_status"].financial_status_id,
            self.oldest.financial_status_id,
        )

    def test_the_displayed_values_come_from_the_newest_row(self):
        data = get_user_financial_data(self.UID)
        self.assertEqual(data["financial_status"].lender, "NEW BUREAU LENDER")

    def test_soft_pull_entries_deliberately_stay_on_the_oldest_row(self):
        """NOT an oversight -- the opposite of what the profile now does.

        Soft-pull entries are written against a row by three writers, all of
        which target the lowest financial_status_id. This reader is coupled to
        them, not to the profile's display row. Pointing it at the newest row
        would hide every entry already stored in production for the 3,271
        clients with more than one row. Re-pointing the cluster is a data
        migration with its own decision attached; this test records that the
        split is deliberate so nobody "fixes" it by halves.

        Asserts on the query rather than by inserting rows: the shared CI
        database has a NOT NULL ``ownership`` column that neither the model
        nor production has, so any INSERT into soft_pull_entries fails there.
        Nothing about this test needs a row to exist -- only which
        financial_status_id the reader scopes to.
        """
        sql = str(_soft_pull_entries_for(self.UID).query)
        self.assertIn(str(self.oldest.financial_status_id), sql)
        self.assertNotIn(str(self.newest.financial_status_id), sql)


class ProvenanceFollowsTheDisplayedRowTests(TestCase):
    """A provenance exception must colour the row the page shows, not the client.

    EXSTNGIMPL-315 follow-up. The exception was stored per user_id while the
    rate it describes lives per financial_status row, so 168 of 8,043 clients
    were shown a yellow "Estimated" dot on a rate their file really reported --
    the exception belonged to an older row the page never renders.
    """

    UID = 9302

    def setUp(self):
        Users.objects.create(
            user_id=self.UID, first_name="Test", last_name="User9302",
            address="2 Test St", zip_code="92101", city="San Diego",
            state="CA", email="test9302@example.com", phone_number="6195550102",
        )
        self.repaired = FinancialStatus.objects.create(
            user_id=self.UID, created_at=date(2024, 3, 1),
            new_term_with_goodloan=180, level=1,
            home_market_value=Decimal("300000.00"),
            purchase_price=Decimal("300000.00"),
            mortgage_overall_balance=Decimal("200000.00"),
            mortgage_current_rate=Decimal("5.75"),   # the value the repair wrote
        )
        self.reported = FinancialStatus.objects.create(
            user_id=self.UID, created_at=date(2026, 1, 22),
            new_term_with_goodloan=180, level=1,
            home_market_value=Decimal("450000.00"),
            purchase_price=Decimal("300000.00"),
            mortgage_overall_balance=Decimal("200000.00"),
            mortgage_current_rate=Decimal("4.15"),   # genuinely reported
        )

    def test_an_exception_on_an_older_row_does_not_colour_the_displayed_rate(self):
        FieldProvenance.objects.create(
            user_id=self.UID, field_key="mortgageCurrentRate",
            source="estimated",
            financial_status_id=self.repaired.financial_status_id,
        )
        data = get_user_financial_data(self.UID)
        self.assertIs(data["provenance"]["mortgageCurrentRate"], FILE)

    def test_an_exception_on_the_displayed_row_still_colours_it(self):
        FieldProvenance.objects.create(
            user_id=self.UID, field_key="mortgageCurrentRate",
            source="estimated",
            financial_status_id=self.reported.financial_status_id,
        )
        data = get_user_financial_data(self.UID)
        self.assertIs(data["provenance"]["mortgageCurrentRate"], ESTIMATED)

    def test_a_legacy_exception_naming_no_row_still_colours_the_page(self):
        """The 8,043 rows in production name no row. Until the backfill runs
        they must behave exactly as they do today."""
        FieldProvenance.objects.create(
            user_id=self.UID, field_key="mortgageCurrentRate",
            source="estimated", financial_status_id=None,
        )
        data = get_user_financial_data(self.UID)
        self.assertIs(data["provenance"]["mortgageCurrentRate"], ESTIMATED)
