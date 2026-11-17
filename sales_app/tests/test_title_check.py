"""Title record vs file checks on the client page (sales_app/title_check.py).

Two halves:

* RunChecksTests -- every rule, pure, against hand-built payloads.
  MatchBandTests and PersonalRecordsAgeTests: the 90% / 70% bands and the
  age fill, pure too.
* ClientPageTitleCheckTests -- the panel, the button lock and the resolve
  endpoint, against the real ORM. AutoValidateTests: what opening the page
  writes on its own.
"""

import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.db.models.signals import post_save
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from sales_app import personal_records_age, title_check
from sales_app.models import (
    ClientFieldEdit,
    FinancialStatus,
    PropertyRecord,
    TitleCheckResolution,
    Users,
)
from sales_app.signals import financial_status_refresh_cached_savings
from sales_app.tests.test_add_spouse_356 import AddSpouseBase

NOW = datetime.datetime(2026, 10, 12, tzinfo=datetime.timezone.utc)


def _loan(**fields):
    entry = {
        "position": "First",
        "loanType": "Va",
        "loanTypeCode": "VA",
        "lenderName": "NAVY FEDERAL CREDIT UNION",
        "amount": 303000,
        "interestRate": None,
        "term": "360",
        "documentDate": "2013-12-02T00:00:00.000Z",
    }
    entry.update(fields)
    return entry


def _data(
    owners=("Garland Bourgeois", "Cortenia Just Bourgeois"), loans=None, **fields
):
    owner_info = {"ownerOccupied": True}
    for field, name in zip(("owner1FullName", "owner2FullName"), owners):
        owner_info[field] = name
    data = {
        "ownerInfo": owner_info,
        "currentMortgages": [_loan()] if loans is None else loans,
        "estimatedValue": 450000,
        "estimatedMortgageBalance": "220000",
        "lastSale": {
            "buyerNames": "Garland Bourgeois, Cortenia L Just Bourgeois",
            "saleDate": "2013-12-02T00:00:00.000Z",
            "saleAmount": 297500,
        },
        "taxInfo": {"taxAmount": "1884.00"},
    }
    data.update(fields)
    return data


def _record(
    data=None, address_used="9606 PORTAL CT, SUMMERVILLE SC 29485", days_old=10
):
    return SimpleNamespace(
        payload={"data": _data() if data is None else data},
        address_used=address_used,
        fetched_at=NOW - datetime.timedelta(days=days_old),
    )


CLIENT = SimpleNamespace(
    first_name="CORTENIA", last_name="JUSTBOURGEOIS", address="9606 PORTAL CT"
)


def _file(**fields):
    """A file that agrees with _data() on every checked figure."""
    values = dict(
        level=1,
        mortgage_highest_balance=Decimal("218070"),
        mortgage_overall_balance=Decimal("218070"),
        original_loan_amount=Decimal("303000"),
        original_loan_date="20131202",
        mortgage_term_length=360,
        mortgage_current_rate=Decimal("4.00"),
        mortgage_secondary_number=None,
        second_mortgage_balance=None,
        heloc_balance=None,
        home_market_value=Decimal("454493"),
        purchase_date="02/12/2013",
        purchase_price=Decimal("297500"),
        property_taxes=Decimal("1884"),
    )
    values.update(fields)
    return SimpleNamespace(**values)


def _keys(findings):
    return {finding.key: finding for finding in findings}


