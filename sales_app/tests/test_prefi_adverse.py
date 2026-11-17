"""Tests for parsing adverse credit out of Pre-Fi's ViabilityReportPDF.

SimpleTestCase: pure text-in/dict-out, no models, no database -- same reason
test_prefi_report.py uses it.

FIXTURE IS SYNTHETIC. Every lender name here is invented. No value from a real
consumer's credit report may be added to this file or its fixture.
"""

import contextlib
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase

from sales_app.utils.prefi.adverse import (
    _block,
    attach_collections,
    attach_late_pays,
    parse_adverse,
    parse_alerts_summary,
    parse_collections,
    parse_credit_factors,
    parse_late_pays,
)
from sales_app.utils.prefi.mapping import to_soft_pull_rows

FIXTURE = Path(__file__).parent / "fixtures" / "prefi_adverse_sample.txt"

# The module attributes parse_adverse resolves at call time. Patching these
# reaches the real call because parse_adverse looks each one up as a module
# global rather than holding a bound reference.
SECTION_PARSERS = (
    "parse_late_pays",
    "parse_collections",
    "parse_credit_factors",
    "parse_alerts_summary",
)


@contextlib.contextmanager
def every_parser_exploding():
    with contextlib.ExitStack() as stack:
        for target in SECTION_PARSERS:
            stack.enter_context(
                mock.patch(
                    f"sales_app.utils.prefi.adverse.{target}",
                    side_effect=ValueError("boom"),
                )
            )
        yield


class TestBlockReader(SimpleTestCase):
    def setUp(self):
        self.text = FIXTURE.read_text(encoding="utf-8")

    def test_reads_late_pay_block_and_stops_at_the_next_heading(self):
        lines = _block(self.text, "LATE PAYS ACCOUNT STATUS")
        self.assertEqual(len(lines), 6)
        self.assertTrue(lines[0].startswith("Lates +2yr:"))
        self.assertTrue(lines[-1].startswith("30 - 03/26"))

    def test_block_does_not_run_into_the_collections_section(self):
        """The first probe over-ran by 13 lines into $#,### content."""
        lines = _block(self.text, "LATE PAYS ACCOUNT STATUS")
        self.assertFalse(any("$" in line for line in lines))

    def test_reads_collections_block(self):
        lines = _block(self.text, "COLLECTIONS / CHARGE OFFS")
        self.assertEqual(len(lines), 3)

    def test_reads_credit_factors_block(self):
        self.assertEqual(len(_block(self.text, "CREDIT FACTORS")), 3)

    def test_reads_alerts_summary_block(self):
        self.assertEqual(len(_block(self.text, "ALERTS SUMMARY")), 4)

    def test_a_missing_block_is_empty_not_an_error(self):
        self.assertEqual(_block("nothing here", "LATE PAYS ACCOUNT STATUS"), [])

    def test_none_and_empty_text_are_safe(self):
        for value in (None, ""):
            self.assertEqual(_block(value, "LATE PAYS ACCOUNT STATUS"), [])

    def test_a_block_running_to_end_of_file_is_returned(self):
        text = "LATE PAYS ACCOUNT STATUS\n30 - 01/26 SOME BANK Open\n"
        self.assertEqual(len(_block(text, "LATE PAYS ACCOUNT STATUS")), 1)

    def test_an_all_caps_data_row_does_not_end_the_block(self):
        """A collections row with an unrecognised ALL-CAPS remark still carries
        a year and an amount, so it must not read as a heading. Getting this
        wrong silently discards every row after it."""
        text = (
            "COLLECTIONS / CHARGE OFFS REMARKS AGE STATUS BALANCE\n"
            "SOME LENDER CHARGED OFF 2022 CLOSED $0\n"
            "Sample Collector One Collection account. 2025 OPEN $1,234\n"
            "REVOLVING ACCOUNTS (OPEN)\n"
        )
        self.assertEqual(len(_block(text, "COLLECTIONS / CHARGE OFFS")), 2)

    def test_a_heading_with_no_data_rows_yields_nothing(self):
        text = "LATE PAYS ACCOUNT STATUS\nREVOLVING ACCOUNTS (OPEN)\n"
        self.assertEqual(_block(text, "LATE PAYS ACCOUNT STATUS"), [])

    def test_a_data_prefix_is_additive_and_still_lets_a_heading_terminate(self):
        """The bullet exemption must not disable the heuristic: a line WITHOUT
        the prefix still ends the block, so a section stays bounded."""
        text = (
            "CREDIT FACTORS\n"
            "·  3 Rev Lates in 12-24 mo\n"
            "CREDIT ALERTS\n"
            "·  SHOULD NOT BE READ\n"
        )
        self.assertEqual(
            _block(text, "CREDIT FACTORS", data_prefix="·"),
            ["·  3 Rev Lates in 12-24 mo"],
        )


