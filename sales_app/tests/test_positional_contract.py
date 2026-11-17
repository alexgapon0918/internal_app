"""
EXSTNGIMPL-315: Regression tests for the positional contract between the
builders in ``views.py`` and ``UserFinancialStatus`` in ``services.py``.

Background
----------
``UserFinancialStatus`` reads its input by POSITION: ``services.py`` indexes
``financial_status`` columns from ``data[13]`` onward across 79 call sites.
The list is assembled as ``user_data + financial_status_data[1:]``, and the
``[1:]`` slice drops ``financial_status_id``. The resulting hole at index 12
is filled by the ``_prefetched_objects_cache`` entry Django attaches to
``user.__dict__`` when the caller uses ``prefetch_related``.

That means correct output depends on a Django internal being present. Two
callers -- ``signals.py`` and ``precompute_savings.py`` -- did not prefetch,
so every financial field was read shifted by one. Both write
``cached_monthly_savings`` back to the database; both raised and stored
``None`` instead, leaving 92,457 rows NULL and others stale (user 183058 held
-547.79 against a true +960.21).

These tests lock the contract until the engine is moved to name-based access:

* the guard rejects an unprefetched user, naming the cause,
* the guard rejects a ``Users`` model that gained or lost a field, and
* the index map itself is pinned, so a shift fails here rather than silently
  producing a plausible wrong number on a client's report.

``Users`` and ``FinancialStatus`` are ``managed = False`` and the test runner
does not create their schema, so these build unsaved in-memory instances and
touch no database -- matching the approach in ``test_userform_dedup``.
"""

from decimal import Decimal

from django.test import SimpleTestCase

from sales_app.models import FinancialStatus, Users
from sales_app.views import (
    _EXPECTED_USER_POSITIONAL_LEN,
    _restore_text_display_fields,
    _user_positional_data,
)


def _build_user(prefetched=True):
    """An unsaved Users instance, optionally carrying Django's prefetch cache."""
    user = Users(
        user_id=183058,
        first_name="DAN",
        last_name="SCHUMACHER",
        middle_name="R",
        email=None,
        phone_number="+17018660908",
        birth_date="197908",
        address="30485 RIVER POINTE TRL",
        state="MN",
        zip_code="56586",
        city="UNDERWOOD",
        fico=784,
    )
    if prefetched:
        # What prefetch_related("financialstatus_set") attaches. Its presence,
        # not its contents, is what holds index 12.
        user._prefetched_objects_cache = {"financialstatus": []}
    return user


def _build_financial_status():
    """An unsaved FinancialStatus with values chosen to be mutually distinct."""
    return FinancialStatus(
        financial_status_id=178315,
        user_id=183058,
        home_market_value=Decimal("457520.00"),
        purchase_price=Decimal("250000.00"),
        property_taxes=Decimal("2772.00"),
        monthly_payment=Decimal("3148.00"),
        current_balances=Decimal("374100.00"),
        mortgage_overall_balance=Decimal("205894.00"),
        original_loan_amount=Decimal("250000.00"),
        lender="ACME FEDERAL",
        mortgage_highest_balance=Decimal("205894.00"),
        mortgage_monthly_payment=Decimal("1640.00"),
        mortgage_current_rate=Decimal("3.73"),
        mortgage_term_length=360,
        wife_husband_names="Allison",
        level=1,
    )


def _combine(user, financial_status):
    """Reproduce the assembly the builders in views.py perform."""
    user_data = _user_positional_data(user)
    financial_status_data = [
        float(value) if isinstance(value, Decimal) else value
        for key, value in financial_status.__dict__.items()
        if key not in ("_state", "campaign")
    ]
    return user_data[:] + financial_status_data[1:]


class UserPositionalGuardTests(SimpleTestCase):
    """The guard added in views.py must fail loudly on either violation."""

    def test_prefetched_user_is_accepted(self):
        self.assertEqual(
            len(_user_positional_data(_build_user(prefetched=True))),
            _EXPECTED_USER_POSITIONAL_LEN,
        )

    def test_unprefetched_user_is_rejected_and_names_the_cause(self):
        with self.assertRaises(ValueError) as ctx:
            _user_positional_data(_build_user(prefetched=False))
        self.assertIn("prefetch_related", str(ctx.exception))

    def test_extra_users_field_is_rejected_and_names_the_cause(self):
        """Adding a Users field shifts every financial index; fail, don't drift.

        This is the trap that makes `primary_user_id` unsafe to declare on the
        model today: a 15th field displaces index 12 and the engine starts
        reading original_loan_date out of mortgage_monthly_payment.
        """
        user = _build_user(prefetched=True)
        user.__dict__["primary_user_id"] = None
        with self.assertRaises(ValueError) as ctx:
            _user_positional_data(user)
        self.assertIn("field count changed", str(ctx.exception))

    def test_removed_users_field_is_also_rejected(self):
        user = _build_user(prefetched=True)
        del user.__dict__["fico"]
        with self.assertRaises(ValueError):
            _user_positional_data(user)


