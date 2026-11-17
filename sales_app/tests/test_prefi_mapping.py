"""Tests for mapping a Pre-Fi response onto soft-pull rows.

SimpleTestCase: pure dict-in/dict-out, no models, no database. See the note
in test_prefi_client.py for why that matters in this checkout.
"""

import json
from pathlib import Path

from django.test import SimpleTestCase

from sales_app.utils.prefi.mapping import (
    extract_fico,
    extract_score_range,
    to_soft_pull_rows,
    tradelines_to_rows,
)
from sales_app.utils.prefi.report import parse_tradelines

FIXTURE = Path(__file__).parent / "fixtures" / "prefi_sample_response.json"
VIABILITY = Path(__file__).parent / "fixtures" / "prefi_viability_sample.txt"


class TestPreFiMapping(SimpleTestCase):
    def setUp(self):
        self.data = json.loads(FIXTURE.read_text())

    def test_open_loan_becomes_a_mortgage_row(self):
        rows = to_soft_pull_rows(self.data, user_id=42)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["account_name"], "Lender Name LLC")
        self.assertEqual(row["balance_amount"], 402199)
        self.assertEqual(row["payment_amount"], 2018.63)
        self.assertEqual(row["category"], "mortgage")
        self.assertTrue(row["flag_for_including"])

    def test_row_keys_match_this_repos_save_path_contract(self):
        """Guards the keys save_soft_pull_entry actually consumes.

        views.py:5559 builds SoftPullEntryForm from category/balance_amount/
        payment_amount and reads entry_data['account_name'] into the model's
        `lender` field, then reads flag_for_including. If a key is renamed,
        rows import as blank or are silently dropped by form validation.
        """
        row = to_soft_pull_rows(self.data, user_id=42)[0]
        required = {
            "account_name",
            "balance_amount",
            "payment_amount",
            "category",
            "flag_for_including",
        }
        self.assertTrue(required.issubset(row.keys()))

    def test_category_is_a_valid_soft_pull_entry_choice(self):
        """A category outside Category.choices fails form validation silently.

        save_soft_pull_entry does `if form.is_valid()` with no else branch, so
        a bad category means the row vanishes with no error shown to the rep.
        """
        from sales_app.models import SoftPullEntry

        valid = {c.value for c in SoftPullEntry.Category}
        for row in to_soft_pull_rows(self.data, user_id=42):
            self.assertIn(row["category"], valid)

    def test_client_token_is_prefixed_and_stable(self):
        first = to_soft_pull_rows(self.data, user_id=42)[0]["client_token"]
        second = to_soft_pull_rows(self.data, user_id=42)[0]["client_token"]
        self.assertTrue(first.startswith("prefi_"))
        self.assertLessEqual(len(first), 64)
        self.assertEqual(first, second)

    def test_client_token_differs_per_user(self):
        a = to_soft_pull_rows(self.data, user_id=42)[0]["client_token"]
        b = to_soft_pull_rows(self.data, user_id=43)[0]["client_token"]
        self.assertNotEqual(a, b)

    def test_token_ignores_balance_so_a_refresh_upserts(self):
        before = to_soft_pull_rows(self.data, user_id=42)[0]["client_token"]
        self.data["Properties"][0]["OpenLoans"][0]["EstimatedBalance"] = 390000
        after = to_soft_pull_rows(self.data, user_id=42)[0]["client_token"]
        self.assertEqual(before, after)

    def test_heloc_loan_type_maps_to_heloc(self):
        self.data["Properties"][0]["OpenLoans"][0][
            "LoanType"
        ] = "Home Equity Line Of Credit"
        rows = to_soft_pull_rows(self.data, user_id=42)
        self.assertEqual(rows[0]["category"], "heloc")

    def test_zero_balance_loan_is_imported_but_unchecked(self):
        self.data["Properties"][0]["OpenLoans"][0]["EstimatedBalance"] = 0
        rows = to_soft_pull_rows(self.data, user_id=42)
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]["flag_for_including"])

    def test_missing_properties_returns_no_rows_not_an_error(self):
        self.assertEqual(to_soft_pull_rows({"Status": "Success"}, user_id=42), [])

    def test_extract_fico_reads_the_highest_offer_score(self):
        self.data["Offers"].append({"Score": "810"})
        self.assertEqual(extract_fico(self.data), 810)

    def test_extract_fico_tolerates_missing_or_junk_scores(self):
        self.assertIsNone(extract_fico({"Offers": [{"Score": ""}]}))
        self.assertIsNone(extract_fico({}))


