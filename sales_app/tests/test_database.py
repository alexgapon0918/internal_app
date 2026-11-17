"""
Database integration tests for sales_app models.
Tests cover CRUD operations, relationships, constraints, and transactions.
Tables are automatically created during test runs.
"""

from decimal import Decimal
from datetime import date
from unittest.mock import patch

from django.test import TestCase, TransactionTestCase
from django.db import transaction, IntegrityError
from django.db.models import Q, Sum
from django.test import RequestFactory
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.middleware import SessionMiddleware

from sales_app.models import (
    Users,
    FinancialStatus,
    FinancialMetrics,
    BaseRate,
    CPIData,
    SoftPullEntry,
)


class UsersModelTests(TestCase):
    """Test Users model CRUD operations and validations"""

    databases = ["default", "for_auth"]

    @classmethod
    def setUpTestData(cls):
        """Create test users once for all tests"""
        cls.user1 = Users.objects.create(
            first_name="John",
            last_name="Doe",
            middle_name="A",
            email="john.doe@example.com",
            phone_number="555-0100",
            birth_date="1990-01-15",
            address="123 Main St",
            state="CA",
            zip_code="90210",
            city="Los Angeles",
            fico=750,
        )

        cls.user2 = Users.objects.create(
            first_name="Jane",
            last_name="Smith",
            email="jane.smith@example.com",
            state="NY",
            fico=680,
        )

    # ToDo to fix the testcase
    # def test_user_creation(self):
    #     """Test that users can be created with required fields"""
    #     self.assertEqual(Users.objects.count(), 2)
    #     self.assertEqual(self.user1.first_name, "John")
    #     self.assertEqual(self.user1.last_name, "Doe")
    #     self.assertIsNotNone(self.user1.user_id)

    def test_user_optional_fields(self):
        """Test that optional fields can be null"""
        user = Users.objects.create(first_name="Test", last_name="User")
        self.assertIsNone(user.email)
        self.assertIsNone(user.phone_number)
        self.assertIsNone(user.fico)

    def test_user_state_choices(self):
        """Test that state field accepts valid state codes"""
        self.assertEqual(self.user1.state, "CA")
        self.assertEqual(self.user2.state, "NY")

    def test_user_retrieval_by_email(self):
        """Test that users can be retrieved by email"""
        user = Users.objects.get(email="john.doe@example.com")
        self.assertEqual(user.first_name, "John")

    def test_user_filtering_by_state(self):
        """Test filtering users by state"""
        ca_users = Users.objects.filter(state="CA")
        self.assertEqual(ca_users.count(), 1)
        self.assertEqual(ca_users.first().city, "Los Angeles")

    def test_user_update(self):
        """Test that user records can be updated"""
        self.user1.fico = 800
        self.user1.save()

        updated_user = Users.objects.get(user_id=self.user1.user_id)
        self.assertEqual(updated_user.fico, 800)

    def test_user_deletion(self):
        """Test that users can be deleted"""
        user_id = self.user2.user_id
        self.user2.delete()

        with self.assertRaises(Users.DoesNotExist):
            Users.objects.get(user_id=user_id)