class RunChecksTests(SimpleTestCase):
    def check(self, fs=None, record=None, user=CLIENT):
        return _keys(
            title_check.run_checks(user, fs or _file(), record or _record(), now=NOW)
        )

    def test_a_file_that_agrees_with_the_title_has_no_findings(self):
        self.assertEqual(self.check(), {})

    def test_no_payload_means_nothing_to_check(self):
        self.assertEqual(title_check.run_checks(CLIENT, _file(), None, now=NOW), [])

    # --- ownership ---------------------------------------------------------

    def test_a_client_not_on_the_title_is_an_error_needing_a_note(self):
        finding = self.check(record=_record(_data(owners=("SMITH FAMILY TRUST",))))[
            "ownership"
        ]
        self.assertEqual(finding.severity, title_check.ERROR)
        self.assertTrue(finding.blocking)
        self.assertTrue(finding.note_required)
        self.assertEqual(finding.title_display, "SMITH FAMILY TRUST")

    def test_a_client_who_sold_is_told_so(self):
        data = _data(owners=("HEBA BANDAR",))
        data["lastSale"] = {
            "buyerNames": "HEBA BANDAR",
            "sellerNames": "Cortenia Just Bourgeois",
            "saleDate": "2026-06-16T00:00:00.000Z",
        }
        finding = self.check(record=_record(data))["ownership"]
        self.assertIn("sold this home on 06/16/2026 to HEBA BANDAR", finding.message)

    def test_not_owner_occupied_is_a_warning(self):
        data = _data()
        data["ownerInfo"]["ownerOccupied"] = False
        self.assertEqual(
            self.check(record=_record(data))["owner_occupied"].severity,
            title_check.WARNING,
        )

    # --- address -----------------------------------------------------------

    def test_a_record_for_another_address_short_circuits_every_other_check(self):
        findings = self.check(
            fs=_file(original_loan_amount=Decimal("1")),
            record=_record(address_used="12 ELM ST, SUMMERVILLE SC 29485"),
        )
        self.assertEqual(set(findings), {"address"})

    # --- loan --------------------------------------------------------------

    def test_a_va_client_whose_title_loan_is_fha_is_an_error(self):
        record = _record(_data(loans=[_loan(loanType="Fha", loanTypeCode="FHA")]))
        finding = self.check(record=record)["loan_type"]
        self.assertEqual(finding.severity, title_check.ERROR)
        self.assertEqual((finding.title_display, finding.file_display), ("FHA", "VA"))

    def test_a_wrong_type_can_be_changed_to_the_titles(self):
        record = _record(_data(loans=[_loan(loanType="Fha", loanTypeCode="FHA")]))
        finding = self.check(record=record)["loan_type"]
        self.assertEqual(
            finding.actions, (title_check.USE_TITLE, title_check.ACKNOWLEDGE)
        )
        self.assertEqual(finding.input_name, title_check.TYPE_INPUT)
        self.assertEqual(finding.options, (("FHA", "FHA"),))

    def test_a_va_loan_filed_as_fha_offers_both_va_types(self):
        finding = self.check(fs=_file(level=3))["loan_type"]
        self.assertEqual((finding.title_display, finding.file_display), ("VA", "FHA"))
        self.assertEqual(
            finding.options, (("VA-CASH-OUT", "VA Cash-Out"), ("IRRRLS", "IRRRL"))
        )
        self.assertEqual(finding.title_input, "VA-CASH-OUT")
        self.assertEqual(finding.option_label("IRRRLS"), "IRRRL")
        self.assertIsNone(finding.option_label("DSCR"))

    def test_a_conventional_loan_filed_as_va_offers_the_conventional_types(self):
        record = _record(
            _data(loans=[_loan(loanType="Conventional", loanTypeCode="CNV")])
        )
        finding = self.check(record=record)["loan_type"]
        self.assertEqual(
            finding.options,
            (("CONVENTIONAL", "Conventional"), ("CASH-OUT-GENERAL", "Cash-Out")),
        )

    def test_a_level_without_a_loan_type_rule_is_not_checked(self):
        record = _record(_data(loans=[_loan(loanType="Fha", loanTypeCode="FHA")]))
        self.assertNotIn("loan_type", self.check(fs=_file(level=8), record=record))

    def test_a_va_loan_on_a_no_entitlement_cashout_client_is_a_warning(self):
        finding = self.check(fs=_file(level=8))["va_entitlement"]
        self.assertEqual(finding.severity, title_check.WARNING)
        self.assertEqual(
            finding.actions, (title_check.USE_TITLE, title_check.KEEP_FILE)
        )
        self.assertEqual(finding.title_input, "VA-CASH-OUT")

    def test_an_original_amount_inside_tolerance_is_not_flagged(self):
        self.assertNotIn(
            "original_loan_amount",
            self.check(fs=_file(original_loan_amount=Decimal("302500"))),
        )

    def test_an_original_amount_past_tolerance_offers_the_title_value(self):
        finding = self.check(fs=_file(original_loan_amount=Decimal("250000")))[
            "original_loan_amount"
        ]
        self.assertEqual(finding.severity, title_check.WARNING)
        self.assertEqual(
            finding.actions, (title_check.USE_TITLE, title_check.KEEP_FILE)
        )
        self.assertEqual(finding.title_input, "303000")

    def test_a_blank_original_amount_is_an_info_fill(self):
        finding = self.check(fs=_file(original_loan_amount=None))[
            "original_loan_amount"
        ]
        self.assertEqual(finding.severity, title_check.INFO)
        self.assertEqual(finding.file_display, "blank")

    def test_a_loan_date_months_apart_is_flagged(self):
        finding = self.check(fs=_file(original_loan_date="20180601"))[
            "original_loan_date"
        ]
        self.assertEqual(
            (finding.title_display, finding.file_display), ("12/02/2013", "06/01/2018")
        )
        self.assertEqual(finding.title_input, "12/02/2013")

    def test_an_older_title_loan_date_says_the_refinance_may_not_be_recorded(self):
        finding = self.check(fs=_file(original_loan_date="20180601"))[
            "original_loan_date"
        ]
        self.assertIn("earlier than the file says", finding.message)

    def test_a_float_loan_date_from_an_import_reads_as_the_date(self):
        self.assertNotIn(
            "original_loan_date", self.check(fs=_file(original_loan_date="20131202.0"))
        )

    # --- a new loan: amount and date on one line ---------------------------

    def new_loan(self, **file_fields):
        record = _record(
            _data(loans=[_loan(amount=350000, documentDate="2025-11-25T00:00:00.000Z")])
        )
        return self.check(fs=_file(**file_fields), record=record)

    def test_a_newer_loan_on_the_title_is_one_row_with_amount_and_date(self):
        findings = self.new_loan()
        self.assertNotIn("original_loan_amount", findings)
        self.assertNotIn("original_loan_date", findings)
        finding = findings["new_loan"]
        self.assertEqual(finding.label, "New loan")
        self.assertEqual(finding.severity, title_check.WARNING)
        self.assertEqual(finding.title_display, "$350,000 · 11/25/2025")
        self.assertEqual(finding.file_display, "$303,000 · 12/02/2013")

    def test_using_the_title_on_a_new_loan_writes_both_amount_and_date(self):
        finding = self.new_loan()["new_loan"]
        self.assertEqual(
            finding.actions, (title_check.USE_TITLE, title_check.KEEP_FILE)
        )
        self.assertEqual(
            finding.title_inputs,
            {"original_loan_amount": "350000", "original_loan_date": "11/25/2025"},
        )

    def test_a_new_loan_with_the_same_amount_is_still_one_row(self):
        record = _record(_data(loans=[_loan(documentDate="2025-11-25T00:00:00.000Z")]))
        findings = self.check(record=record)
        self.assertEqual(findings["new_loan"].title_display, "$303,000 · 11/25/2025")
        self.assertNotIn("original_loan_amount", findings)

    def test_a_new_loan_without_an_amount_on_title_writes_only_the_date(self):
        record = _record(
            _data(loans=[_loan(amount=None, documentDate="2025-11-25T00:00:00.000Z")])
        )
        finding = self.check(record=record)["new_loan"]
        self.assertEqual(finding.title_display, "blank · 11/25/2025")
        self.assertEqual(finding.title_inputs, {"original_loan_date": "11/25/2025"})

    def test_a_blank_file_date_is_a_fill_not_a_new_loan(self):
        findings = self.check(fs=_file(original_loan_date=None))
        self.assertNotIn("new_loan", findings)
        self.assertEqual(findings["original_loan_date"].severity, title_check.INFO)

    def test_a_rate_only_compares_when_the_title_has_one(self):
        self.assertNotIn("mortgage_current_rate", self.check())
        record = _record(_data(loans=[_loan(interestRate=3.25)]))
        self.assertIn("mortgage_current_rate", self.check(record=record))

    def test_a_rate_within_an_eighth_is_not_flagged(self):
        record = _record(_data(loans=[_loan(interestRate=4.125)]))
        self.assertNotIn("mortgage_current_rate", self.check(record=record))

    def test_a_term_difference_writes_through_the_edit_form_input(self):
        finding = self.check(fs=_file(mortgage_term_length=180))["mortgage_term_length"]
        self.assertEqual(finding.input_name, "mortgage_current_term_length")

    def test_a_balance_far_from_the_title_estimate_can_only_be_acknowledged(self):
        finding = self.check(fs=_file(mortgage_highest_balance=Decimal("120000")))[
            "mortgage_balance"
        ]
        self.assertEqual(finding.actions, (title_check.ACKNOWLEDGE,))

    def test_a_second_loan_on_title_missing_from_the_file_is_flagged(self):
        record = _record(_data(loans=[_loan(), _loan(position="Second", amount=40000)]))
        self.assertEqual(
            self.check(record=record)["second_mortgage"].severity, title_check.WARNING
        )

    def test_the_second_mortgage_row_says_what_the_file_now_counts(self):
        second = _loan(
            position="Second",
            loanType="Conventional",
            loanTypeCode="CNV",
            amount=60000,
            interestRate=8.5,
            term="240",
            lenderName="Pentagon Fcu",
            documentDate="2024-10-01T00:00:00.000Z",
        )
        fs = _file(
            installment_debt=Decimal("75000"),
            installment_debt_wo_student_loan=Decimal("75000"),
            student_loan_balance=Decimal("0"),
            resolving_debt=Decimal("0"),
            bankcard_balance=None,
        )
        finding = self.check(fs=fs, record=_record(_data(loans=[_loan(), second])))[
            "second_mortgage"
        ]
        self.assertEqual(finding.title_display, "$60,000 signed 10/01/2024")
        self.assertIn("$60,000 second mortgage from Pentagon Fcu", finding.message)
        self.assertIn("At 8.5% over 240 months it pays $521 a month", finding.message)
        self.assertIn("of installment", finding.message)

    def test_a_second_mortgage_with_no_rate_on_the_deed_says_one_was_assumed(self):
        second = _loan(
            position="Second",
            loanType="Conventional",
            loanTypeCode="CNV",
            amount=60000,
            documentDate="2024-10-01T00:00:00.000Z",
        )
        finding = self.check(record=_record(_data(loans=[_loan(), second])))[
            "second_mortgage"
        ]
        self.assertIn("home-equity rate assumed", finding.message)

    def test_a_credit_line_on_title_is_info_not_a_balance_conflict(self):
        line = _loan(
            position="Second",
            loanType="Credit Line (Revolving)",
            loanTypeCode="LOC",
            amount=50000,
        )
        finding = self.check(record=_record(_data(loans=[_loan(), line])))["heloc"]
        self.assertEqual(finding.severity, title_check.INFO)

    def test_a_file_mortgage_with_none_on_title_is_flagged(self):
        record = _record(_data(loans=[]))
        self.assertIn("no_mortgage", self.check(record=record))

    def test_lender_names_are_never_compared(self):
        # Originating lender vs servicer legitimately differ.
        record = _record(_data(loans=[_loan(lenderName="SOMEONE ELSE ENTIRELY")]))
        self.assertEqual(self.check(record=record), {})

    # --- property ----------------------------------------------------------

    def test_the_1900_placeholder_purchase_date_reads_as_blank(self):
        finding = self.check(fs=_file(purchase_date="01/01/1900"))["purchase_date"]
        self.assertEqual(finding.severity, title_check.INFO)
        self.assertEqual(finding.title_input, "12/02/2013")

    def test_purchase_facts_are_not_compared_when_someone_else_bought(self):
        data = _data()
        data["lastSale"]["buyerNames"] = "A STRANGER"
        self.assertEqual(
            self.check(fs=_file(purchase_price=Decimal("1")), record=_record(data)), {}
        )

    def test_a_monthly_looking_tax_figure_says_so(self):
        finding = self.check(fs=_file(property_taxes=Decimal("157")))["property_taxes"]
        self.assertIn("looks monthly", finding.message)

    def test_a_home_value_far_from_the_title_is_flagged(self):
        self.assertIn(
            "home_market_value",
            self.check(fs=_file(home_market_value=Decimal("300000"))),
        )

    # --- age ---------------------------------------------------------------

    def test_a_stale_record_is_info(self):
        finding = self.check(record=_record(days_old=400))["stale"]
        self.assertEqual(finding.severity, title_check.INFO)