class TestParseLatePays(SimpleTestCase):
    def setUp(self):
        self.rows = parse_late_pays(FIXTURE.read_text(encoding="utf-8"))
        self.by_lender = {r["lender"]: r for r in self.rows}

    def test_every_row_parses(self):
        self.assertEqual(len(self.rows), 6)

    def test_aggregate_shape_has_counts_but_no_dates(self):
        """'Lates +2yr: 2/30, 1/60' -- N is a COUNT, SEV is DAYS LATE.

        There are no dates in this shape, so inventing a latest month or an
        ordering would be the month-grid error at lower resolution.
        """
        row = self.by_lender["SAMPLE AGGREGATE CU"]
        self.assertEqual(row["event_count"], 3)
        self.assertEqual(row["worst_severity_days"], 60)
        self.assertIsNone(row["latest_event_month"])
        self.assertFalse(row["events_truncated"])
        self.assertEqual(row["account_status"], "Open")

    def test_dated_shape_records_latest_month_and_worst_severity(self):
        row = self.by_lender["SAMPLE LONG NAME BA..."]
        self.assertEqual(row["event_count"], 2)
        self.assertEqual(row["worst_severity_days"], 60)
        self.assertEqual(row["latest_event_month"], date(2025, 7, 1))
        self.assertFalse(row["events_truncated"])

    def test_aggregate_shape_reports_its_history_shape(self):
        """The undated 'Lates +2yr:' row is the ONLY shape where the report
        itself states the events are over two years old."""
        self.assertEqual(
            self.by_lender["SAMPLE AGGREGATE CU"]["history_shape"], "aggregate"
        )

    def test_dated_shape_reports_its_history_shape(self):
        self.assertEqual(
            self.by_lender["SAMPLE LONG NAME BA..."]["history_shape"], "dated"
        )

    def test_the_literal_ellipsis_sets_events_truncated(self):
        """The report elides long lists. A count here is a FLOOR, not a total."""
        row = self.by_lender["SAMPLE TRUNCATED BA"]
        self.assertTrue(row["events_truncated"])
        self.assertEqual(row["event_count"], 2)

    def test_an_unseen_severity_is_kept_not_dropped(self):
        self.assertEqual(self.by_lender["SAMPLE UNKNOWN SEV"]["worst_severity_days"], 90)

    def test_closed_status_carries_its_date(self):
        row = self.by_lender["SAMPLE CLOSED TRAP"]
        self.assertEqual(row["account_status"], "Closed")
        self.assertEqual(row["account_closed_date"], date(2025, 6, 2))

    def test_detail_is_the_verbatim_left_column(self):
        self.assertEqual(
            self.by_lender["SAMPLE TRUNCATED BA"]["detail"],
            "120 - 05/25, 120 - 04/25,...",
        )

    def test_aggregate_detail_is_the_verbatim_left_column(self):
        row = self.by_lender["SAMPLE AGGREGATE CU"]
        self.assertEqual(row["detail"], "Lates +2yr: 2/30, 1/60")

    def test_a_report_with_no_late_pay_section_yields_nothing(self):
        self.assertEqual(parse_late_pays("REVOLVING ACCOUNTS (OPEN)"), [])

    def test_an_impossible_month_does_not_raise(self):
        """pypdf misreads digits. This module may never fail a pull that
        would otherwise have succeeded."""
        rows = parse_late_pays(
            "LATE PAYS ACCOUNT STATUS\n30 - 13/26 SOME BANK Open\nNEXT HEADING\n"
        )
        self.assertEqual(rows[0]["latest_event_month"], None)

    def test_an_unparseable_month_still_reports_the_dated_shape(self):
        """THE BUG THIS GUARDS. A dated row whose only month failed to parse
        (month 13, e.g. from a pypdf-misread digit) leaves latest_event_month
        None -- exactly like the undated aggregate shape. Without
        history_shape=="dated" surviving here, a template cannot tell "the
        report gave no dates" (true "over 2 years ago") from "the report gave
        a date we could not read" (recency unknown, possibly weeks old)."""
        rows = parse_late_pays(
            "LATE PAYS ACCOUNT STATUS\n30 - 13/26 SOME BANK Open\nNEXT HEADING\n"
        )
        self.assertEqual(rows[0]["history_shape"], "dated")
        self.assertIsNone(rows[0]["latest_event_month"])

    def test_an_unparseable_month_still_counts_the_late_payment(self):
        """The report stated a late payment; only its date was unreadable.
        Lowering the count would understate a consumer's delinquency."""
        rows = parse_late_pays(
            "LATE PAYS ACCOUNT STATUS\n30 - 13/26, 60 - 01/25 SOME BANK Open\nNEXT HEADING\n"
        )
        self.assertEqual(rows[0]["event_count"], 2)
        self.assertEqual(rows[0]["worst_severity_days"], 60)

    def test_a_malformed_closed_date_does_not_raise(self):
        rows = parse_late_pays(
            "LATE PAYS ACCOUNT STATUS\n30 - 01/26 SOME BANK Closed - 13/45/26\nNEXT HEADING\n"
        )
        self.assertIsNone(rows[0]["account_closed_date"])

    def test_a_truncated_aggregate_list_is_flagged_and_keeps_its_lender(self):
        rows = parse_late_pays(
            "LATE PAYS ACCOUNT STATUS\nLates +2yr: 2/30,... SOME BANK Open\nNEXT HEADING\n"
        )
        self.assertTrue(rows[0]["events_truncated"])
        self.assertEqual(rows[0]["lender"], "SOME BANK")