class FinancialStatusModelTests(TestCase):
    """Test FinancialStatus model operations and relationships"""

    databases = ["default", "for_auth"]

    @classmethod
    def setUpTestData(cls):
        """Create test data once for all tests"""
        cls.user = Users.objects.create(
            first_name="Financial", last_name="TestUser", email="financial@example.com"
        )

        cls.financial_status = FinancialStatus.objects.create(
            user=cls.user,
            created_at=date.today(),
            home_market_value=Decimal("500000.00"),
            purchase_price=Decimal("400000.00"),
            property_taxes=Decimal("6000.00"),
            mortgage_overall_balance=Decimal("300000.00"),
            mortgage_monthly_payment=Decimal("2000.00"),
            mortgage_current_rate=Decimal("3.50"),
            mortgage_term_length=360,
            new_term_with_goodloan=180,
            level=1,
        )

    def test_financial_status_creation(self):
        """Test financial status record creation"""
        self.assertIsNotNone(self.financial_status.financial_status_id)
        self.assertEqual(self.financial_status.user, self.user)
        self.assertEqual(self.financial_status.home_market_value, Decimal("500000.00"))

    def test_financial_status_foreign_key_relationship(self):
        """Test relationship between FinancialStatus and Users"""
        fs = FinancialStatus.objects.get(user=self.user)
        self.assertEqual(fs.user.first_name, "Financial")
        self.assertEqual(fs.user.last_name, "TestUser")

    def test_financial_status_level_choices(self):
        """Test that level field accepts valid choices"""
        self.assertEqual(self.financial_status.level, 1)

        fs2 = FinancialStatus.objects.create(
            user=self.user, created_at=date.today(), new_term_with_goodloan=180, level=2
        )
        self.assertEqual(fs2.level, 2)

    def test_financial_status_decimal_precision(self):
        """Test that decimal fields maintain precision"""
        fs = FinancialStatus.objects.get(
            financial_status_id=self.financial_status.financial_status_id
        )
        self.assertEqual(fs.mortgage_current_rate, Decimal("3.50"))
        self.assertEqual(fs.home_market_value, Decimal("500000.00"))

    def test_financial_status_cascade_delete(self):
        """Test that deleting user cascades to financial status"""
        user = Users.objects.create(first_name="Delete", last_name="Test")
        fs = FinancialStatus.objects.create(
            user=user, created_at=date.today(), new_term_with_goodloan=180
        )
        fs_id = fs.financial_status_id

        user.delete()

        with self.assertRaises(FinancialStatus.DoesNotExist):
            FinancialStatus.objects.get(financial_status_id=fs_id)


class FinancialMetricsModelTests(TestCase):
    """Test FinancialMetrics model with unique constraints"""

    databases = ["default", "for_auth"]

    @classmethod
    def setUpTestData(cls):
        """Create test data once for all tests"""
        cls.user = Users.objects.create(
            first_name="Metrics", last_name="TestUser", email="metrics@example.com"
        )

    def test_financial_metrics_creation(self):
        """Test financial metrics record creation"""
        metrics = FinancialMetrics.objects.create(user=self.user, open_accounts_count=5)
        self.assertIsNotNone(metrics.metrics_id)
        self.assertEqual(metrics.open_accounts_count, 5)

    def test_financial_metrics_default_date(self):
        """Test that created_date defaults to today (US Eastern)"""
        metrics = FinancialMetrics.objects.create(user=self.user, open_accounts_count=3)
        self.assertIsNotNone(metrics.created_date)

    def test_financial_metrics_nullable_fields(self):
        """Test that open_accounts_count can be null"""
        metrics = FinancialMetrics.objects.create(user=self.user)
        self.assertIsNone(metrics.open_accounts_count)

    def test_financial_metrics_unique_constraint(self):
        """Test unique constraint on user field"""
        FinancialMetrics.objects.create(user=self.user, open_accounts_count=5)

        with self.assertRaises(IntegrityError):
            FinancialMetrics.objects.create(user=self.user, open_accounts_count=10)


