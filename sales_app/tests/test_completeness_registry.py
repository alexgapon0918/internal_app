"""The registry is the single definition of "what the profile should have".

Only fields the profile actually RENDERS get an entry -- a blank column nobody
displays is not a gap. deed_path is set only where a path has been confirmed to
exist in a real PropertyDetail payload; guessing one produces a report that
promises coverage the vendor never returns.

SimpleTestCase with unsaved model instances: Users and FinancialStatus are
managed=False and the test runner does not create their tables.
"""

from decimal import Decimal

from django.test import SimpleTestCase

from sales_app.completeness.registry import (
    FIELDS,
    GROUPS,
    SOURCES,
    Field,
    deed_fillable_fields,
    field_by_key,
)
from sales_app.completeness.status import Status
from sales_app.models import FinancialStatus, Users


def build_user(**overrides):
    values = dict(
        user_id=183058,
        first_name="DAN",
        last_name="SCHUMACHER",
        email="dan@example.com",
        phone_number="+17018660908",
        birth_date="197908",
        address="30485 RIVER POINTE TRL",
        state="MN",
        zip_code="56586",
        city="UNDERWOOD",
        fico=784,
    )
    values.update(overrides)
    return Users(**values)


def build_status(**overrides):
    values = dict(
        financial_status_id=229612,
        lender="ROCKET MORTGAGE",
        home_market_value=Decimal("410000.00"),
        mortgage_overall_balance=Decimal("254000.00"),
        mortgage_current_rate=Decimal("5.75"),
        mortgage_monthly_payment=Decimal("2280.00"),
        mortgage_term_length=360,
        original_loan_amount=Decimal("300000.00"),
        original_loan_date="202004",
        purchase_date="201806",
        purchase_price=Decimal("320000.00"),
        property_taxes=Decimal("4200.00"),
        homeowners_insurance_annual=Decimal("1800.00"),
        wife_husband_names="JANE SCHUMACHER",
        resolving_debt=Decimal("8400.00"),
        installment_debt=Decimal("12500.00"),
        auto_loan_total_balance=Decimal("21000.00"),
        student_loan_balance=Decimal("0.00"),
        heloc_balance=Decimal("15000.00"),
        cached_monthly_savings=Decimal("312.50"),
    )
    values.update(overrides)
    return FinancialStatus(**values)


class RegistryShapeTests(SimpleTestCase):
    def test_registry_has_exactly_27_fields(self):
        """Not a floor check: changing this number is a deliberate scope
        change to what the census tracks, so pin it exactly."""
        self.assertEqual(len(FIELDS), 27)

    def test_exactly_five_fields_are_deed_fillable(self):
        """Four from prior work, plus original_date once documentDate was recorded.

        A count, not a list, so adding a deed_path is a deliberate act: each
        one widens who the backfill targets and therefore what it spends.
        """
        confirmed = [f for f in FIELDS if f.deed_path is not None]
        self.assertEqual(len(confirmed), 5)

    def test_keys_are_unique(self):
        keys = [field.key for field in FIELDS]
        self.assertEqual(len(keys), len(set(keys)))

    def test_every_group_is_declared(self):
        for field in FIELDS:
            self.assertIn(field.group, GROUPS, field.key)

    def test_every_source_is_declared(self):
        for field in FIELDS:
            self.assertIn(field.source, SOURCES, field.key)

    def test_every_field_has_a_callable_status(self):
        for field in FIELDS:
            self.assertTrue(callable(field.status), field.key)

    def test_field_by_key_finds_the_lender(self):
        self.assertIsInstance(field_by_key("mortgage.lender"), Field)

    def test_field_by_key_raises_on_an_unknown_key(self):
        with self.assertRaises(KeyError):
            field_by_key("mortgage.nonexistent")

    def test_every_column_resolves_on_its_source_model(self):
        """Fix 4: a typo'd column name (e.g. 'mortgage_overal_balance') would
        otherwise render as a silent data gap rather than a loud failure."""
        for field in FIELDS:
            if field.column is None:
                continue
            model = Users if field.source == "users" else FinancialStatus
            model._meta.get_field(field.column)  # raises FieldDoesNotExist


