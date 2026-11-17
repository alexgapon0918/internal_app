"""Evaluating the registry per client and rolling the results up.

SimpleTestCase with stub users: Users and FinancialStatus are managed=False so
the runner creates no tables, and these functions take already-loaded objects
anyway -- the queryset lives in the command, not here.
"""

from django.test import SimpleTestCase

from sales_app.completeness.audit import (
    aggregate,
    deed_fillable_gaps,
    evaluate_user,
    gap_row_for,
    has_usable_address,
    most_common_gaps,
    render_report_rows,
    scan_counts,
)
from sales_app.completeness.registry import Field
from sales_app.completeness.status import Status


class RecordingStatus:
    """A status callable that records the (user, financial_status) it is called with.

    Unlike a lambda that ignores its arguments, this exists so a test can prove
    evaluate_user forwards (user, financial_status) in that order -- the order
    every registry callable (_user_text, _fs_money, ...) relies on.
    """

    def __init__(self, result):
        self.result = result
        self.calls = []

    def __call__(self, user, financial_status):
        self.calls.append((user, financial_status))
        return self.result


def field(key, result, deed_path=None, group="Mortgage", status=None):
    return Field(
        key=key,
        label=key,
        group=group,
        source="bureau",
        status=status if status is not None else lambda user, fs: result,
        deed_path=deed_path,
    )


class StubUser:
    def __init__(
        self,
        address="1 MAIN ST",
        zip_code="55555",
        first_name="A",
        last_name="B",
        city="ANYTOWN",
        state="CA",
        user_id=1,
    ):
        self.address = address
        self.zip_code = zip_code
        self.first_name = first_name
        self.last_name = last_name
        self.city = city
        self.state = state
        self.user_id = user_id


class EvaluateUserTests(SimpleTestCase):
    def test_returns_a_status_per_field(self):
        fields = [field("a", Status.OK), field("b", Status.MISSING)]
        self.assertEqual(
            evaluate_user(StubUser(), None, fields),
            {"a": Status.OK, "b": Status.MISSING},
        )

    def test_passes_user_first_and_financial_status_second(self):
        """A reviewer showed that swapping the arguments in evaluate_user's
        return line still passes every other test in this file -- because the
        old stub's lambda ignored both arguments. This test would fail on that
        swap: user and financial_status are different objects here, so a
        recorder can tell which one landed in which parameter."""
        recorder = RecordingStatus(Status.OK)
        recording_field = field("a", Status.OK, status=recorder)
        user = StubUser()
        financial_status = object()

        evaluate_user(user, financial_status, [recording_field])

        self.assertEqual(recorder.calls, [(user, financial_status)])


class AggregateTests(SimpleTestCase):
    def test_counts_each_state_per_field(self):
        fields = [field("a", Status.OK)]
        rows = [
            {"a": Status.OK},
            {"a": Status.MISSING},
            {"a": Status.MISSING},
            {"a": Status.SUSPECT},
        ]
        totals = aggregate(rows, fields)
        self.assertEqual(totals["a"]["ok"], 1)
        self.assertEqual(totals["a"]["missing"], 2)
        self.assertEqual(totals["a"]["suspect"], 1)

    def test_a_field_nobody_had_still_appears_with_zeros(self):
        """A field absent from the report reads as healthy. It is not."""
        totals = aggregate([], [field("a", Status.OK)])
        self.assertEqual(totals["a"], {"ok": 0, "missing": 0, "suspect": 0})

    def test_seeded_buckets_match_the_status_enum(self):
        """The bucket names must be derived from Status, not hardcoded, so a
        fourth member can never KeyError mid-census."""
        totals = aggregate([], [field("a", Status.OK)])
        self.assertEqual(set(totals["a"].keys()), {s.value for s in Status})

    def test_an_unknown_key_raises_instead_of_vanishing_silently(self):
        """A row key that is not in fields must not be silently discarded --
        that is exactly the "reads like a clean field" failure this module's
        docstring warns about."""
        fields = [field("a", Status.OK)]
        rows = [{"a": Status.OK, "unregistered": Status.MISSING}]
        with self.assertRaises(KeyError):
            aggregate(rows, fields)