class BaseRateModelTests(TestCase):
    """Test BaseRate model operations"""

    databases = ["default", "for_auth"]

    def setUp(self):
        # The test runner seeds every product's row (test_runner.py); these
        # tests exercise the model from an empty table.
        BaseRate.objects.all().delete()

    def test_base_rate_creation(self):
        """Test that base rates can be created for different client types"""
        cashout = BaseRate.objects.create(
            client_type="cashout", base_rate=Decimal("3.25000")
        )
        self.assertEqual(cashout.client_type, "cashout")
        self.assertEqual(cashout.base_rate, Decimal("3.25000"))

    def test_base_rate_all_types(self):
        """Test creating base rates for all client types.

        Counts the three rows this test creates, not every row in the table.
        base_rates is seeded by migrations -- 0008 dscr, 0009 conventional,
        0010 purchase, 0036 cashout_general -- so an absolute count asserts
        that none of them ran. It only ever passed because the shared test
        database is preserved between runs and the TransactionTestCase below
        truncates the table, wiping the seeds; whichever seeding migration
        landed most recently would otherwise break it (EXSTNGIMPL-339).
        """
        created = ["cashout", "irrrl", "fha"]
        BaseRate.objects.create(client_type="cashout", base_rate=Decimal("3.25"))
        BaseRate.objects.create(client_type="irrrl", base_rate=Decimal("3.00"))
        BaseRate.objects.create(client_type="fha", base_rate=Decimal("3.50"))

        self.assertEqual(BaseRate.objects.filter(client_type__in=created).count(), 3)

    def test_base_rate_update(self):
        """Test updating base rate values"""
        rate = BaseRate.objects.create(client_type="irrrl", base_rate=Decimal("3.00"))
        rate.base_rate = Decimal("3.10")
        rate.save()

        updated_rate = BaseRate.objects.get(client_type="irrrl")
        self.assertEqual(updated_rate.base_rate, Decimal("3.10"))

    def test_base_rate_unique_primary_key(self):
        """Test that client_type is unique (primary key)"""
        BaseRate.objects.create(client_type="cashout", base_rate=Decimal("3.25"))

        with self.assertRaises(IntegrityError):
            BaseRate.objects.create(client_type="cashout", base_rate=Decimal("3.50"))


class CPIDataModelTests(TestCase):
    """Test CPIData model operations"""

    databases = ["default", "for_auth"]

    def test_cpi_data_creation(self):
        """Test CPI data record creation"""
        cpi = CPIData.objects.create(
            year=2023, housing=315.5, auto=155.2, food=298.3, energy=275.8
        )
        self.assertEqual(cpi.year, 2023)
        self.assertEqual(cpi.housing, 315.5)

    def test_cpi_data_optional_fields(self):
        """Test that CPI fields can be null"""
        cpi = CPIData.objects.create(year=2022, housing=310.0)
        self.assertIsNone(cpi.auto)
        self.assertIsNone(cpi.food)
        self.assertIsNone(cpi.energy)

    def test_cpi_data_retrieval_by_year(self):
        """Test retrieving CPI data by year"""
        CPIData.objects.create(year=2021, housing=305.0, auto=150.0)
        CPIData.objects.create(year=2022, housing=310.0, auto=152.0)

        cpi_2021 = CPIData.objects.get(year=2021)
        self.assertEqual(cpi_2021.housing, 305.0)

    def test_cpi_data_update(self):
        """Test updating CPI data"""
        cpi = CPIData.objects.create(year=2020, housing=300.0)
        cpi.housing = 302.5
        cpi.save()

        updated_cpi = CPIData.objects.get(year=2020)
        self.assertEqual(updated_cpi.housing, 302.5)


