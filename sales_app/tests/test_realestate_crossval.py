"""Real-estate cross-validation: credit file vs title vs Pre-Fi.

* ThreeWayTests / PairLiensTests -- realestate_crossval, pure.
* TitleCheckPrefiTests -- each title check with Pre-Fi as the third source:
  all agree, title outlier, Pre-Fi outlier, credit outlier, source missing.
* UsePrefiEndpointTests -- "Use Pre-Fi" writes Pre-Fi's value, via the ORM.
* OtherPropertyTitleTests -- the other-property fetch (budget, cooldown,
  storage, ledger) and its cross-check. The vendor is mocked: no test here
  calls RealEstateAPI or Pre-Fi.
"""

import datetime
import json
import operator
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.db.models.signals import post_save
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from sales_app import other_property_title as opt
from sales_app import realestate_crossval as rx
from sales_app import title_check
from sales_app.models import (
    ApiCallLedger,
    FinancialStatus,
    PropertyEntry,
    PropertyLien,
    PropertyRecord,
    SoftPullEntry,
    TitleCheckResolution,
)
from sales_app.signals import financial_status_refresh_cached_savings
from sales_app.tests.test_add_spouse_356 import AddSpouseBase
from sales_app.tests.test_title_check import (
    CLIENT,
    NOW,
    _data,
    _file,
    _keys,
    _loan,
    _record,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _prefi(
    value=454000, owners="Cortenia Just Bourgeois / Garland Bourgeois", loans=None
):
    """The primary Pre-Fi property, agreeing with _data()/_file() everywhere."""
    if loans is None:
        loans = [
            {
                "RecordingDate": "2013-12-05",
                "LenderName": "Navy Federal Credit Union",
                "Amount": 303000,
                "EstimatedBalance": 220000,
                "Rate": 0.04,
            }
        ]
    return SimpleNamespace(
        estimated_value=Decimal(value) if value else None,
        owner_names=owners,
        raw_payload={"OpenLoans": loans},
    )


class ThreeWayTests(SimpleTestCase):
    close = staticmethod(rx.pct_close(Decimal("0.15")))

    def agree(self, f, t, p):
        return rx.three_way(Decimal(f), Decimal(t), Decimal(p), self.close)

    def test_all_agree(self):
        result = self.agree(100, 105, 110)
        self.assertTrue(result.all_agree)
        self.assertEqual(result.evidence, "3 of 3 agree")

    def test_title_outlier(self):
        result = self.agree(100, 200, 102)
        self.assertEqual(result.outlier, rx.TITLE)
        self.assertIn("2 of 3 agree (credit file and Pre-Fi)", result.evidence)

    def test_prefi_outlier(self):
        self.assertEqual(self.agree(100, 102, 200).outlier, rx.PREFI)

    def test_credit_outlier(self):
        self.assertEqual(self.agree(200, 100, 102).outlier, rx.FILE)

    def test_none_agree(self):
        result = self.agree(100, 200, 400)
        self.assertEqual((result.agree, result.outlier), ((), None))

    def test_a_missing_source_is_no_three_way(self):
        self.assertIsNone(rx.three_way(Decimal(1), None, Decimal(1), operator.eq))

    def test_the_middle_value_is_not_an_outlier(self):
        result = self.agree(100, 114, 128)
        self.assertEqual((result.agree, result.outlier), ((rx.TITLE,), None))


class PairLiensTests(SimpleTestCase):
    def test_one_loan_seen_by_all_three_is_one_lien(self):
        groups = rx.pair_liens(
            [_loan(recordingDate="2013-12-05")],
            [{"Amount": 303000, "EstimatedBalance": 220000, "LenderName": "Navy Fed"}],
            [{"balance": Decimal("218070"), "lender": "NAVY FCU", "role": rx.FIRST}],
        )
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0].sources, (rx.FILE, rx.TITLE, rx.PREFI))
        self.assertEqual(rx.lien_counts(groups), (1, 1, 1))

    def test_unrelated_liens_stay_separate(self):
        groups = rx.pair_liens(
            [_loan()],
            [
                {
                    "Amount": 90000,
                    "RecordingDate": "2022-01-01",
                    "EstimatedBalance": 80000,
                }
            ],
            [],
        )
        self.assertEqual(len(groups), 2)
        self.assertEqual(rx.lien_counts(groups), (0, 1, 1))

    def test_a_credit_trade_of_another_lender_is_not_the_open_loan(self):
        loan = {"EstimatedBalance": 220000, "LenderName": "Wells Fargo"}
        trade = {"balance": Decimal("221000"), "lender": "CHASE"}
        self.assertFalse(rx.credit_is_prefi(trade, loan))
        self.assertTrue(rx.credit_is_prefi(dict(trade, lender="WELLS FARGO HM"), loan))