class LoanFactsTests(SimpleTestCase):
    def facts(self, fs=None, record=None, user=CLIENT):
        return title_check.loan_facts(user, fs or _file(), record or _record())

    def test_both_sides_show_when_they_agree(self):
        facts = self.facts()
        self.assertFalse(facts.is_new_loan)
        self.assertEqual(
            (facts.file_amount_display, facts.file_date_display),
            ("$303,000", "12/02/2013"),
        )
        self.assertEqual(
            (facts.title_amount_display, facts.title_date_display),
            ("$303,000", "12/02/2013"),
        )

    def test_a_newer_title_loan_is_a_new_loan_on_one_line(self):
        record = _record(
            _data(loans=[_loan(amount=350000, documentDate="2025-11-25T00:00:00.000Z")])
        )
        facts = self.facts(record=record)
        self.assertTrue(facts.is_new_loan)
        self.assertEqual(facts.file_line, "$303,000 · 12/02/2013")
        self.assertEqual(facts.title_line, "$350,000 · 11/25/2025")

    def test_without_a_record_only_the_file_side_shows(self):
        facts = title_check.loan_facts(CLIENT, _file(), None)
        self.assertEqual(facts.file_amount_display, "$303,000")
        self.assertFalse(facts.title_checked)
        self.assertEqual(facts.title_line, "")
        self.assertFalse(facts.is_new_loan)

    def test_a_record_for_another_address_compares_nothing(self):
        facts = self.facts(record=_record(address_used="1 ELSEWHERE RD, OTHERTOWN SC"))
        self.assertFalse(facts.title_checked)

    def test_no_file_no_facts(self):
        self.assertIsNone(title_check.loan_facts(CLIENT, None, _record()))