class TestExtractFico(SimpleTestCase):
    def test_range_score_yields_low_end(self):
        """Production returns a RANGE. Low end because understating a
        qualifying score is the safe direction to be wrong in."""
        data = {"Offers": [{"Score": "680-700"}]}
        self.assertEqual(extract_fico(data), 680)

    def test_single_value_score_still_works(self):
        data = {"Offers": [{"Score": "800"}]}
        self.assertEqual(extract_fico(data), 800)

    def test_highest_low_end_wins_across_offers(self):
        data = {"Offers": [{"Score": "620-640"}, {"Score": "680-700"}]}
        self.assertEqual(extract_fico(data), 680)

    def test_garbage_score_is_ignored(self):
        data = {"Offers": [{"Score": "N/A"}, {"Score": ""}, {}]}
        self.assertIsNone(extract_fico(data))

    def test_no_offers_yields_none(self):
        self.assertIsNone(extract_fico({}))

    def test_score_range_returns_vendor_string_verbatim(self):
        data = {"Offers": [{"Score": "680-700"}]}
        self.assertEqual(extract_score_range(data), "680-700")

    def test_score_range_none_when_absent(self):
        self.assertIsNone(extract_score_range({}))


class TestTradelineTaxonomy(SimpleTestCase):
    def setUp(self):
        tradelines = parse_tradelines(VIABILITY.read_text(encoding="utf-8"))
        self.rows = tradelines_to_rows(tradelines, user_id=42)
        self.by_lender = {r["account_name"]: r for r in self.rows}

    def test_credit_card_is_revolving(self):
        row = self.by_lender["EXAMPLE CARD SERVICES"]
        self.assertEqual(row["category"], "revolving")
        self.assertEqual(row["subcategory"], "credit_card")

    def test_auto_loan_keeps_its_own_category(self):
        """Not 'installment' -- views.py:5295 buckets auto separately."""
        row = self.by_lender["EXAMPLE AUTO FINANCE"]
        self.assertEqual(row["category"], "auto_loan")
        self.assertEqual(row["subcategory"], "auto")

    def test_student_loan_keeps_its_own_category(self):
        row = self.by_lender["DEPT OF EDUCATION"]
        self.assertEqual(row["category"], "student_loan")
        self.assertEqual(row["subcategory"], "student")

    def test_student_loan_imports_unticked(self):
        """Student loans are recorded but not consolidated until a rep ticks them."""
        row = self.by_lender["DEPT OF EDUCATION"]
        # Guard the premise: a zero balance would make this False anyway.
        self.assertGreater(row["balance_amount"], 0)
        self.assertFalse(row["flag_for_including"])

    def test_other_categories_still_import_ticked(self):
        """Only student loans change; everything else keeps balance > 0."""
        self.assertTrue(self.by_lender["EXAMPLE AUTO FINANCE"]["flag_for_including"])
        self.assertTrue(self.by_lender["EXAMPLE CARD SERVICES"]["flag_for_including"])

    def test_home_equity_line_of_credit_is_heloc(self):
        row = self.by_lender["EXAMPLE CREDIT UNION"]
        self.assertEqual(row["category"], "heloc")
        self.assertEqual(row["subcategory"], "line_of_credit")

    def test_oldest_real_estate_lien_is_the_first_mortgage(self):
        self.assertEqual(self.by_lender["EXAMPLE MORTGAGE LLC"]["category"], "mortgage")

    def test_later_real_estate_lien_is_a_second_mortgage(self):
        self.assertEqual(
            self.by_lender["SECOND LIEN PARTNERS"]["category"], "second_mortgage"
        )

    def test_exactly_one_first_mortgage(self):
        firsts = [r for r in self.rows if r["category"] == "mortgage"]
        self.assertEqual(len(firsts), 1)

    def test_carries_the_new_columns(self):
        row = self.by_lender["EXAMPLE CARD SERVICES"]
        self.assertEqual(row["credit_limit"], 2000.0)
        self.assertEqual(row["account_responsibility"], "I")
        self.assertEqual(row["account_mask"], "X9968")
        self.assertEqual(row["source"], "prefi")

    def test_every_category_is_valid_for_the_save_form(self):
        """save_soft_pull_entry does `if form.is_valid()` with NO else, so an
        invalid category makes a row vanish with nothing shown to the rep."""
        valid = {
            "mortgage", "second_mortgage", "heloc",
            "revolving", "installment", "auto_loan", "student_loan",
        }
        for row in self.rows:
            self.assertIn(row["category"], valid)