class MostCommonGapsTests(SimpleTestCase):
    def test_orders_by_missing_plus_suspect_descending(self):
        totals = {
            "small": {"ok": 100, "missing": 1, "suspect": 0},
            "big": {"ok": 10, "missing": 50, "suspect": 41},
            "medium": {"ok": 50, "missing": 20, "suspect": 0},
        }
        self.assertEqual(
            [key for key, _ in most_common_gaps(totals)], ["big", "medium", "small"]
        )

    def test_suspect_counts_toward_the_ranking(self):
        """A field that is 100% present-but-wrong is a total gap, not a clean one."""
        totals = {
            "wrong": {"ok": 0, "missing": 0, "suspect": 99},
            "absent": {"ok": 0, "missing": 50, "suspect": 0},
        }
        self.assertEqual([key for key, _ in most_common_gaps(totals)][0], "wrong")

    def test_ties_break_by_key_ascending(self):
        """Order must be a property of the data, not of insertion order or a
        stable-sort accident -- a query without an ORDER BY can hand totals
        over in any order."""
        totals = {
            "zzz_field": {"ok": 0, "missing": 5, "suspect": 0},
            "aaa_field": {"ok": 0, "missing": 5, "suspect": 0},
            "mmm_field": {"ok": 0, "missing": 5, "suspect": 0},
        }
        self.assertEqual(
            [key for key, _ in most_common_gaps(totals)],
            ["aaa_field", "mmm_field", "zzz_field"],
        )


class DeedFillableGapsTests(SimpleTestCase):
    def test_lists_only_gap_fields_that_a_deed_can_fill(self):
        fields = [
            field("fillable", Status.MISSING, deed_path="a.b"),
            field("not_fillable", Status.MISSING),
            field("fine", Status.OK, deed_path="c.d"),
        ]
        statuses = {
            "fillable": Status.MISSING,
            "not_fillable": Status.MISSING,
            "fine": Status.OK,
        }
        self.assertEqual(deed_fillable_gaps(statuses, fields), ["fillable"])

    def test_a_suspect_value_counts_as_a_gap(self):
        fields = [field("f", Status.SUSPECT, deed_path="a.b")]
        self.assertEqual(deed_fillable_gaps({"f": Status.SUSPECT}, fields), ["f"])

    def test_a_deed_fillable_field_absent_from_statuses_raises(self):
        """A field that was never evaluated must not silently read as "not a
        gap" -- that shrinks the backfill's target list while looking like
        good news."""
        fields = [field("f", Status.MISSING, deed_path="a.b")]
        with self.assertRaises(KeyError):
            deed_fillable_gaps({}, fields)


class UsableAddressTests(SimpleTestCase):
    def test_a_full_address_is_usable(self):
        self.assertTrue(has_usable_address(StubUser()))

    def test_a_blank_street_is_not(self):
        """Calling on a blank address is a guaranteed wasted allowance call."""
        self.assertFalse(has_usable_address(StubUser(address="")))

    def test_a_missing_zip_is_not(self):
        self.assertFalse(has_usable_address(StubUser(zip_code=None)))

    def test_a_zero_sentinel_address_is_not(self):
        self.assertFalse(has_usable_address(StubUser(address="0")))

    def test_a_blank_city_is_not(self):
        """views.py:624 builds the vendor query as
        f"{address}, {city} {state} {zip_code}" -- a null city produces
        "1 MAIN ST, None None 55555", a garbage query that burns a paid call."""
        self.assertFalse(has_usable_address(StubUser(city="")))

    def test_a_blank_state_is_not(self):
        self.assertFalse(has_usable_address(StubUser(state="")))


class RenderReportRowsTests(SimpleTestCase):
    def test_one_row_per_field_with_counts_and_fillability(self):
        totals = {"mortgage.lender": {"ok": 198108, "missing": 27354, "suspect": 0}}
        fields = [field("mortgage.lender", Status.OK, deed_path="a.b")]
        rows = render_report_rows(totals, fields)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["label"], "mortgage.lender")
        self.assertEqual(row["ok"], 198108)
        self.assertEqual(row["missing"], 27354)
        self.assertEqual(row["suspect"], 0)
        self.assertTrue(row["deed"])

    def test_rows_are_ordered_worst_first(self):
        totals = {
            "a": {"ok": 100, "missing": 1, "suspect": 0},
            "b": {"ok": 1, "missing": 100, "suspect": 0},
        }
        fields = [field("a", Status.OK), field("b", Status.OK)]
        self.assertEqual(
            [r["key"] for r in render_report_rows(totals, fields)], ["b", "a"]
        )

    def test_a_field_with_no_deed_path_is_marked_unfillable(self):
        totals = {"a": {"ok": 1, "missing": 1, "suspect": 0}}
        rows = render_report_rows(totals, [field("a", Status.OK)])
        self.assertFalse(rows[0]["deed"])

    def test_an_unmapped_key_raises_instead_of_a_blank_group(self):
        """aggregate already raises on a row key not in fields; this module's
        stated principle is that a key mismatch is loud everywhere, not just
        at the aggregation step. A totals key with no matching field must not
        quietly render as label=key, group=''."""
        totals = {"unregistered": {"ok": 1, "missing": 0, "suspect": 0}}
        with self.assertRaises(KeyError):
            render_report_rows(totals, [field("a", Status.OK)])