class SplitResolvedTests(SimpleTestCase):
    def finding(self, file_display="$250,000"):
        return title_check.Finding(
            key="original_loan_amount",
            severity=title_check.WARNING,
            label="x",
            message="x",
            title_display="$303,000",
            file_display=file_display,
        )

    def resolution(self, finding, minutes=0):
        return SimpleNamespace(
            id=minutes,
            check_key=finding.key,
            fingerprint=finding.fingerprint,
            resolved_at=NOW + datetime.timedelta(minutes=minutes),
        )

    def test_a_resolution_for_the_same_values_resolves_it(self):
        finding = self.finding()
        open_, resolved = title_check.split_resolved(
            [finding], [self.resolution(finding)]
        )
        self.assertEqual((open_, len(resolved)), ([], 1))

    def test_a_change_to_either_value_reopens_it(self):
        old = self.finding("$250,000")
        new = self.finding("$260,000")
        open_, resolved = title_check.split_resolved([new], [self.resolution(old)])
        self.assertEqual((open_, resolved), ([new], []))

    def test_only_the_newest_resolution_counts(self):
        finding = self.finding()
        other = self.finding("$1")
        open_, _ = title_check.split_resolved(
            [finding], [self.resolution(finding, 0), self.resolution(other, 5)]
        )
        self.assertEqual(open_, [finding])


class AppliedTitleValuesTests(SimpleTestCase):
    def resolution(self, key, action, minutes=0):
        return SimpleNamespace(
            id=minutes,
            check_key=key,
            action=action,
            fingerprint="x",
            resolved_at=NOW + datetime.timedelta(minutes=minutes),
        )

    def test_an_applied_title_value_with_no_open_finding_is_listed(self):
        applied = title_check.applied_title_values(
            [], [self.resolution("original_loan_amount", title_check.USE_TITLE)]
        )
        self.assertEqual([label for label, _ in applied], ["Original loan amount"])

    def test_a_kept_file_value_is_not_listed_as_applied(self):
        self.assertEqual(
            title_check.applied_title_values(
                [], [self.resolution("purchase_price", title_check.KEEP_FILE)]
            ),
            [],
        )

    def test_a_key_that_is_open_again_is_not_listed(self):
        finding = title_check.Finding(
            key="purchase_price", severity=title_check.WARNING, label="x", message="x"
        )
        self.assertEqual(
            title_check.applied_title_values(
                [finding], [self.resolution("purchase_price", title_check.USE_TITLE)]
            ),
            [],
        )


