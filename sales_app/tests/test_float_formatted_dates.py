"""Float-formatted dates read as the dates they are (prod backfill log, 2026-10-22).

A pandas float column on the way in stores birth_date as '196805.0' and
original_loan_date as '20210514.0'; the dashboard-lockout backfill writes
purchase_date as YYYYMMDD where the app keeps DD/MM/YYYY. The engine used to
reject the first two (age when debt-free went blank) and read the last four
digits of the third as the CPI year (427, 514, 1216). These are the same dates,
not missing ones, so every figure must match the clean-format client.
"""

import datetime
from decimal import Decimal
from unittest.mock import patch

from django.test import SimpleTestCase

from sales_app.completeness.status import Status, date_string_status
from sales_app.date_formats import (
    date_digits,
    parse_date,
    parse_purchase_date,
    parse_year_month,
)
from sales_app.management.commands.audit_date_formats import classify
from sales_app.services import (
    UserFinancialStatus,
    calculate_age_when_debt_paid,
    date_difference_in_months,
    format_loan_date,
    months_ago,
)
from sales_app.summary_panel import birth_date_input
from sales_app.templatetags.filters import format_purchase_date, purchase_year
from sales_app.tests.test_leftover_payment_by_product import _mocked_db
from sales_app.tests.test_ssp_figures_396 import _her_file
from sales_app.utils import pdf_utils
from sales_app.views import calculate_age_from_birth_date


class DateDigitsTests(SimpleTestCase):
    def test_every_loan_date_shape_reads_the_same(self):
        for value in (
            "20210514",
            "20210514.0",
            " 20210514.00 ",
            "2021-05-14",
            20210514,
            20210514.0,
            Decimal("20210514"),
            Decimal("20210514.0"),
            datetime.date(2021, 5, 14),
            datetime.datetime(2021, 5, 14, 9, 30),
        ):
            with self.subTest(value=value):
                self.assertEqual(date_digits(value), "20210514")
                self.assertEqual(parse_date(value), datetime.date(2021, 5, 14))

    def test_every_birth_month_shape_reads_the_same(self):
        for value in (
            "196805",
            "196805.0",
            "1968-05",
            196805,
            196805.0,
            Decimal("196805"),
        ):
            with self.subTest(value=value):
                self.assertEqual(parse_year_month(value), (1968, 5))

    def test_garbage_is_none_never_a_guess(self):
        for value in (
            None,
            "",
            "   ",
            "None",
            "0",
            0,
            0.0,
            "00000000",
            True,
            "20211301",  # month 13
            "20210230",  # 30 February
            "04271216",  # the year-427 shape
            "20210514.5",
            20210514.5,
            float("nan"),
            float("inf"),
            "2021051",
            "202105140",
            "20210514.0.0",
            "2021/05/14",
            "Not Checked",
            "18991231",
            "21010101",
        ):
            with self.subTest(value=value):
                self.assertIsNone(date_digits(value))
                self.assertIsNone(parse_date(value))
        for value in ("196813", "196805.5", "1968", "19680501", "042705", "abcdef"):
            with self.subTest(value=value):
                self.assertIsNone(parse_year_month(value))

    def test_a_dayless_credit_date_reads_as_the_first(self):
        self.assertEqual(parse_date("20210500"), datetime.date(2021, 5, 1))

    def test_purchase_date_reads_its_own_shape_and_the_backfill_shape(self):
        for value in ("14/05/2021", "20210514", "20210514.0", "2021-05-14"):
            with self.subTest(value=value):
                self.assertEqual(parse_purchase_date(value), datetime.date(2021, 5, 14))
        for value in (None, "", "05/14/2021", "garbage", "01/01/1899"):
            with self.subTest(value=value):
                self.assertIsNone(parse_purchase_date(value))