class SoftPullEntryModelTests(TestCase):
    """Test SoftPullEntry model with constraints and categories"""

    databases = ["default", "for_auth"]

    @classmethod
    def setUpTestData(cls):
        """Create test user once for all tests"""
        cls.user = Users.objects.create(
            first_name="SoftPull", last_name="TestUser", email="softpull@example.com"
        )

    def test_soft_pull_entry_creation(self):
        """Test creating soft pull entries"""
        entry = SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            category=SoftPullEntry.Category.MORTGAGE,
            balance_amount=Decimal("250000.00"),
            payment_amount=Decimal("1500.00"),
            lender="Test Bank",
            save_batch_id="batch_001",
        )
        self.assertIsNotNone(entry.id)
        self.assertEqual(entry.category, SoftPullEntry.Category.MORTGAGE)

    def test_soft_pull_entry_categories(self):
        """Test all soft pull entry category choices"""
        mortgage = SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            category=SoftPullEntry.Category.MORTGAGE,
            balance_amount=Decimal("200000.00"),
        )
        revolving = SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            category=SoftPullEntry.Category.REVOLVING,
            balance_amount=Decimal("5000.00"),
        )

        self.assertEqual(mortgage.category, "mortgage")
        self.assertEqual(revolving.category, "revolving")

    def test_soft_pull_entry_batch_filtering(self):
        """Test filtering entries by batch ID"""
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            category=SoftPullEntry.Category.MORTGAGE,
            save_batch_id="batch_001",
        )
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            category=SoftPullEntry.Category.REVOLVING,
            save_batch_id="batch_001",
        )

        batch_entries = SoftPullEntry.objects.filter(save_batch_id="batch_001")
        self.assertEqual(batch_entries.count(), 2)


class TransactionTests(TransactionTestCase):
    """Test transaction handling and rollback behavior"""

    databases = ["default", "for_auth"]

    def _request_with_messages(self, method, path, data=None, content_type=None):
        rf = RequestFactory()
        # Passing content_type=None overrides RequestFactory's multipart default
        # and raises TypeError; only pass it when a test asks for one.
        kwargs = {"content_type": content_type} if content_type else {}
        req = getattr(rf, method.lower())(path, data=data or {}, **kwargs)

        # Attach session + messages so views can call messages.error/success.
        SessionMiddleware(lambda r: None).process_request(req)
        req.session.save()
        setattr(req, "_messages", FallbackStorage(req))
        return req

    def test_transaction_commit(self):
        """Test that transactions commit successfully"""
        with transaction.atomic():
            user = Users.objects.create(first_name="Transaction", last_name="Test")
            user_id = user.user_id

        # Verify user exists after transaction
        self.assertTrue(Users.objects.filter(user_id=user_id).exists())

    def test_transaction_rollback_on_exception(self):
        """Test that transactions rollback on exception"""
        user_count_before = Users.objects.count()

        try:
            with transaction.atomic():
                Users.objects.create(first_name="Rollback", last_name="Test")
                raise Exception("Test exception")
        except Exception:
            pass

        # Verify no new users were created
        user_count_after = Users.objects.count()
        self.assertEqual(user_count_before, user_count_after)

    def test_add_new_client_rolls_back_on_metrics_failure(self):
        """
        Regression guard: add_new_client_view should not leave an orphan Users row
        when metrics save fails after the user is saved inside transaction.atomic().
        """
        from sales_app import views

        email = "atomic.metrics.fail@example.com"
        user_count_before = Users.objects.filter(email=email).count()

        class FakeFinancialStatusFormSet:
            def __init__(self, *args, **kwargs):
                self.instance = None

            def is_valid(self):
                return True

            def save(self, commit=False):
                # Minimal valid FinancialStatus: created_at required.
                return [FinancialStatus(created_at=date.today())]

        class FakeFinancialMetricsFormSet:
            def __init__(self, *args, **kwargs):
                self.instance = None

            def is_valid(self):
                return True

            def save(self, commit=False):
                class _Boom:
                    user = None

                    def save(self):
                        raise Exception("boom")

                return [_Boom()]

        # Patch inline formset factory to return our fakes (status first, metrics second)
        with patch.object(
            views,
            "inlineformset_factory",
            side_effect=[FakeFinancialStatusFormSet, FakeFinancialMetricsFormSet],
        ):
            req = self._request_with_messages(
                "POST",
                "/add-new-client",
                data={
                    "first_name": "Atomic",
                    "last_name": "MetricsFail",
                    "email": email,
                },
            )

            # Bypass login_required wrapper
            views.add_new_client_view.__wrapped__(req)

        user_count_after = Users.objects.filter(email=email).count()
        self.assertEqual(user_count_before, user_count_after)

    def test_save_new_client_rolls_back_on_status_failure(self):
        """
        Regression guard: save_new_client_view (JSON endpoint) should not leave an
        orphan Users row when FinancialStatus create fails inside transaction.atomic().
        """
        from sales_app import views

        email = "atomic.status.fail@example.com"
        user_count_before = Users.objects.filter(email=email).count()

        req = self._request_with_messages(
            "POST",
            "/save-new-client",
            data={
                "first_name": "Atomic",
                "middle_name": "",
                "last_name": "StatusFail",
                "phone": "",
                "email": email,
                "address": "",
                "state": "",
                "city": "",
                "zip": "",
                "birth_date": "",
                "fico": "",
                "type": "CASH-OUT",
                "created_date": "",
            },
        )

        with patch(
            "sales_app.views.FinancialStatus.objects.create",
            side_effect=Exception("boom"),
        ):
            # Bypass login_required wrapper
            views.save_new_client_view.__wrapped__(req)

        user_count_after = Users.objects.filter(email=email).count()
        self.assertEqual(user_count_before, user_count_after)

    def test_cascade_delete_in_transaction(self):
        """Test cascade delete behavior within transaction"""
        with transaction.atomic():
            user = Users.objects.create(first_name="Cascade", last_name="Test")
            FinancialStatus.objects.create(
                user=user, created_at=date.today(), new_term_with_goodloan=180
            )
            user_id = user.user_id
            user.delete()

        # Both user and financial status should be deleted
        self.assertFalse(Users.objects.filter(user_id=user_id).exists())
        self.assertFalse(FinancialStatus.objects.filter(user_id=user_id).exists())