class ClientPageTitleCheckTests(AddSpouseBase):
    """The panel, the lock and the endpoint. The primary client is level 2 (VA)."""

    def setUp(self):
        super().setUp()
        PropertyRecord.objects.create(
            user_id=self.primary.user_id,
            address_used="14 COPPER LOOP, SANFORD NC 27332",
            outcome=PropertyRecord.Outcome.HIT,
            payload={
                "data": _data(
                    owners=("JAMES JOHNSON",),
                    loans=[
                        _loan(amount=250000, documentDate="2018-06-01T00:00:00.000Z")
                    ],
                    estimatedValue=400000,
                    estimatedMortgageBalance="300000",
                    lastSale={},
                    taxInfo={},
                )
            },
            name_confirmed=True,
            fetched_at=timezone.now(),
        )

    def page(self):
        return self.client.get(reverse("user_detail", args=[self.primary.user_id]))

    def resolve(self, finding, action, note=""):
        post_save.disconnect(
            financial_status_refresh_cached_savings, sender=FinancialStatus
        )
        try:
            return self.client.post(
                reverse("resolve_title_check", args=[self.primary.user_id]),
                {
                    "check_key": finding.key,
                    "fingerprint": finding.fingerprint,
                    "action": action,
                    "note": note,
                },
            )
        finally:
            post_save.connect(
                financial_status_refresh_cached_savings, sender=FinancialStatus
            )

    def open_findings(self):
        return _keys(self.page().context["title_check"].open)

    def test_the_page_renders_the_panel_with_a_fill(self):
        response = self.page()
        self.assertContains(response, 'id="titleCheckPanel"')
        self.assertIn("original_loan_amount", self.open_findings())

    def test_using_the_title_value_writes_it_and_closes_the_finding(self):
        finding = self.open_findings()["original_loan_amount"]
        response = self.resolve(finding, title_check.USE_TITLE)
        self.assertTrue(response.json()["success"], response.json())
        self.primary_fin.refresh_from_db()
        self.assertEqual(self.primary_fin.original_loan_amount, Decimal("250000"))
        self.assertNotIn("original_loan_amount", self.open_findings())
        row = TitleCheckResolution.objects.get(user_id=self.primary.user_id)
        self.assertEqual((row.action, row.resolved_by), ("use_title", "rep"))
        self.assertContains(
            self.page(), "Set to the title value, <strong>$250,000</strong>"
        )

    def test_an_error_locks_the_menus_until_resolved_with_a_note(self):
        PropertyRecord.objects.filter(user_id=self.primary.user_id).update(
            payload={"data": _data(owners=("SMITH FAMILY TRUST",), loans=[])}
        )
        response = self.page()
        self.assertTrue(response.context["title_check"].blocking)
        self.assertContains(
            response, 'title="Resolve the data validation errors above first"'
        )

        finding = self.open_findings()["ownership"]
        self.assertEqual(
            self.resolve(finding, title_check.ACKNOWLEDGE).status_code, 400
        )
        self.assertTrue(
            self.resolve(
                finding,
                title_check.ACKNOWLEDGE,
                note="Held in the client's family trust",
            ).json()["success"]
        )
        self.assertFalse(self.page().context["title_check"].blocking)

    def test_the_original_loan_shows_in_the_open_panel(self):
        response = self.page()
        self.assertContains(response, 'data-loan-fact="original_loan_amount"')
        self.assertContains(response, 'data-loan-fact="original_loan_date"')
        self.assertContains(response, "06/01/2018")

    def test_the_original_loan_shows_in_the_collapsed_chip_too(self):
        self.resolve(
            self.open_findings()["original_loan_amount"], title_check.USE_TITLE
        )
        response = self.page()
        self.assertContains(response, 'id="dataValidation"')
        self.assertContains(response, 'data-loan-fact="original_loan_amount"')
        self.assertContains(response, "$250,000")

    def test_using_the_title_on_a_new_loan_writes_amount_and_date(self):
        PropertyRecord.objects.filter(user_id=self.primary.user_id).update(
            payload={
                "data": _data(
                    owners=("JAMES JOHNSON",),
                    loans=[
                        _loan(amount=350000, documentDate="2025-11-25T00:00:00.000Z")
                    ],
                    estimatedValue=400000,
                    estimatedMortgageBalance="300000",
                    lastSale={},
                    taxInfo={},
                )
            }
        )
        response = self.page()
        self.assertContains(response, 'data-loan-fact="new_loan"')
        finding = self.open_findings()["new_loan"]
        self.assertTrue(self.resolve(finding, title_check.USE_TITLE).json()["success"])
        self.primary_fin.refresh_from_db()
        self.assertEqual(self.primary_fin.original_loan_amount, Decimal("350000"))
        self.assertEqual(self.primary_fin.original_loan_date, "20251125")
        self.assertNotIn("new_loan", self.open_findings())

    def file_as_fha(self):
        """The primary client (VA on the title) filed as FHA: a loan-type error."""
        post_save.disconnect(
            financial_status_refresh_cached_savings, sender=FinancialStatus
        )
        try:
            FinancialStatus.objects.filter(pk=self.primary_fin.pk).update(level=3)
        finally:
            post_save.connect(
                financial_status_refresh_cached_savings, sender=FinancialStatus
            )
        return self.open_findings()["loan_type"]

    def resolve_with(self, finding, action, **extra):
        post_save.disconnect(
            financial_status_refresh_cached_savings, sender=FinancialStatus
        )
        try:
            return self.client.post(
                reverse("resolve_title_check", args=[self.primary.user_id]),
                {
                    "check_key": finding.key,
                    "fingerprint": finding.fingerprint,
                    "action": action,
                    **extra,
                },
            )
        finally:
            post_save.connect(
                financial_status_refresh_cached_savings, sender=FinancialStatus
            )

    def test_a_va_loan_filed_as_fha_can_be_changed_to_irrrl(self):
        finding = self.file_as_fha()
        self.assertContains(self.page(), 'data-choice-for="loan_type"')
        response = self.resolve_with(finding, title_check.USE_TITLE, choice="IRRRLS")
        self.assertTrue(response.json()["success"], response.json())
        self.primary_fin.refresh_from_db()
        self.assertEqual(self.primary_fin.level, 2)
        self.assertNotIn("loan_type", self.open_findings())
        self.assertFalse(self.page().context["title_check"].blocking)
        self.assertEqual(
            TitleCheckResolution.objects.get(check_key="loan_type").title_value, "IRRRL"
        )

    def test_changing_the_type_needs_no_note_but_keeping_it_does(self):
        finding = self.file_as_fha()
        self.assertEqual(
            self.resolve_with(finding, title_check.ACKNOWLEDGE).status_code, 400
        )
        self.assertTrue(
            self.resolve_with(finding, title_check.USE_TITLE).json()["success"]
        )
        self.primary_fin.refresh_from_db()
        self.assertEqual(self.primary_fin.level, 1)  # the first option, VA Cash-Out

    def test_a_type_the_title_does_not_support_is_refused(self):
        finding = self.file_as_fha()
        self.assertEqual(
            self.resolve_with(
                finding, title_check.USE_TITLE, choice="DSCR"
            ).status_code,
            400,
        )
        self.primary_fin.refresh_from_db()
        self.assertEqual(self.primary_fin.level, 3)

    def test_with_open_findings_the_panel_and_the_badge_both_show(self):
        response = self.page()
        self.assertContains(response, ">Data Validation</h2>")
        # The badge never goes away: it counts what is open and points at the panel.
        self.assertContains(response, 'id="dataValidation"')
        self.assertNotContains(response, "Agrees")
        self.assertContains(response, 'href="#titleCheckPanel"')

    def test_the_badge_shows_on_the_soft_pull_page_too(self):
        response = self.client.get(
            reverse("soft_pull_view", args=[self.primary.user_id])
        )
        self.assertContains(response, 'id="dataValidation"')
        self.assertContains(
            response,
            reverse("user_detail", args=[self.primary.user_id]) + "#titleCheckPanel",
        )

    def test_once_nothing_is_open_it_collapses_to_the_chip_listing_the_change(self):
        finding = self.open_findings()["original_loan_amount"]
        self.resolve(finding, title_check.USE_TITLE)
        response = self.page()
        self.assertNotContains(response, 'id="titleCheckPanel"')
        self.assertContains(response, 'id="dataValidation"')
        self.assertContains(response, "Agrees")
        self.assertContains(
            response, "Set to the title value, <strong>$250,000</strong>"
        )

    def test_a_kept_difference_reads_validated_not_agrees(self):
        PropertyRecord.objects.filter(user_id=self.primary.user_id).update(
            payload={
                "data": _data(
                    owners=("JAMES JOHNSON",),
                    loans=[
                        _loan(amount=250000, documentDate="2018-06-01T00:00:00.000Z")
                    ],
                    estimatedValue=400000,
                    estimatedMortgageBalance="300000",
                    lastSale={},
                    taxInfo={},
                )
            }
        )
        self.resolve(
            self.open_findings()["original_loan_amount"], title_check.KEEP_FILE
        )
        response = self.page()
        self.assertContains(response, "Validated")
        self.assertNotContains(response, "agrees with the title on every fact")

    def test_a_stale_fingerprint_is_refused(self):
        finding = self.open_findings()["original_loan_amount"]
        stale = title_check.Finding(**{**finding.__dict__, "file_display": "$1"})
        self.assertEqual(self.resolve(stale, title_check.USE_TITLE).status_code, 409)
        self.assertFalse(TitleCheckResolution.objects.exists())

    def test_an_action_the_finding_does_not_offer_is_refused(self):
        finding = self.open_findings()["original_loan_amount"]
        self.assertEqual(
            self.resolve(finding, title_check.ACKNOWLEDGE).status_code, 400
        )

    def test_no_title_record_says_so_and_locks_nothing(self):
        PropertyRecord.objects.all().delete()
        response = self.page()
        check = response.context["title_check"]
        self.assertEqual(check.status, "no_record")
        self.assertFalse(check.blocking)
        self.assertContains(response, 'id="dataValidation"')
        self.assertContains(response, "Not checked")

    def test_a_failing_check_never_breaks_the_page(self):
        with patch(
            "sales_app.views._title_check_for", side_effect=RuntimeError("boom")
        ):
            response = self.page()
        self.assertEqual(response.status_code, 200)
        # The panel says it couldn't run instead of vanishing.
        check = response.context["title_check"]
        self.assertEqual(check.status, "unusable")
        self.assertIn("couldn't run", check.summary)
        self.assertFalse(check.blocking)