class DeedFillableFieldsTests(SimpleTestCase):
    def test_returns_the_five_confirmed_fields(self):
        fields = deed_fillable_fields()
        self.assertEqual(len(fields), 5)
        self.assertTrue(all(f.deed_path is not None for f in fields))

    def test_the_original_loan_date_is_deed_fillable(self):
        """~27,990 clients with a missing or unusable original_loan_date.

        The census's second-biggest deed-fillable gap, unclaimed until
        currentMortgages.0.documentDate was recorded 2026-08-18.
        """
        keys = {f.key for f in deed_fillable_fields()}
        self.assertIn("mortgage.original_date", keys)

    def test_the_heloc_balance_is_not_deed_fillable(self):
        """The deed has the credit LINE, not the balance owed.

        Deliberate: see registry.py's note. Flipping this would also make
        every one of the 225,472 clients a fetch target, since debts.heloc
        is missing for all of them.
        """
        keys = {f.key for f in deed_fillable_fields()}
        self.assertNotIn("debts.heloc", keys)

    def test_lender_is_among_them(self):
        keys = {f.key for f in deed_fillable_fields()}
        self.assertIn("mortgage.lender", keys)


class RegistryEvaluationTests(SimpleTestCase):
    """Every status callable takes (user, financial_status) and returns Status."""

    def test_a_complete_client_has_no_gaps(self):
        user, status = build_user(), build_status()
        results = {f.key: f.status(user, status) for f in FIELDS}
        gaps = {k: v for k, v in results.items() if v is not Status.OK}
        self.assertEqual(results["mortgage.lender"], Status.OK)
        self.assertEqual(results["mortgage.rate"], Status.OK)
        self.assertEqual(results["identity.address"], Status.OK)
        self.assertNotIn("mortgage.lender", gaps)
        self.assertEqual(gaps, {})

    def test_zero_lender_reads_as_suspect(self):
        """jane's reported symptom, expressed through the registry."""
        result = field_by_key("mortgage.lender").status(
            build_user(), build_status(lender="0")
        )
        self.assertEqual(result, Status.SUSPECT)

    def test_null_lender_reads_as_missing(self):
        result = field_by_key("mortgage.lender").status(
            build_user(), build_status(lender=None)
        )
        self.assertEqual(result, Status.MISSING)

    def test_minus_one_rate_reads_as_suspect(self):
        result = field_by_key("mortgage.rate").status(
            build_user(), build_status(mortgage_current_rate=Decimal("-1"))
        )
        self.assertEqual(result, Status.SUSPECT)

    def test_a_client_with_no_financial_row_is_all_missing(self):
        user = build_user()
        for field in FIELDS:
            if field.source != "users":
                self.assertEqual(field.status(user, None), Status.MISSING, field.key)

    def test_thirty_month_term_reads_as_suspect(self):
        """Fix 1: a vendor term of 30 stored unconverted looks like years,
        not months -- _fs_count used to delegate to money_status and would
        have scored this OK."""
        result = field_by_key("mortgage.term").status(
            build_user(), build_status(mortgage_term_length=30)
        )
        self.assertEqual(result, Status.SUSPECT)

    def test_blank_address_reads_as_missing(self):
        result = field_by_key("identity.address").status(
            build_user(address=None), build_status()
        )
        self.assertEqual(result, Status.MISSING)


class DeedPathTests(SimpleTestCase):
    def test_lender_is_marked_deed_fillable(self):
        self.assertIsNotNone(field_by_key("mortgage.lender").deed_path)

    def test_identity_fields_are_not_deed_fillable(self):
        """A deed cannot tell us a client's email address."""
        self.assertIsNone(field_by_key("identity.email").deed_path)

    def test_deed_paths_are_dotted_strings(self):
        for field in FIELDS:
            if field.deed_path is not None:
                self.assertRegex(field.deed_path, r"^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)*$")