class PositionalIndexMapTests(SimpleTestCase):
    """Pin the indices services.py reads, so a shift fails here first."""

    def test_financial_columns_land_on_their_documented_indices(self):
        data = _combine(_build_user(), _build_financial_status())

        # Sampled across the whole financial range rather than clustered at the
        # start, so an off-by-one anywhere in the block is caught.
        expected = {
            13: 183058,  # fs.user_id
            15: 457520.0,  # fs.home_market_value
            23: 205894.0,  # fs.mortgage_overall_balance
            24: 250000.0,  # fs.original_loan_amount
            25: "ACME FEDERAL",  # fs.lender
            27: 1640.0,  # fs.mortgage_monthly_payment
            31: 3.73,  # fs.mortgage_current_rate
            32: 360,  # fs.mortgage_term_length
            49: "Allison",  # fs.wife_husband_names
            50: 1,  # fs.level
        }
        for index, want in expected.items():
            self.assertEqual(
                data[index], want, msg="data[%d] shifted -- index map broken" % index
            )

    def test_index_12_is_the_prefetch_cache_not_a_real_field(self):
        """Documents the load-bearing accident this guard exists to protect.

        If this ever stops being true the engine has been moved off positional
        access, and both this test and the guard should be deleted.
        """
        data = _combine(_build_user(), _build_financial_status())
        self.assertIsInstance(data[12], dict)


class TextDisplayFieldRestoreTests(SimpleTestCase):
    """EXSTNGIMPL-315: a NULL text column must not render as the digit 0.

    ``combined_data_list`` coerces every None to 0 so the ~40 numeric fields
    survive ``float()``. That blanket also hits text columns, so a client with
    no lender on record rendered as "0" under Lender Name, and the book email
    read "we work on a mutual database with 0". ``_restore_text_display_fields``
    puts the real value back by name after the dict is built.
    """

    def _fs(self, lender=None, spouse=None):
        return FinancialStatus(
            financial_status_id=1, user_id=1, lender=lender, wife_husband_names=spouse
        )

    def test_null_lender_becomes_blank_not_zero(self):
        data = {"financialData": {"lender": 0, "spouseName": 0}}
        _restore_text_display_fields(data, self._fs())
        self.assertEqual(data["financialData"]["lender"], "")

    def test_null_lender_is_not_the_string_none(self):
        """Django renders None as the literal 'None', which is no better than 0."""
        data = {"financialData": {"lender": 0}}
        _restore_text_display_fields(data, self._fs())
        self.assertIsNotNone(data["financialData"]["lender"])
        self.assertNotEqual(data["financialData"]["lender"], "None")

    def test_real_lender_is_preserved(self):
        data = {"financialData": {"lender": 0}}
        _restore_text_display_fields(data, self._fs(lender="FRANKLIN AMERICAN MORTGAGE CO"))
        self.assertEqual(
            data["financialData"]["lender"], "FRANKLIN AMERICAN MORTGAGE CO"
        )

    def test_null_spouse_becomes_blank_and_stays_falsy(self):
        """Templates gate on {% if spouseName %}; blank must remain falsy."""
        data = {"financialData": {"spouseName": 0}}
        _restore_text_display_fields(data, self._fs())
        self.assertEqual(data["financialData"]["spouseName"], "")
        self.assertFalse(data["financialData"]["spouseName"])

    def test_real_spouse_is_preserved(self):
        data = {"financialData": {"spouseName": 0}}
        _restore_text_display_fields(data, self._fs(spouse="Allison"))
        self.assertEqual(data["financialData"]["spouseName"], "Allison")

    def test_numeric_fields_keep_their_zero_default(self):
        """The engine depends on numeric NULLs staying 0; only text is restored."""
        data = {"financialData": {"lender": 0, "homeownersInsuranceAnnual": 0,
                                  "studentLoanBalance": 0}}
        _restore_text_display_fields(data, self._fs())
        self.assertEqual(data["financialData"]["homeownersInsuranceAnnual"], 0)
        self.assertEqual(data["financialData"]["studentLoanBalance"], 0)

    def test_missing_financial_status_is_a_noop(self):
        data = {"financialData": {"lender": 0}}
        _restore_text_display_fields(data, None)
        self.assertEqual(data["financialData"]["lender"], 0)

    def test_missing_financial_data_key_is_a_noop(self):
        data = {"calculatedData": {}}
        _restore_text_display_fields(data, self._fs())
        self.assertNotIn("financialData", data)