class TitleCheckPrefiTests(SimpleTestCase):
    def check(self, fs=None, record=None, prefi=None):
        return _keys(
            title_check.run_checks(
                CLIENT, fs or _file(), record or _record(), now=NOW, prefi=prefi
            )
        )

    # --- all agree -----------------------------------------------------------

    def test_three_sources_that_agree_add_nothing(self):
        self.assertEqual(self.check(prefi=_prefi()), {})

    def test_no_prefi_is_the_old_check(self):
        self.assertEqual(self.check(prefi=None), self.check())

    # --- home value ------------------------------------------------------------

    def test_value_credit_outlier_offers_use_prefi(self):
        finding = self.check(
            fs=_file(home_market_value=Decimal("300000")), prefi=_prefi(value=455000)
        )["home_market_value"]
        self.assertEqual(finding.prefi_display, "$455,000")
        self.assertIn("2 of 3 agree (title and Pre-Fi)", finding.evidence)
        self.assertEqual(
            finding.actions,
            (title_check.USE_TITLE, title_check.USE_PREFI, title_check.KEEP_FILE),
        )
        self.assertEqual(finding.prefi_input, "455000")

    def test_value_title_outlier_is_not_suggested(self):
        record = _record(_data(estimatedValue=330000))
        plain = self.check(fs=_file(home_market_value=Decimal("390000")), record=record)
        self.assertTrue(plain["home_market_value"].suggested)
        finding = self.check(
            fs=_file(home_market_value=Decimal("390000")),
            record=record,
            prefi=_prefi(value=395000),
        )["home_market_value"]
        self.assertIn("the title differs", finding.evidence)
        self.assertFalse(finding.suggested)
        self.assertFalse(finding.auto_apply)
        self.assertNotIn(title_check.USE_PREFI, finding.actions)
        # Same values compared: an earlier answer still silences it.
        self.assertEqual(finding.fingerprint, plain["home_market_value"].fingerprint)

    def test_value_prefi_outlier_is_a_note(self):
        finding = self.check(prefi=_prefi(value=900000))["prefi_home_market_value"]
        self.assertEqual(finding.severity, title_check.INFO)
        self.assertEqual(finding.actions, (title_check.ACKNOWLEDGE,))
        self.assertIn("the Pre-Fi differs", finding.evidence)

    def test_value_missing_on_prefi_changes_nothing(self):
        self.assertEqual(self.check(prefi=_prefi(value=None)), {})

    # --- loan amount, date, rate, balance -------------------------------------

    def test_amount_credit_outlier(self):
        finding = self.check(
            fs=_file(original_loan_amount=Decimal("250000")), prefi=_prefi()
        )["original_loan_amount"]
        self.assertEqual(finding.prefi_display, "$303,000")
        self.assertIn(title_check.USE_PREFI, finding.actions)

    def test_amount_title_outlier(self):
        record = _record(_data(loans=[_loan(amount=250000)]))
        loans = [
            {
                "RecordingDate": "2013-12-05",
                "Amount": 303000,
                "EstimatedBalance": 220000,
            }
        ]
        finding = self.check(record=record, prefi=_prefi(loans=loans))[
            "original_loan_amount"
        ]
        self.assertEqual(finding.match, None)
        self.assertIn("the title differs", finding.evidence)

    def test_amount_prefi_outlier(self):
        loans = [
            {
                "RecordingDate": "2013-12-05",
                "Amount": 350000,
                "EstimatedBalance": 220000,
            }
        ]
        finding = self.check(prefi=_prefi(loans=loans))["prefi_original_loan_amount"]
        self.assertEqual(finding.prefi_display, "$350,000")

    def test_date_credit_outlier_is_never_written_from_prefi(self):
        finding = self.check(fs=_file(original_loan_date="20150101"), prefi=_prefi())[
            "original_loan_date"
        ]
        self.assertIn("2 of 3 agree (title and Pre-Fi)", finding.evidence)
        self.assertNotIn(title_check.USE_PREFI, finding.actions)

    def test_new_loan_seen_by_prefi_too(self):
        record = _record(
            _data(loans=[_loan(amount=400000, documentDate="2021-03-01T00:00:00.000Z")])
        )
        loans = [
            {
                "RecordingDate": "2021-03-08",
                "Amount": 400000,
                "EstimatedBalance": 380000,
            }
        ]
        finding = self.check(record=record, prefi=_prefi(loans=loans))["new_loan"]
        self.assertIn("2 of 3 agree (title and Pre-Fi)", finding.evidence)

    def test_rate_title_outlier(self):
        record = _record(_data(loans=[_loan(interestRate=5.5)]))
        finding = self.check(record=record, prefi=_prefi())["mortgage_current_rate"]
        self.assertEqual(finding.prefi_display, "4%")
        self.assertIn("the title differs", finding.evidence)

    def test_balance_credit_outlier(self):
        finding = self.check(
            fs=_file(mortgage_highest_balance=Decimal("150000")), prefi=_prefi()
        )["mortgage_balance"]
        self.assertIn("2 of 3 agree (title and Pre-Fi)", finding.evidence)

    def test_no_pinned_title_loan_skips_the_loan_rows(self):
        record = _record(_data(loans=[_loan(position="Second")]))
        found = self.check(
            fs=_file(original_loan_amount=Decimal("250000")),
            record=record,
            prefi=_prefi(),
        )
        self.assertNotIn("original_loan_amount", found)
        self.assertNotIn("prefi_original_loan_amount", found)

    # --- lender ----------------------------------------------------------------

    def test_title_and_prefi_naming_different_lenders_is_a_note(self):
        loans = [dict(_prefi().raw_payload["OpenLoans"][0], LenderName="Quicken Loans")]
        finding = self.check(
            fs=_file(lender="NAVY FEDERAL"), prefi=_prefi(loans=loans)
        )["prefi_lender"]
        self.assertIn("the Pre-Fi differs", finding.evidence)

    def test_a_servicer_on_the_bureau_alone_is_not_flagged(self):
        found = self.check(fs=_file(lender="MR COOPER"), prefi=_prefi())
        self.assertNotIn("prefi_lender", found)

    # --- owner names -------------------------------------------------------------

    def test_ownership_error_says_prefi_names_the_client(self):
        record = _record(_data(owners=("SMITH FAMILY TRUST",)))
        finding = self.check(record=record, prefi=_prefi())["ownership"]
        self.assertEqual(finding.severity, title_check.ERROR)
        self.assertIn("the title differs", finding.evidence)

    def test_prefi_not_naming_the_client_is_a_note(self):
        finding = self.check(prefi=_prefi(owners="ACME HOLDINGS LLC"))[
            "prefi_ownership"
        ]
        self.assertEqual(finding.severity, title_check.INFO)

    # --- open-lien count -----------------------------------------------------------

    def test_open_liens_are_counted_once_each(self):
        heloc = {
            "RecordingDate": "2020-02-02",
            "Amount": 50000,
            "EstimatedBalance": 30000,
            "LoanType": "HELOC",
        }
        loans = _prefi().raw_payload["OpenLoans"] + [heloc]
        finding = self.check(prefi=_prefi(loans=loans))["prefi_open_liens"]
        self.assertEqual(
            (finding.file_display, finding.title_display, finding.prefi_display),
            ("1 open", "1 open", "2 open"),
        )
        self.assertIn("2 lien(s)", finding.message)
        self.assertIn("the Pre-Fi differs", finding.evidence)