class MatchBandTests(SimpleTestCase):
    """90%+ writes itself, 70-90% is a suggestion, under 70% a plain conflict."""

    def check(self, fs=None, record=None):
        return _keys(
            title_check.run_checks(CLIENT, fs or _file(), record or _record(), now=NOW)
        )

    def test_an_amount_within_ten_percent_applies_itself(self):
        finding = self.check(fs=_file(original_loan_amount=Decimal("290000")))[
            "original_loan_amount"
        ]
        self.assertAlmostEqual(finding.match, 290000 / 303000)
        self.assertTrue(finding.auto_apply)
        self.assertFalse(finding.suggested)
        self.assertEqual(finding.match_display, "95% match")

    def test_an_amount_between_seventy_and_ninety_is_a_suggestion(self):
        finding = self.check(fs=_file(original_loan_amount=Decimal("250000")))[
            "original_loan_amount"
        ]
        self.assertFalse(finding.auto_apply)
        self.assertTrue(finding.suggested)
        self.assertEqual(finding.match_display, "82% match")

    def test_under_seventy_is_a_plain_conflict(self):
        finding = self.check(fs=_file(original_loan_amount=Decimal("150000")))[
            "original_loan_amount"
        ]
        self.assertFalse(finding.auto_apply)
        self.assertFalse(finding.suggested)
        self.assertEqual(
            finding.actions, (title_check.USE_TITLE, title_check.KEEP_FILE)
        )

    def test_exactly_ninety_percent_applies_itself(self):
        finding = title_check.Finding(
            key="x",
            severity=title_check.WARNING,
            label="x",
            message="x",
            input_name="x",
            title_input="1",
            match=0.90,
        )
        self.assertTrue(finding.auto_apply)

    def test_just_under_ninety_never_reads_ninety(self):
        finding = title_check.Finding(
            key="x", severity=title_check.WARNING, label="x", message="x", match=0.8999
        )
        self.assertEqual(finding.match_display, "89% match")

    def test_dates_score_by_days_apart_over_a_year(self):
        # 44 days apart: 1 - 44/365 = 87.9%, a suggestion.
        finding = self.check(fs=_file(original_loan_date="20140115"))[
            "original_loan_date"
        ]
        self.assertEqual(finding.match_display, "87% match")
        self.assertTrue(finding.suggested)
        far = self.check(fs=_file(original_loan_date="20180601"))["original_loan_date"]
        self.assertEqual(far.match, 0.0)

    def test_a_rate_a_quarter_point_off_applies_itself(self):
        finding = self.check(record=_record(_data(loans=[_loan(interestRate=4.25)])))[
            "mortgage_current_rate"
        ]
        self.assertTrue(finding.auto_apply)

    def test_an_off_grid_deed_term_is_only_ever_a_suggestion(self):
        # 360 on file, 350 on the deed: 97%, but the deed is short by the
        # first-payment gap, so a rep decides.
        record = _record(_data(loans=[_loan(term="350")]))
        finding = self.check(record=record)["mortgage_term_length"]
        self.assertEqual(finding.match_display, "97% match")
        self.assertFalse(finding.auto_apply)
        self.assertTrue(finding.suggested)

    def test_a_standard_deed_term_close_to_the_file_applies_itself(self):
        record = _record(_data(loans=[_loan(term="360")]))
        finding = self.check(fs=_file(mortgage_term_length=348), record=record)[
            "mortgage_term_length"
        ]
        self.assertTrue(finding.auto_apply)

    def test_rows_without_a_figure_to_compare_are_never_scored(self):
        findings = self.check(
            fs=_file(
                level=3, original_loan_amount=None
            ),  # FHA file, VA title: an error
            record=_record(_data(owners=("SMITH FAMILY TRUST",))),
        )
        for key in ("ownership", "loan_type", "original_loan_amount"):
            self.assertIsNone(findings[key].match, key)
            self.assertFalse(findings[key].auto_apply, key)

    def test_a_new_loan_is_a_different_loan_not_a_match(self):
        record = _record(
            _data(loans=[_loan(amount=310000, documentDate="2025-11-25T00:00:00.000Z")])
        )
        self.assertIsNone(self.check(record=record)["new_loan"].match)

    def test_the_match_does_not_change_the_fingerprint(self):
        a = title_check.Finding(
            key="k",
            severity=title_check.WARNING,
            label="x",
            message="x",
            title_display="1",
            file_display="2",
            match=0.95,
        )
        b = title_check.Finding(
            key="k",
            severity=title_check.WARNING,
            label="x",
            message="x",
            title_display="1",
            file_display="2",
        )
        self.assertEqual(a.fingerprint, b.fingerprint)