class TestParseCollections(SimpleTestCase):
    def setUp(self):
        self.rows = parse_collections(FIXTURE.read_text(encoding="utf-8"))

    def test_every_row_parses(self):
        self.assertEqual(len(self.rows), 3)

    def test_lender_keeps_its_full_name(self):
        """A non-greedy lender match once split 'Sample Collector One' into
        'Sample' + 'Collector One Collection account.'
        """
        self.assertEqual(self.rows[0]["lender"], "Sample Collector One")
        self.assertEqual(self.rows[0]["remark"], "Collection account.")

    def test_open_collection_keeps_its_balance(self):
        self.assertEqual(self.rows[0]["account_status"], "OPEN")
        self.assertEqual(self.rows[0]["balance_amount"], Decimal("1234"))
        self.assertEqual(self.rows[0]["opened_year"], 2025)

    def test_the_closed_collections_row_parses_fully(self):
        """rows[1] exercises the CLOSED path and a second remark from the
        vocabulary; without this a swapped OPEN/CLOSED group passes."""
        row = self.rows[1]
        self.assertEqual(row["lender"], "Sample Charge Off Co")
        self.assertEqual(row["remark"], "Charged off account.")
        self.assertEqual(row["opened_year"], 2022)
        self.assertEqual(row["account_status"], "CLOSED")
        self.assertEqual(row["balance_amount"], Decimal("0"))

    def test_a_negative_balance_keeps_its_row(self):
        rows = parse_collections(
            "COLLECTIONS / CHARGE OFFS REMARKS AGE STATUS BALANCE\n"
            "Sample Neg Co Collection account. 2025 OPEN -$50.00\n"
            "NEXT HEADING\n"
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["lender"], "Sample Neg Co")
        self.assertEqual(rows[0]["balance_amount"], Decimal("-50.00"))

    def test_an_unknown_remark_keeps_the_whole_prefix_as_the_lender(self):
        """Guessing where an unknown remark starts would corrupt the lender."""
        row = self.rows[2]
        self.assertEqual(row["lender"], "Sample Odd Remark Co Settled for less than full.")
        self.assertIsNone(row["remark"])

    def test_a_report_with_no_collections_section_yields_nothing(self):
        self.assertEqual(parse_collections("REVOLVING ACCOUNTS (OPEN)"), [])

    def test_a_row_with_no_age_status_balance_tail_is_skipped_not_raised(self):
        """A garbled row costs us that row, never the whole pull."""
        rows = parse_collections(
            "COLLECTIONS / CHARGE OFFS REMARKS AGE STATUS BALANCE\n"
            "Sample Garbled Co Collection account.\n"
            "Sample Collector Two Collection account. 2025 OPEN $50\n"
            "NEXT HEADING\n"
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["lender"], "Sample Collector Two")


