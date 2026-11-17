"""Three-state field vocabulary for the profile completeness census.

EXSTNGIMPL-315 was caused by values that were present and wrong, not by values
that were absent: a lender stored as 0, a rate stored as -1, a purchase date
stored as the string "0", rates stored as a decimal fraction. A two-state
missing/not-missing census scores every one of those as healthy, so the census
distinguishes SUSPECT -- present, but not credible for its type.

Pure functions over values. No models, no database, no clock: callers pass
``today`` so the result is deterministic in tests.
"""

from datetime import date
from decimal import Decimal, InvalidOperation
from enum import Enum

from sales_app.date_formats import date_digits

# Values that are technically text but mean "we have nothing".
TEXT_SENTINELS = {
    "0",
    "0.0",
    "0.00",
    "00",
    "-1",
    "-1.0",
    "none",
    "n/a",
    "na",
    "null",
    "nan",
}

# Outside this band a mortgage rate is not credible. The lower bound also
# catches the fraction-vs-percent class repaired in PR #267 (0.03 for 3%).
# The upper bound is the highest plausible US mortgage rate with headroom;
# the historical peak was roughly 18% in 1981.
#
# EXSTNGIMPL-160: the floor was 0.5, which let the surviving fraction-class
# values render a green "looks fine" dot -- 21 clients sat in [0.5, 1.0), nine
# of them at 0.78. It must stay equal to
# ``services.MIN_PLAUSIBLE_MORTGAGE_RATE``, below which the engine substitutes
# an era fallback; a test pins the two together. Kept as a literal rather than
# an import so this module stays free of the heavyweight services import.
RATE_MIN = Decimal("1")
RATE_MAX = Decimal("20")

# No mortgage in this book predates 1950; anything earlier is a bad parse.
EARLIEST_YEAR = 1950

# A mortgage term outside this band is not a term in months. The common values
# are 120, 180, 240 and 360; the lower bound catches a term mistakenly stored
# in YEARS (30 would otherwise read as a valid 30-month mortgage), the upper
# allows a 40-year loan with headroom.
TERM_MONTHS_MIN = 60
TERM_MONTHS_MAX = 480


class Status(str, Enum):
    OK = "ok"
    MISSING = "missing"
    SUSPECT = "suspect"

    def __str__(self):
        return self.value


def text_status(value):
    """A field the template renders as words."""
    if value is None:
        return Status.MISSING
    text = str(value).strip()
    if not text:
        return Status.MISSING
    if text.lower() in TEXT_SENTINELS:
        return Status.SUSPECT
    return Status.OK


def money_status(value, zero_is_real=False):
    """A dollar figure.

    Zero is suspect by default: for a lender balance or a home value it means
    "not loaded", not "genuinely nothing". Pass zero_is_real=True for the
    fields where an actual zero is a real answer, such as a paid-off balance.
    """
    if value is None:
        return Status.MISSING
    if isinstance(value, str) and not value.strip():
        return Status.MISSING
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return Status.SUSPECT
    if not amount.is_finite():
        return Status.SUSPECT
    if amount < 0:
        return Status.SUSPECT
    if amount == 0 and not zero_is_real:
        return Status.SUSPECT
    return Status.OK


def rate_status(value):
    """A mortgage rate, stored as a percent -- 5.75 means 5.75%."""
    if value is None:
        return Status.MISSING
    if isinstance(value, str) and not value.strip():
        return Status.MISSING
    try:
        rate = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return Status.SUSPECT
    if not rate.is_finite():
        return Status.SUSPECT
    if not (RATE_MIN <= rate <= RATE_MAX):
        return Status.SUSPECT
    return Status.OK


def months_status(value):
    """A loan term counted in months."""
    if value is None:
        return Status.MISSING
    if isinstance(value, str) and not value.strip():
        return Status.MISSING
    try:
        months = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return Status.SUSPECT
    if not months.is_finite():
        return Status.SUSPECT
    if not (TERM_MONTHS_MIN <= months <= TERM_MONTHS_MAX):
        return Status.SUSPECT
    return Status.OK


def date_string_status(value, today=None):
    """A date held in a CharField as YYYYMM or YYYYMMDD.

    The columns are text, and what is actually in them ranges from "202004" to
    "0". Anything that does not parse to a plausible year and month is suspect
    rather than missing, because something was written -- it just is not a date.
    """
    if value is None:
        return Status.MISSING
    text = str(value).strip()
    if not text:
        return Status.MISSING
    today = today or date.today()
    # '20210415.0' is the same date written through a float, not a suspect one.
    text = date_digits(value) or date_digits(value, 6)
    if text is None or text[6:] == "00":  # a day of 00 is no date here
        return Status.SUSPECT
    year = int(text[:4])
    month = int(text[4:6])
    if year < EARLIEST_YEAR:
        return Status.SUSPECT
    if (year, month) > (today.year, today.month):
        return Status.SUSPECT
    return Status.OK