class ToAutoApplyTests(SimpleTestCase):
    def finding(self, match=0.95, file_display="$290,000"):
        return title_check.Finding(
            key="original_loan_amount",
            severity=title_check.WARNING,
            label="x",
            message="x",
            title_display="$303,000",
            file_display=file_display,
            input_name="original_loan_amount",
            title_input="303000",
            match=match,
        )

    def resolution(self, finding, action, minutes=0):
        return SimpleNamespace(
            id=minutes,
            check_key=finding.key,
            fingerprint=finding.fingerprint,
            action=action,
            resolved_at=NOW + datetime.timedelta(minutes=minutes),
        )

    def test_an_unanswered_ninety_percent_match_is_applied(self):
        finding = self.finding()
        self.assertEqual(title_check.to_auto_apply([finding], []), [finding])

    def test_a_suggestion_is_never_applied(self):
        self.assertEqual(title_check.to_auto_apply([self.finding(match=0.8)], []), [])

    def test_a_rep_who_kept_the_file_is_never_overruled(self):
        finding = self.finding()
        kept = self.resolution(finding, title_check.KEEP_FILE)
        self.assertEqual(title_check.to_auto_apply([finding], [kept]), [])

    def test_a_new_difference_after_a_kept_one_is_applied(self):
        kept = self.resolution(
            self.finding(file_display="$280,000"), title_check.KEEP_FILE
        )
        finding = self.finding()
        self.assertEqual(title_check.to_auto_apply([finding], [kept]), [finding])

    def test_a_value_set_back_by_hand_is_not_rewritten_but_reopens(self):
        finding = self.finding()
        auto = self.resolution(finding, title_check.AUTO_APPLIED)
        self.assertEqual(title_check.to_auto_apply([finding], [auto]), [])
        open_, resolved = title_check.split_resolved([finding], [auto])
        self.assertEqual((open_, resolved), ([finding], []))

    def test_an_automatic_write_is_listed_as_applied(self):
        auto = SimpleNamespace(
            id=1,
            check_key="original_loan_amount",
            action=title_check.AUTO_APPLIED,
            fingerprint="x",
            resolved_at=NOW,
        )
        applied = title_check.applied_title_values([], [auto])
        self.assertEqual([label for label, _ in applied], ["Original loan amount"])


class PersonalRecordsAgeTests(SimpleTestCase):
    def person(self, age=57, first="James", last="Johnson"):
        return {
            "name": {"firstName": first, "middleName": "R", "lastName": last},
            "age": age,
        }

    def test_the_birth_date_is_this_month_in_the_year_that_makes_the_age(self):
        stored = personal_records_age.birth_date_for_age(
            57, datetime.date(2026, 10, 21)
        )
        self.assertEqual(stored, "196910")
        self.assertEqual(personal_records_age.display(stored), "10/1969")

    def test_the_filled_date_reads_back_as_exactly_that_age(self):
        from sales_app.views import calculate_age_from_birth_date

        stored = personal_records_age.birth_date_for_age(57)
        self.assertEqual(calculate_age_from_birth_date(stored), 57)

    def test_the_age_is_read_for_the_client(self):
        self.assertEqual(
            personal_records_age.age_from_person(self.person(), "JAMES", "JOHNSON"), 57
        )
        self.assertEqual(
            personal_records_age.age_from_person(
                self.person(age="62"), "JAMES", "JOHNSON"
            ),
            62,
        )

    def test_someone_else_at_the_address_is_not_the_client(self):
        self.assertIsNone(
            personal_records_age.age_from_person(
                self.person(first="Rebecca"), "JAMES", "JOHNSON"
            )
        )

    def test_an_impossible_or_missing_age_is_ignored(self):
        for age in (None, "", "n/a", 4, 140):
            self.assertIsNone(
                personal_records_age.age_from_person(
                    self.person(age=age), "JAMES", "JOHNSON"
                ),
                age,
            )
        self.assertIsNone(
            personal_records_age.age_from_person(None, "JAMES", "JOHNSON")
        )


_REAL_CONFIG = __import__("sales_app.views", fromlist=["config"]).config


def _config_with_enrich(key, *args, **kwargs):
    if key == "ENRICH_API_URL":
        return "https://enrich.example.test"
    return _REAL_CONFIG(key, *args, **kwargs)