class HelperTests(SimpleTestCase):
    def test_months_ago_and_age_ignore_the_float_tail(self):
        self.assertEqual(months_ago("20210514.0"), months_ago("20210514"))
        self.assertIsNotNone(months_ago("20210514.0"))
        self.assertEqual(
            calculate_age_when_debt_paid("196805.0", "20210514.0", 360),
            calculate_age_when_debt_paid("196805", "20210514", 360),
        )
        self.assertIsNotNone(
            calculate_age_when_debt_paid("196805.0", "20210514.0", 360)
        )

    def test_invalid_inputs_stay_unavailable(self):
        self.assertIsNone(calculate_age_when_debt_paid("04271216", "20210514", 360))
        self.assertIsNone(calculate_age_when_debt_paid("196805", "0", 360))
        self.assertIsNone(months_ago("20211301"))

    def test_date_difference_and_display(self):
        self.assertEqual(
            date_difference_in_months("20210514.0"),
            date_difference_in_months("20210514"),
        )
        self.assertIsNone(date_difference_in_months("29990101"))  # future
        self.assertEqual(format_loan_date("20210514.0"), "2021-05-14")
        self.assertEqual(format_loan_date("junk"), "junk")

    def test_views_panel_filters_and_completeness(self):
        self.assertEqual(
            calculate_age_from_birth_date("196805.0"),
            calculate_age_from_birth_date("196805"),
        )
        self.assertIsNone(calculate_age_from_birth_date("042705"))
        self.assertIs(
            pdf_utils.calculate_age_from_birth_date, calculate_age_from_birth_date
        )
        self.assertEqual(birth_date_input("196805.0"), "05/1968")
        self.assertEqual(format_purchase_date("20210514"), "May 14, 2021")
        self.assertEqual(format_purchase_date("14/05/2021"), "May 14, 2021")
        self.assertEqual(purchase_year("20210427"), 2021)
        self.assertEqual(purchase_year("27/04/2021"), 2021)
        self.assertEqual(purchase_year(""), "")
        today = datetime.date(2026, 10, 22)
        self.assertEqual(date_string_status("20210514.0", today=today), Status.OK)
        self.assertEqual(date_string_status("202105.0", today=today), Status.OK)
        self.assertEqual(date_string_status("0", today=today), Status.SUSPECT)

    def test_audit_buckets(self):
        self.assertEqual(classify(None, 6), "blank")
        self.assertEqual(classify("196805", 6), "valid")
        self.assertEqual(classify("196805.0", 6), "float_formatted")
        self.assertEqual(classify("042705", 6), "invalid")
        self.assertEqual(classify("2021-05-14", 8), "other_format")
        self.assertEqual(classify("14/05/2021", None), "valid")
        self.assertEqual(classify("20210514", None), "other_format")
        self.assertEqual(classify("20210514.0", None), "float_formatted")
        self.assertEqual(classify("0", None), "invalid")


def _cpi(year):
    """CPI that moves with the year, so a wrong year moves every inflation figure."""
    if year is None:
        return None
    level = 100 + (int(year) - 1990) * 3
    return {
        "year": year,
        "housing": level,
        "auto": level,
        "food": level,
        "energy": level,
    }


# Echoes of the raw stored value, not figures computed from it.
_RAW_ECHOES = {"purchaseDate", "birthYearMonth"}


def _figures(birth, loan_date, purchase):
    data = _her_file()
    data[6], data[29], data[18] = birth, loan_date, purchase
    with _mocked_db(), patch(
        "sales_app.services.get_cpi_data_for_year", side_effect=_cpi
    ):
        result = UserFinancialStatus(data).to_dict()
    return _strip(result)


def _strip(value):
    if isinstance(value, dict):
        return {k: _strip(v) for k, v in value.items() if k not in _RAW_ECHOES}
    return value


class EngineFiguresMatchTests(SimpleTestCase):
    def test_float_formatted_client_gets_the_clean_clients_figures(self):
        clean = _figures("196805", "20210514", "14/05/2021")
        for birth, loan_date, purchase in (
            ("196805.0", "20210514.0", "20210514"),
            (196805.0, Decimal("20210514"), "20210514.0"),
            ("1968-05", "2021-05-14", "2021-05-14"),
        ):
            with self.subTest(birth=birth, loan_date=loan_date, purchase=purchase):
                self.assertEqual(_figures(birth, loan_date, purchase), clean)

        figures = clean["calculatedData"]
        self.assertIsNotNone(figures["ageWhenCurrentDebtPaid"])
        self.assertNotEqual(figures["inflationRateForHousing"], None)

    def test_garbage_dates_still_read_as_unavailable(self):
        figures = _figures("04271216", "20211301", "")["calculatedData"]
        self.assertIsNone(figures["ageWhenCurrentDebtPaid"])