class TestParseCreditFactors(SimpleTestCase):
    def setUp(self):
        self.factors = parse_credit_factors(FIXTURE.read_text(encoding="utf-8"))

    def test_reads_every_factor(self):
        self.assertEqual(len(self.factors), 3)

    def test_the_bullet_is_stripped(self):
        self.assertEqual(self.factors[0], "3 Rev Lates in 12-24 mo")

    def test_a_leading_dollar_sign_survives_the_strip(self):
        """An earlier draft stripped ^\\W+ and turned $4321 into 4321 --
        a wrong figure on a rep's screen."""
        self.assertEqual(self.factors[1], "$4321 Unpaid Collection(s)")

    def test_a_report_with_no_credit_factors_section_yields_nothing(self):
        """Absence means zero items, never a parse failure."""
        self.assertEqual(parse_credit_factors("REVOLVING ACCOUNTS (OPEN)"), [])

    def test_an_all_caps_credit_factor_does_not_end_the_block(self):
        """Factors are free-form vendor sentences, not tabular rows, so the
        all-caps heading heuristic cannot be trusted to bound them."""
        text = (
            "CREDIT FACTORS\n"
            "·  3 Rev Lates in 12-24 mo\n"
            "·  TOTAL REVOLVING USAGE HIGH\n"
            "·  Total Rev Usage > 75%\n"
            "CREDIT ALERTS\n"
        )
        self.assertEqual(len(parse_credit_factors(text)), 3)


class TestParseAlertsSummary(SimpleTestCase):
    def setUp(self):
        self.summary = parse_alerts_summary(FIXTURE.read_text(encoding="utf-8"))

    def test_reads_the_paired_counts(self):
        self.assertEqual(self.summary["late_pay_2yr"], 7)
        self.assertEqual(self.summary["late_pay_2yr_plus"], 3)
        self.assertEqual(self.summary["collections_open"], 2)
        self.assertEqual(self.summary["collections_closed"], 3)

    def test_reads_the_single_counts(self):
        self.assertEqual(self.summary["public_records"], 1)
        self.assertEqual(self.summary["inquiries_6mo"], 4)

    def test_a_missing_section_yields_all_none(self):
        summary = parse_alerts_summary("REVOLVING ACCOUNTS (OPEN)")
        self.assertEqual(set(summary.values()), {None})

    def test_doubled_spaces_in_a_summary_label_still_match(self):
        summary = parse_alerts_summary(
            "ALERTS SUMMARY\nLate Pay (Last  2/2+  Years) 7 / 3\nNEXT HEADING\n"
        )
        self.assertEqual(summary["late_pay_2yr"], 7)
        self.assertEqual(summary["late_pay_2yr_plus"], 3)

    def test_a_duplicated_summary_label_takes_the_last_value(self):
        summary = parse_alerts_summary(
            "ALERTS SUMMARY\nPublic Records 1\nPublic Records 2\nNEXT HEADING\n"
        )
        self.assertEqual(summary["public_records"], 2)

    def test_an_unrecognised_summary_line_does_not_disturb_the_others(self):
        summary = parse_alerts_summary(
            "ALERTS SUMMARY\nSome Unknown Label 9\nPublic Records 1\nNEXT HEADING\n"
        )
        self.assertEqual(summary["public_records"], 1)
        self.assertIsNone(summary["inquiries_6mo"])