class TestUnknownSubtypesDegrade(SimpleTestCase):
    """A vendor string we have never seen must land coarse, never dropped."""

    def test_unknown_installment_subtype_falls_back_to_installment(self):
        tradelines = [{
            "section": "installment", "lender": "MYSTERY FINANCE",
            "subtype": "Recreational Vehicle", "mask": "X1", "resp": "I",
            "opened_year": 2020, "balance": 5000.0, "limit": None,
            "payment": 100.0,
        }]
        row = tradelines_to_rows(tradelines, user_id=1)[0]
        self.assertEqual(row["category"], "installment")
        self.assertEqual(row["subcategory"], "recreational_vehicle")

    def test_auto_keyword_matches_either_vendor_spelling(self):
        for spelling in ("Automobile", "Auto Loan", "AUTO LEASE"):
            tradelines = [{
                "section": "installment", "lender": "X", "subtype": spelling,
                "mask": None, "resp": "I", "opened_year": 2020,
                "balance": 1.0, "limit": None, "payment": 1.0,
            }]
            row = tradelines_to_rows(tradelines, user_id=1)[0]
            self.assertEqual(row["category"], "auto_loan", spelling)

    def test_student_keyword_matches_either_vendor_spelling(self):
        for spelling in ("Student Loan", "Educational", "EDUCATION LOAN"):
            tradelines = [{
                "section": "installment", "lender": "X", "subtype": spelling,
                "mask": None, "resp": "I", "opened_year": 2020,
                "balance": 1.0, "limit": None, "payment": 1.0,
            }]
            row = tradelines_to_rows(tradelines, user_id=1)[0]
            self.assertEqual(row["category"], "student_loan", spelling)

    def test_miscellaneous_lands_as_installment(self):
        tradelines = [{
            "section": "miscellaneous", "lender": "X", "subtype": "Unknown",
            "mask": None, "resp": "I", "opened_year": 2020,
            "balance": 1.0, "limit": None, "payment": 1.0,
        }]
        row = tradelines_to_rows(tradelines, user_id=1)[0]
        self.assertEqual(row["category"], "installment")
        self.assertEqual(row["subcategory"], "miscellaneous")


class TestMortgagePrecedence(SimpleTestCase):
    def setUp(self):
        self.data = json.loads(FIXTURE.read_text())
        self.viability = VIABILITY.read_text(encoding="utf-8")

    def test_openloans_used_when_no_pdf(self):
        rows = to_soft_pull_rows(self.data, user_id=42)
        self.assertEqual([r["category"] for r in rows], ["mortgage"])
        self.assertEqual(rows[0]["source"], "prefi_property")

    def test_credit_report_replaces_openloans_mortgages(self):
        """Reported balances beat county-recording estimates."""
        rows = to_soft_pull_rows(self.data, user_id=42, report_text=self.viability)
        lenders = [r["account_name"] for r in rows]
        self.assertNotIn("Lender Name LLC", lenders)
        self.assertIn("EXAMPLE MORTGAGE LLC", lenders)

    def test_no_double_counted_mortgage(self):
        rows = to_soft_pull_rows(self.data, user_id=42, report_text=self.viability)
        self.assertEqual(len([r for r in rows if r["category"] == "mortgage"]), 1)

    def test_openloans_survive_when_report_has_no_real_estate(self):
        """A mortgage the PDF missed must not disappear."""
        text = "REVOLVING ACCOUNTS (OPEN)\nA BANK (Credit Card - X1) I 2020 $5 $10 50% $1\n"
        rows = to_soft_pull_rows(self.data, user_id=42, report_text=text)
        self.assertIn("Lender Name LLC", [r["account_name"] for r in rows])
        self.assertIn("A BANK", [r["account_name"] for r in rows])

    def test_non_real_estate_tradelines_always_added(self):
        rows = to_soft_pull_rows(self.data, user_id=42, report_text=self.viability)
        self.assertIn("EXAMPLE AUTO FINANCE", [r["account_name"] for r in rows])