class UsePrefiEndpointTests(AddSpouseBase):
    def setUp(self):
        super().setUp()
        PropertyRecord.objects.create(
            user_id=self.primary.user_id,
            address_used="14 COPPER LOOP, SANFORD NC 27332",
            outcome=PropertyRecord.Outcome.HIT,
            payload={
                "data": _data(
                    owners=("JAMES JOHNSON",),
                    loans=[],
                    estimatedValue=300000,
                    lastSale={},
                    taxInfo={},
                )
            },
            name_confirmed=True,
            fetched_at=timezone.now(),
        )
        PropertyEntry.objects.create(
            user_id=self.primary.user_id,
            address="14 COPPER LOOP\nSANFORD, NC 27332",
            address_normalized="14 COPPER LOOP SANFORD NC 27332",
            estimated_value=Decimal("305000"),
            is_primary=True,
            raw_payload={"OpenLoans": []},
        )

    def test_use_prefi_writes_prefis_value(self):
        page = self.client.get(reverse("user_detail", args=[self.primary.user_id]))
        finding = _keys(page.context["title_check"].open)["home_market_value"]
        self.assertContains(page, 'data-action="use_prefi"')
        post_save.disconnect(
            financial_status_refresh_cached_savings, sender=FinancialStatus
        )
        try:
            response = self.client.post(
                reverse("resolve_title_check", args=[self.primary.user_id]),
                {
                    "check_key": finding.key,
                    "fingerprint": finding.fingerprint,
                    "action": title_check.USE_PREFI,
                },
            )
        finally:
            post_save.connect(
                financial_status_refresh_cached_savings, sender=FinancialStatus
            )
        self.assertTrue(response.json()["success"], response.json())
        self.primary_fin.refresh_from_db()
        self.assertEqual(self.primary_fin.home_market_value, Decimal("305000"))
        row = TitleCheckResolution.objects.get(
            user_id=self.primary.user_id, action="use_prefi"
        )
        self.assertEqual(row.title_value, "$305,000")