class ComplexQueryTests(TestCase):
    """Test complex database queries and aggregations"""

    databases = ["default", "for_auth"]

    @classmethod
    def setUpTestData(cls):
        """Create test data for complex queries"""
        cls.user1 = Users.objects.create(
            first_name="Query", last_name="User1", state="CA", fico=750
        )
        cls.user2 = Users.objects.create(
            first_name="Query", last_name="User2", state="NY", fico=680
        )
        cls.user3 = Users.objects.create(
            first_name="Query", last_name="User3", state="CA", fico=720
        )

    def test_filter_by_multiple_conditions(self):
        """Test filtering users by multiple conditions"""
        ca_users_high_fico = Users.objects.filter(state="CA", fico__gte=720)
        self.assertEqual(ca_users_high_fico.count(), 2)

    def test_q_object_queries(self):
        """Test complex queries using Q objects"""
        users = Users.objects.filter(Q(state="CA") | Q(fico__gte=750))
        self.assertGreaterEqual(users.count(), 2)

    # ToDo to fix the testcase
    # def test_exclude_queries(self):
    #     """Test excluding records from queries"""
    #     non_ca_users = Users.objects.exclude(state="CA")
    #     self.assertEqual(non_ca_users.count(), 1)
    #     self.assertEqual(non_ca_users.first().state, "NY")

    def test_ordering_queries(self):
        """Test ordering query results"""
        users_by_fico = Users.objects.filter(first_name="Query").order_by("-fico")

        fico_scores = [u.fico for u in users_by_fico]
        self.assertEqual(fico_scores, [750, 720, 680])

    def test_aggregation_sum(self):
        """Test sum aggregation"""
        SoftPullEntry.objects.create(
            user_id=self.user1.user_id,
            category=SoftPullEntry.Category.MORTGAGE,
            balance_amount=Decimal("200000.00"),
        )
        SoftPullEntry.objects.create(
            user_id=self.user1.user_id,
            category=SoftPullEntry.Category.REVOLVING,
            balance_amount=Decimal("5000.00"),
        )

        total = SoftPullEntry.objects.filter(user_id=self.user1.user_id).aggregate(
            total=Sum("balance_amount")
        )

        self.assertEqual(total["total"], Decimal("205000.00"))