class GapRowForTests(SimpleTestCase):
    """Pins the per-user gap-CSV row: the ``;``-joined gap-key encoding and
    the yes/no usable_address encoding that fetch_property_data depends on."""

    def test_none_when_there_is_no_deed_fillable_gap(self):
        fields = [field("a", Status.MISSING)]  # no deed_path
        statuses = {"a": Status.MISSING}
        self.assertIsNone(gap_row_for(StubUser(), statuses, fields))

    def test_none_when_the_only_deed_fillable_field_is_ok(self):
        fields = [field("a", Status.OK, deed_path="x.y")]
        statuses = {"a": Status.OK}
        self.assertIsNone(gap_row_for(StubUser(), statuses, fields))

    def test_joins_multiple_gap_keys_with_semicolons(self):
        fields = [
            field("a", Status.MISSING, deed_path="x.y"),
            field("b", Status.SUSPECT, deed_path="p.q"),
            field("c", Status.OK, deed_path="r.s"),
        ]
        statuses = {"a": Status.MISSING, "b": Status.SUSPECT, "c": Status.OK}
        row = gap_row_for(StubUser(user_id=42), statuses, fields)
        self.assertEqual(row["user_id"], 42)
        self.assertEqual(row["gaps"], "a;b")

    def test_usable_address_encodes_as_yes(self):
        fields = [field("a", Status.MISSING, deed_path="x.y")]
        statuses = {"a": Status.MISSING}
        row = gap_row_for(StubUser(user_id=7), statuses, fields)
        self.assertEqual(row["usable_address"], "yes")

    def test_unusable_address_encodes_as_no(self):
        fields = [field("a", Status.MISSING, deed_path="x.y")]
        statuses = {"a": Status.MISSING}
        row = gap_row_for(StubUser(user_id=7, address=""), statuses, fields)
        self.assertEqual(row["usable_address"], "no")


class ScanCountsTests(SimpleTestCase):
    """Pins the nesting of the four census counters, not just their values.

    ``fetchable`` may only be true when ``deed_fillable`` is also true --
    that nesting is what makes the printed summary line "...of those, with a
    usable address" a true statement about the deed-fillable subset rather
    than an unrelated count of everyone with a good address.
    """

    def test_has_gap_true_when_any_status_is_not_ok(self):
        fields = [field("a", Status.MISSING)]
        statuses = {"a": Status.MISSING}
        result = scan_counts(StubUser(), statuses, fields)
        self.assertTrue(result["has_gap"])

    def test_has_gap_false_when_every_status_is_ok(self):
        fields = [field("a", Status.OK)]
        statuses = {"a": Status.OK}
        result = scan_counts(StubUser(), statuses, fields)
        self.assertFalse(result["has_gap"])

    def test_deed_fillable_true_when_a_deed_path_field_has_a_gap(self):
        fields = [field("a", Status.MISSING, deed_path="x.y")]
        statuses = {"a": Status.MISSING}
        result = scan_counts(StubUser(), statuses, fields)
        self.assertTrue(result["deed_fillable"])

    def test_deed_fillable_false_when_no_field_has_a_deed_path(self):
        fields = [field("a", Status.MISSING)]
        statuses = {"a": Status.MISSING}
        result = scan_counts(StubUser(), statuses, fields)
        self.assertFalse(result["deed_fillable"])

    def test_fetchable_is_false_with_a_usable_address_but_no_deed_fillable_gap(self):
        """A client with a perfectly good address but nothing a deed could
        fill must not be counted as fetchable -- an inverted or independent
        check here would silently overstate the call estimate."""
        fields = [field("a", Status.OK)]  # no deed_path anywhere
        statuses = {"a": Status.OK}
        result = scan_counts(StubUser(), statuses, fields)  # full usable address
        self.assertFalse(result["deed_fillable"])
        self.assertFalse(result["fetchable"])

    def test_fetchable_is_false_with_a_deed_fillable_gap_but_no_usable_address(self):
        fields = [field("a", Status.MISSING, deed_path="x.y")]
        statuses = {"a": Status.MISSING}
        result = scan_counts(StubUser(address=""), statuses, fields)
        self.assertTrue(result["deed_fillable"])
        self.assertFalse(result["fetchable"])

    def test_fetchable_is_true_only_when_both_hold(self):
        fields = [field("a", Status.MISSING, deed_path="x.y")]
        statuses = {"a": Status.MISSING}
        result = scan_counts(StubUser(), statuses, fields)
        self.assertTrue(result["deed_fillable"])
        self.assertTrue(result["fetchable"])