class TestParseAdverse(SimpleTestCase):
    def test_returns_all_four_sections(self):
        result = parse_adverse(FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(len(result["late_pays"]), 6)
        self.assertEqual(len(result["collections"]), 3)
        self.assertEqual(len(result["credit_factors"]), 3)
        self.assertEqual(result["summary"]["late_pay_2yr"], 7)

    def test_a_clean_report_yields_empty_everything(self):
        """The report omits sections it has nothing to print in. Absence is
        the normal case for a borrower with no adverse history -- it is NOT a
        parse failure."""
        result = parse_adverse("REVOLVING ACCOUNTS (OPEN)\nACCOUNT RESP AGE BALANCE")
        self.assertEqual(result["late_pays"], [])
        self.assertEqual(result["collections"], [])
        self.assertEqual(result["credit_factors"], [])
        self.assertEqual(set(result["summary"].values()), {None})

    def test_empty_and_none_input_are_safe(self):
        for value in ("", None):
            result = parse_adverse(value)
            self.assertEqual(result["late_pays"], [])

    def test_an_exploding_section_parser_cannot_raise(self):
        """Nothing in this module may fail a pull that would otherwise have
        succeeded. The inquiry is already billed by the time we get here."""
        with mock.patch(
            "sales_app.utils.prefi.adverse.parse_late_pays",
            side_effect=ValueError("boom"),
        ):
            result = parse_adverse(FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(result["late_pays"], [])
        self.assertEqual(len(result["collections"]), 3)

    def test_every_key_is_present_even_when_every_parser_explodes(self):
        """Callers must be able to index all four keys unconditionally, so
        that no caller needs a try/except of its own."""
        with every_parser_exploding():
            result = parse_adverse(FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(result["late_pays"], [])
        self.assertEqual(result["collections"], [])
        self.assertEqual(result["credit_factors"], [])
        self.assertEqual(set(result["summary"].values()), {None})

    def test_the_summary_fallback_carries_the_full_set_of_keys(self):
        """A failed summary must degrade to all-None, not to a short dict a
        template would then KeyError on."""
        with mock.patch(
            "sales_app.utils.prefi.adverse.parse_alerts_summary",
            side_effect=ValueError("boom"),
        ):
            failed = parse_adverse(FIXTURE.read_text(encoding="utf-8"))["summary"]
        healthy = parse_alerts_summary(FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(failed.keys(), healthy.keys())

    def test_a_clean_report_reports_no_failed_sections(self):
        """Absence of a section is NOT a failure. Only a thrown parser is."""
        result = parse_adverse("REVOLVING ACCOUNTS (OPEN)")
        self.assertEqual(result["failed_sections"], [])

    def test_a_thrown_parser_is_named_in_failed_sections(self):
        """A caller persisting this must not delete stored late-pay rows for a
        section it could not read: a re-pull hitting a parser bug would
        otherwise erase a consumer's delinquency record and show a clean file.
        """
        with mock.patch(
            "sales_app.utils.prefi.adverse.parse_late_pays",
            side_effect=ValueError("boom"),
        ):
            result = parse_adverse(FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(result["failed_sections"], ["late_pays"])
        self.assertEqual(result["late_pays"], [])
        self.assertEqual(len(result["collections"]), 3)

    def test_every_thrown_parser_is_named(self):
        with every_parser_exploding():
            result = parse_adverse("anything")
        self.assertEqual(
            sorted(result["failed_sections"]),
            sorted(["late_pays", "collections", "credit_factors", "summary"]),
        )

    def test_a_failed_summary_yields_none_not_zero(self):
        """A count we could not read is not a count of nothing."""
        with mock.patch(
            "sales_app.utils.prefi.adverse.parse_alerts_summary",
            side_effect=ValueError("boom"),
        ):
            result = parse_adverse(FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(set(result["summary"].values()), {None})
        self.assertIn("summary", result["failed_sections"])

    def test_the_failure_log_carries_no_report_content(self):
        """This module runs against real consumers' credit reports. A future
        parser doing an unguarded int() on a substring would leak a fragment of
        someone's credit file into the logs via the exception message."""
        with mock.patch(
            "sales_app.utils.prefi.adverse.parse_late_pays",
            side_effect=ValueError("SAMPLE TRUNCATED BA 120 - 05/25"),
        ):
            with self.assertLogs(
                "sales_app.utils.prefi.adverse", level="WARNING"
            ) as logs:
                parse_adverse(FIXTURE.read_text(encoding="utf-8"))
        message = logs.records[0].getMessage()
        self.assertNotIn("SAMPLE", message)
        self.assertNotIn("120 - 05/25", message)


class TestAttachRule(SimpleTestCase):
    """Attaching a late pay to the OPEN tradeline it belongs to.

    Attaches against SOFT-PULL ROWS, which carry client_token and
    account_name, not against raw tradelines -- client_token is minted in
    mapping.py:_tradeline_token and is the identity the household page keys on.
    """

    def setUp(self):
        text = FIXTURE.read_text(encoding="utf-8")
        self.late_pays = parse_late_pays(text)
        self.rows = to_soft_pull_rows({}, user_id=1, report_text=text)
        self.attached = attach_late_pays(self.late_pays, self.rows)
        self.by_lender = {r["lender"]: r for r in self.attached}
        self.token_of = {r["account_name"]: r["client_token"] for r in self.rows}

    def test_an_exact_lender_match_attaches(self):
        self.assertEqual(
            self.by_lender["SAMPLE AGGREGATE CU"]["matched_client_token"],
            self.token_of["SAMPLE AGGREGATE CU"],
        )

    def test_a_truncated_name_attaches_by_prefix(self):
        """The ACCOUNT column truncates at 18 chars plus '...' while tradeline
        lenders truncate at 20, so the stem is a genuine prefix."""
        self.assertEqual(
            self.by_lender["SAMPLE LONG NAME BA..."]["matched_client_token"],
            self.token_of["SAMPLE LONG NAME BANK"],
        )

    def test_a_closed_account_never_attaches(self):
        """THE TRAP. On a real FICO 500 specimen two late-pay rows read
        AMERICAN EXPRESS on CLOSED accounts while the borrower also held an
        OPEN American Express card. Matching on lender alone would paint a
        current account with a closed account's 120-day delinquency.
        """
        row = self.by_lender["SAMPLE CLOSED TRAP"]
        self.assertEqual(row["account_status"], "Closed")
        self.assertIsNone(row["matched_client_token"])
        # Not vacuous: an open tradeline of that exact name IS on file, so
        # only the status gate can be what stopped the attach.
        self.assertIn("SAMPLE CLOSED TRAP", self.token_of)

    def test_two_accounts_at_one_lender_attach_to_neither(self):
        """No guessing. Same call as the household merge rule: matches are
        exact and perfect, or they do not happen."""
        self.assertIsNone(self.by_lender["SAMPLE DUPE BANK"]["matched_client_token"])

    def test_an_unmatched_lender_is_kept_not_dropped(self):
        """For a borrower whose adverse accounts are all closed, the unmatched
        row is the only record they get."""
        orphan = [{"lender": "NOT ON ANY TRADELINE", "account_status": "Open"}]
        result = attach_late_pays(orphan, self.rows)
        self.assertEqual(len(result), 1)
        self.assertIsNone(result[0]["matched_client_token"])

    def test_attaching_against_no_rows_is_safe(self):
        result = attach_late_pays(self.late_pays, [])
        self.assertTrue(all(r["matched_client_token"] is None for r in result))

    def test_an_untruncated_name_gets_no_prefix_fallback(self):
        """"CAPITAL ONE" must not attach to "CAPITAL ONE AUTO FINANCE" -- a
        card's delinquency filed under an auto loan is an attach on a guess."""
        rows = [{"account_name": "CAPITAL ONE AUTO FIN", "client_token": "tok-auto"}]
        result = attach_late_pays(
            [{"lender": "CAPITAL ONE", "account_status": "Open"}], rows
        )
        self.assertIsNone(result[0]["matched_client_token"])

    def test_a_short_exact_name_still_attaches(self):
        """Exact equality is not a guess, so the length guard must not block
        it. "AMEX" is a real production lender string."""
        rows = [{"account_name": "AMEX", "client_token": "tok-amex"}]
        result = attach_late_pays([{"lender": "AMEX", "account_status": "Open"}], rows)
        self.assertEqual(result[0]["matched_client_token"], "tok-amex")

    def test_a_short_truncated_stem_still_refuses(self):
        rows = [{"account_name": "ABCDEFGHIJK BANK", "client_token": "tok-x"}]
        result = attach_late_pays(
            [{"lender": "ABC...", "account_status": "Open"}], rows
        )
        self.assertIsNone(result[0]["matched_client_token"])

    def test_a_stem_too_short_to_identify_a_lender_does_not_attach(self):
        """'ABC...' would prefix-match half the book. Refusing to attach is
        always safe; attaching to the wrong account is not."""
        rows = [{"account_name": "ABC BANK OF SOMEWHERE", "client_token": "tok"}]
        result = attach_late_pays(
            [{"lender": "ABC...", "account_status": "Open"}], rows
        )
        self.assertIsNone(result[0]["matched_client_token"])

    def test_the_input_rows_are_not_mutated(self):
        """The caller's parsed late pays are reused elsewhere in the pull."""
        self.assertTrue(all("matched_client_token" not in r for r in self.late_pays))


class TestAttachCollectionsRule(SimpleTestCase):
    """Attaching a charge-off to the OPEN tradeline it belongs to.

    Same three rules as TestAttachRule -- read that class for why each exists.
    What is tested here is the ONE difference, and it is a difference the
    module's own docstring flagged as a trap before this function existed:
    parse_collections emits the report's uppercase "OPEN"/"CLOSED" while
    parse_late_pays emits "Open"/"Closed".

    Hand-built inputs rather than the fixture, deliberately. The fixture's
    three collections are collection AGENCIES, whose names match no tradeline
    -- which is the realistic common case and is asserted below -- so it
    cannot exercise a successful attach without changing the counts a dozen
    other tests in this file assert on.
    """

    def setUp(self):
        self.rows = [
            {"account_name": "SAMPLE CHARGED OFF CO", "client_token": "tok-charged"},
            {"account_name": "SAMPLE OTHER BANK", "client_token": "tok-other"},
        ]

    def test_an_open_collection_attaches_to_its_tradeline(self):
        """A charged-off account the bureau still reports OPEN appears in an
        open accounts section too, so the rep sees the charge-off ON the row
        rather than having to spot the lender again in the list below."""
        result = attach_collections(
            [{"lender": "SAMPLE CHARGED OFF CO", "account_status": "OPEN"}], self.rows
        )
        self.assertEqual(result[0]["matched_client_token"], "tok-charged")

    def test_the_uppercase_status_is_the_whole_reason_this_function_exists(self):
        """THE TRAP attach_late_pays' closing NOTE warns about. Reusing that
        function here would compare "OPEN" against "Open" and attach nothing,
        silently and forever -- and a feature that attaches nothing looks
        exactly like a book of clean files. This asserts the trap is real, so
        nobody can "simplify" attach_collections away into attach_late_pays.
        """
        row = [{"lender": "SAMPLE CHARGED OFF CO", "account_status": "OPEN"}]
        self.assertIsNone(attach_late_pays(row, self.rows)[0]["matched_client_token"])
        self.assertEqual(
            attach_collections(row, self.rows)[0]["matched_client_token"],
            "tok-charged",
        )

    def test_a_closed_collection_never_attaches(self):
        """Rule 1. A closed charge-off filed against a live account would
        paint a current debt with a dead one's history."""
        result = attach_collections(
            [{"lender": "SAMPLE CHARGED OFF CO", "account_status": "CLOSED"}],
            self.rows,
        )
        self.assertIsNone(result[0]["matched_client_token"])
        # Not vacuous: an open tradeline of that exact name IS on file, so
        # only the status gate can be what stopped the attach.
        self.assertIn(
            "SAMPLE CHARGED OFF CO", [r["account_name"] for r in self.rows]
        )

    def test_two_accounts_at_one_lender_attach_to_neither(self):
        """Rule 3. There is no account mask in the collections block to tell
        them apart, and guessing is how one account's charge-off gets filed
        against another."""
        rows = [
            {"account_name": "SAMPLE DUPE BANK", "client_token": "tok-a"},
            {"account_name": "SAMPLE DUPE BANK", "client_token": "tok-b"},
        ]
        result = attach_collections(
            [{"lender": "SAMPLE DUPE BANK", "account_status": "OPEN"}], rows
        )
        self.assertIsNone(result[0]["matched_client_token"])

    def test_an_unmatched_collection_is_kept_not_dropped(self):
        """The normal case. A collection agency's own tradeline matches no
        open account, and the person-level block is the only place it can
        appear at all -- dropping it here would lose it entirely."""
        result = attach_collections(
            [{"lender": "SOME COLLECTION AGENCY", "account_status": "OPEN"}], self.rows
        )
        self.assertEqual(len(result), 1)
        self.assertIsNone(result[0]["matched_client_token"])

    def test_an_untruncated_name_gets_no_prefix_fallback(self):
        """Rule 2, and for collections this is the ordinary path rather than
        the exotic one: parse_collections reads the lender UNTRUNCATED, so the
        "..." stem fallback should essentially never fire."""
        rows = [{"account_name": "SAMPLE BANK OF NOWHERE", "client_token": "tok"}]
        result = attach_collections(
            [{"lender": "SAMPLE BANK", "account_status": "OPEN"}], rows
        )
        self.assertIsNone(result[0]["matched_client_token"])

    def test_a_missing_status_does_not_attach(self):
        """account_status is nullable on the model, so a stored row can reach
        this with None. `None.upper()` would raise inside a pull that must
        never fail; the guard turns it into a refusal instead."""
        result = attach_collections(
            [{"lender": "SAMPLE CHARGED OFF CO", "account_status": None}], self.rows
        )
        self.assertIsNone(result[0]["matched_client_token"])

    def test_attaching_against_no_rows_is_safe(self):
        result = attach_collections(
            [{"lender": "SAMPLE CHARGED OFF CO", "account_status": "OPEN"}], []
        )
        self.assertIsNone(result[0]["matched_client_token"])

    def test_the_fixture_s_agency_collections_attach_to_nothing(self):
        """The realistic common case, asserted so a future change that starts
        attaching agency names shows up here. All three fixture collections
        are agencies; none names an open tradeline."""
        text = FIXTURE.read_text(encoding="utf-8")
        result = attach_collections(
            parse_collections(text),
            to_soft_pull_rows({}, user_id=1, report_text=text),
        )
        self.assertEqual(len(result), 3)
        self.assertTrue(all(r["matched_client_token"] is None for r in result))

    def test_the_input_rows_are_not_mutated(self):
        """The caller's parsed collections are reused elsewhere in the pull."""
        collections = [{"lender": "SAMPLE CHARGED OFF CO", "account_status": "OPEN"}]
        attach_collections(collections, self.rows)
        self.assertNotIn("matched_client_token", collections[0])