@override_settings(
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
)
class AutoValidateTests(AddSpouseBase):
    """Opening the client page: 90%+ title matches and a missing birth date.

    The title records a $250,000 VA loan signed 06/01/2018 (the same record
    ClientPageTitleCheckTests uses); the file's amount is set per test.
    """

    PERSON = {
        "person": {"name": {"firstName": "James", "lastName": "Johnson"}, "age": 57}
    }

    def setUp(self):
        super().setUp()
        PropertyRecord.objects.create(
            user_id=self.primary.user_id,
            address_used="14 COPPER LOOP, SANFORD NC 27332",
            outcome=PropertyRecord.Outcome.HIT,
            payload={
                "data": _data(
                    owners=("JAMES JOHNSON",),
                    loans=[
                        _loan(amount=250000, documentDate="2018-06-01T00:00:00.000Z")
                    ],
                    estimatedValue=400000,
                    estimatedMortgageBalance="300000",
                    lastSale={},
                    taxInfo={},
                )
            },
            name_confirmed=True,
            fetched_at=timezone.now(),
        )
        # A birth date on file, so only the age tests look anything up.
        Users.objects.filter(pk=self.primary.pk).update(birth_date="196805")
        from django.core.cache import cache

        cache.clear()

    def set_amount(self, amount):
        post_save.disconnect(
            financial_status_refresh_cached_savings, sender=FinancialStatus
        )
        try:
            FinancialStatus.objects.filter(pk=self.primary_fin.pk).update(
                original_loan_amount=amount
            )
        finally:
            post_save.connect(
                financial_status_refresh_cached_savings, sender=FinancialStatus
            )

    def page(self):
        post_save.disconnect(
            financial_status_refresh_cached_savings, sender=FinancialStatus
        )
        try:
            return self.client.get(reverse("user_detail", args=[self.primary.user_id]))
        finally:
            post_save.connect(
                financial_status_refresh_cached_savings, sender=FinancialStatus
            )

    def amount_on_file(self):
        self.primary_fin.refresh_from_db()
        return self.primary_fin.original_loan_amount

    def test_a_ninety_percent_match_is_written_on_open(self):
        self.set_amount(Decimal("240000"))  # 96%
        response = self.page()
        self.assertEqual(self.amount_on_file(), Decimal("250000"))
        row = TitleCheckResolution.objects.get(check_key="original_loan_amount")
        self.assertEqual(
            (row.action, row.resolved_by), ("auto_applied", "Data Validation (auto)")
        )
        self.assertEqual(row.note, "96% match with the title")
        # Written before the page was built, so this open already agrees.
        self.assertNotIn(
            "original_loan_amount", _keys(response.context["title_check"].open)
        )
        self.assertContains(
            response,
            "Updated automatically to <strong>$250,000</strong> (was $240,000)",
        )

    def test_it_is_written_once(self):
        self.set_amount(Decimal("240000"))
        self.page()
        self.page()
        self.assertEqual(
            TitleCheckResolution.objects.filter(
                check_key="original_loan_amount"
            ).count(),
            1,
        )

    def test_a_suggestion_waits_for_approval(self):
        self.set_amount(Decimal("200000"))  # 80%
        response = self.page()
        self.assertEqual(self.amount_on_file(), Decimal("200000"))
        finding = _keys(response.context["title_check"].open)["original_loan_amount"]
        self.assertTrue(finding.suggested)
        self.assertContains(response, ">Approve</button>")
        self.assertContains(response, "80% match")
        self.assertFalse(TitleCheckResolution.objects.exists())

    def test_a_kept_file_value_is_not_overwritten(self):
        self.set_amount(Decimal("240000"))
        kept = title_check.Finding(
            key="original_loan_amount",
            severity=title_check.WARNING,
            label="x",
            message="x",
            title_display="$250,000",
            file_display="$240,000",
        )
        TitleCheckResolution.objects.create(
            user_id=self.primary.user_id,
            check_key=kept.key,
            fingerprint=kept.fingerprint,
            action="keep_file",
            resolved_by="rep",
        )
        self.page()
        self.assertEqual(self.amount_on_file(), Decimal("240000"))

    def test_a_value_set_back_by_hand_reopens_for_a_rep(self):
        self.set_amount(Decimal("240000"))
        self.page()
        self.set_amount(Decimal("240000"))  # a rep puts the file's figure back
        response = self.page()
        self.assertEqual(self.amount_on_file(), Decimal("240000"))
        self.assertIn(
            "original_loan_amount", _keys(response.context["title_check"].open)
        )

    def test_a_missing_birth_date_is_filled_from_personal_records(self):
        Users.objects.filter(pk=self.primary.pk).update(birth_date=None)
        with patch("sales_app.views.config", side_effect=_config_with_enrich), patch(
            "sales_app.views.fetch_enriched_data_api", return_value=self.PERSON
        ) as fetch:
            response = self.page()
            self.page()
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(fetch.call_args.kwargs["max_retries"], 1)
        today = datetime.date.today()
        expected = f"{today.year - 57}{today.month:02d}"
        self.assertEqual(Users.objects.get(pk=self.primary.pk).birth_date, expected)
        edit = ClientFieldEdit.objects.get(
            user_id=self.primary.user_id, field_key="birth_date"
        )
        self.assertEqual(
            (edit.screen, edit.note), ("data_validation", "Age 57 on Personal Records")
        )
        self.assertEqual(response.context["user_age"], 57)
        self.assertContains(response, "Age 57 on Personal Records")

    def test_a_miss_is_not_looked_up_again(self):
        Users.objects.filter(pk=self.primary.pk).update(birth_date=None)
        stranger = {
            "person": {
                "name": {"firstName": "Rebecca", "lastName": "Johnson"},
                "age": 30,
            }
        }
        with patch("sales_app.views.config", side_effect=_config_with_enrich), patch(
            "sales_app.views.fetch_enriched_data_api", return_value=stranger
        ) as fetch:
            self.page()
            self.page()
        self.assertEqual(fetch.call_count, 1)
        self.assertIsNone(Users.objects.get(pk=self.primary.pk).birth_date)

    def test_a_birth_date_on_file_is_never_looked_up(self):
        with patch("sales_app.views.config", side_effect=_config_with_enrich), patch(
            "sales_app.views.fetch_enriched_data_api"
        ) as fetch:
            self.page()
        fetch.assert_not_called()

    def test_a_failing_lookup_never_breaks_the_page(self):
        Users.objects.filter(pk=self.primary.pk).update(birth_date=None)
        with patch("sales_app.views.config", side_effect=_config_with_enrich), patch(
            "sales_app.views.fetch_enriched_data_api", side_effect=RuntimeError("down")
        ):
            response = self.page()
        self.assertEqual(response.status_code, 200)