HIT = json.loads((FIXTURES / "property_detail_hit.json").read_text())


class OtherPropertyTitleTests(TestCase):
    USER_ID = 88001

    def setUp(self):
        self.user = SimpleNamespace(
            user_id=self.USER_ID, first_name="JAMES", last_name="JOHNSON"
        )
        PropertyRecord.objects.create(
            user_id=self.USER_ID,
            address_used="14 COPPER LOOP, SANFORD NC 27332",
            outcome=PropertyRecord.Outcome.HIT,
            payload={"data": _data()},
        )
        self.home = PropertyEntry.objects.create(
            user_id=self.USER_ID,
            address="14 Copper Loop\nSanford, NC 27332",
            address_normalized="14 COPPER LOOP SANFORD NC 27332",
            is_primary=True,
            raw_payload={
                "OpenLoans": [
                    {"EstimatedBalance": 300000, "LenderName": "Navy Federal"}
                ]
            },
        )
        self.rental = PropertyEntry.objects.create(
            user_id=self.USER_ID,
            address="9 Elm St\nRaleigh, NC 27601",
            address_normalized="9 ELM ST RALEIGH NC 27601",
            raw_payload={
                "OpenLoans": [
                    {
                        "RecordingDate": "2019-04-02",
                        "LenderName": "Wells Fargo Bank",
                        "Amount": 200000,
                        "EstimatedBalance": 160000,
                    }
                ]
            },
        )

    def payload(self):
        data = dict(HIT["data"], mortgageHistory=[])
        data["currentMortgages"] = [
            {
                "position": "First",
                "loanTypeCode": "CNV",
                "lenderName": "WELLS FARGO BANK NA",
                "amount": 200000,
                "recordingDate": "2019-04-02",
            }
        ]
        return dict(HIT, data=data)

    def fetch(self, budget=100, payload=None):
        with patch(
            "sales_app.other_property_title.remaining_for_live", return_value=budget
        ), patch(
            "sales_app.views.fetch_property_detail_api",
            return_value=payload or self.payload(),
        ) as call:
            record = opt.fetch_other_property_title(self.user, self.rental)
        return record, call

    def test_split_address(self):
        self.assertEqual(
            opt.split_address("9 Elm St\nRaleigh, NC 27601"),
            ("9 Elm St", "Raleigh", "NC", "27601"),
        )
        self.assertEqual(
            opt.split_address("9 Elm St, Raleigh, NC 27601-1234"),
            ("9 Elm St", "Raleigh", "NC", "27601"),
        )
        self.assertIsNone(opt.split_address("somewhere"))

    def test_fetch_stores_a_record_linked_to_the_property(self):
        record, call = self.fetch()
        self.assertEqual(call.call_count, 1)
        target = call.call_args.args[0]
        self.assertEqual(
            (target.address, target.city, target.zip_code),
            ("9 Elm St", "Raleigh", "27601"),
        )
        self.assertEqual(
            call.call_args.kwargs["caller"], ApiCallLedger.Caller.OTHER_PROPERTY
        )
        self.assertEqual(record.property_entry_id, self.rental.pk)
        self.assertEqual(record.user_id, self.USER_ID)
        self.assertEqual(PropertyLien.objects.filter(record=record).count(), 1)
        # The subject lookup still sees only the subject's record.
        self.assertEqual(PropertyRecord.objects.filter(user_id=self.USER_ID).count(), 1)
        self.assertEqual(
            PropertyRecord.all_records.filter(user_id=self.USER_ID).count(), 2
        )

    def test_budget_spent_means_no_call(self):
        record, call = self.fetch(budget=0)
        self.assertIsNone(record)
        call.assert_not_called()

    def test_cooldown_means_no_second_call(self):
        self.fetch()
        _, call = self.fetch()
        call.assert_not_called()

    def test_the_primary_property_is_never_fetched_here(self):
        with patch("sales_app.views.fetch_property_detail_api") as call:
            opt.fetch_other_property_title(self.user, self.home)
        call.assert_not_called()

    def test_an_error_does_not_overwrite_an_answer(self):
        record, _ = self.fetch()
        PropertyRecord.all_records.filter(pk=record.pk).update(
            fetched_at=timezone.now() - datetime.timedelta(days=400)
        )
        with patch(
            "sales_app.other_property_title.remaining_for_live", return_value=5
        ), patch("sales_app.views.fetch_property_detail_api", return_value=None):
            again = opt.fetch_other_property_title(self.user, self.rental)
        self.assertEqual(again.outcome, PropertyRecord.Outcome.ERROR)
        self.assertIsNotNone(again.payload)
        self.assertEqual(PropertyLien.objects.filter(record=again).count(), 1)

    def test_the_ledger_records_the_call_as_other_property(self):
        from sales_app.tests.test_api_call_ledger import DWELLING_PAYLOAD, FakeResponse

        with patch(
            "sales_app.other_property_title.remaining_for_live", return_value=5
        ), patch("sales_app.views.config", return_value="test-key"), patch(
            "sales_app.views.requests.post", return_value=FakeResponse(DWELLING_PAYLOAD)
        ):
            opt.fetch_other_property_title(self.user, self.rental)
        row = ApiCallLedger.objects.get()
        self.assertEqual((row.caller, row.user_id), ("other_property", self.USER_ID))

    def test_cross_check_pairs_title_prefi_and_the_assigned_trade(self):
        self.fetch()
        for balance, lender in (
            (Decimal("301000"), "NAVY FCU"),
            (Decimal("158000"), "WELLS FARGO HM"),
        ):
            SoftPullEntry.objects.create(
                user_id=self.USER_ID,
                category="mortgage",
                balance_amount=balance,
                lender=lender,
            )
        check = opt.cross_check_other_properties(self.USER_ID)[self.rental.pk]
        self.assertEqual(len(check.groups), 1)  # one lien, not three
        self.assertTrue(check.count.all_agree)
        self.assertEqual(check.notes, [])
        self.assertIn("3 of 3 agree", check.summary)

    def test_cross_check_flags_a_lien_only_the_title_has(self):
        payload = self.payload()
        payload["data"]["currentMortgages"].append(
            {
                "position": "Second",
                "loanTypeCode": "LOC",
                "lenderName": "PNC",
                "amount": 40000,
                "recordingDate": "2023-05-01",
            }
        )
        self.fetch(payload=payload)
        check = opt.cross_check_other_properties(self.USER_ID)[self.rental.pk]
        self.assertEqual(rx.lien_counts(check.groups), (0, 2, 1))
        self.assertIsNone(check.count.outlier)

    def test_no_title_yet_says_so(self):
        check = opt.cross_check_other_properties(self.USER_ID)[self.rental.pk]
        self.assertFalse(check.has_title)
        self.assertEqual(check.summary, "no title on file")

    def test_a_prefi_mapped_soft_pull_row_is_not_credit(self):
        SoftPullEntry.objects.create(
            user_id=self.USER_ID,
            category="mortgage",
            balance_amount=Decimal("160000"),
            lender="Wells Fargo Bank",
            source="prefi_property",
        )
        self.assertEqual(opt.credit_trades(self.USER_ID), [])

    def test_deleting_the_property_deletes_its_title(self):
        record, _ = self.fetch()
        self.rental.delete()
        self.assertFalse(PropertyRecord.all_records.filter(pk=record.pk).exists())


class PullTitlesViewTests(AddSpouseBase):
    def test_the_rep_action_pulls_each_other_property_once(self):
        PropertyEntry.objects.create(
            user_id=self.primary.user_id,
            address="9 Elm St\nRaleigh, NC 27601",
            address_normalized="9 ELM ST RALEIGH NC 27601",
            raw_payload={"OpenLoans": []},
        )
        with patch("sales_app.views.remaining_for_live", return_value=10), patch(
            "sales_app.other_property_title.remaining_for_live", return_value=10
        ), patch("sales_app.views.fetch_property_detail_api", return_value=HIT) as call:
            response = self.client.post(
                reverse("pull_other_property_titles", args=[self.primary.user_id])
            )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(call.call_count, 1)
        self.assertTrue(
            PropertyRecord.all_records.filter(
                property_entry__user_id=self.primary.user_id
            ).exists()
        )

    def test_get_is_refused(self):
        response = self.client.get(
            reverse("pull_other_property_titles", args=[self.primary.user_id])
        )
        self.assertEqual(response.status_code, 405)
