"""Title-credit lien reconciliation (lien_recon) and the master MISMO file (master_mismo).

Each rule is pinned on a fixture shaped on a soft-pull benchmark client; no
names. The headline case is a VA first and a credit-union line on a Carlsbad
house: the bureau folds the drawn line into its mortgage total
($901,153 = $700,584 first + $200,569 line).
"""

import datetime
import xml.etree.ElementTree as ET
from decimal import Decimal
from types import SimpleNamespace

from django.db.models.signals import post_save
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from sales_app import lien_recon as LR
from sales_app import master_mismo
from sales_app.models import (
    FinancialStatus,
    MasterMismoFile,
    PropertyEntry,
    PropertyRecord,
    Users,
)
from sales_app.signals import financial_status_refresh_cached_savings
from sales_app.tests.test_title_heloc_split import BASE

AS_OF = datetime.date(2026, 4, 1)


def lien(
    amount,
    date,
    code="VA",
    position=None,
    open_=False,
    term=360,
    lender="Lender",
    mid=None,
):
    kind = {
        "LOC": "Credit Line (Revolving) / HELOC",
        "W": "Open End Mortgage",
        "SAS": "Stand Alone Second",
    }
    return {
        "amount": amount,
        "documentDate": f"{date}T00:00:00.000Z",
        "loanTypeCode": code,
        "loanType": kind.get(code, code),
        "position": position,
        "open": open_,
        "term": term,
        "termType": "Month",
        "lenderName": lender,
        "mortgageId": mid or f"{code}{date}",
    }


def title(*entries):
    return {"data": {"mortgageHistory": list(entries)}}


CARLSBAD = title(
    lien(215000, "2022-06-29", "LOC", "Second", True, None, "Financial Partners Cu"),
    lien(75645, "2021-05-21", "LOC", term=None),
    lien(803982, "2020-10-14", "VA", "First", True, 350, "Quicken Loans Llc"),
    lien(795923, "2020-01-09"),
    lien(792827, "2019-04-24"),
    lien(158500, "2018-07-30", "LOC", term=300),
    lien(571342, "2012-06-21"),
)
CARLSBAD_CREDIT = {
    "mortgage_overall_balance": 901153,
    "mortgage_highest_balance": 700584,
    "mortgage_monthly_payment": 4470,
    "original_loan_amount": 803982,
    "original_loan_date": "20201014",
}


def roles(recon):
    return [(l.role, round(l.balance or 0), l.source) for l in recon.liens]


class TheCarlsbadFile(SimpleTestCase):
    def test_the_line_folded_into_the_mortgage_total_is_split_back_out(self):
        recon = LR.reconcile(CARLSBAD, CARLSBAD_CREDIT, AS_OF)
        self.assertEqual(
            roles(recon),
            [("first", 700584, "credit_highest"), ("heloc", 200569, "credit_gap")],
        )
        first, line = recon.liens
        self.assertEqual((first.priority, first.title.amount), ("FirstLien", 803982))
        self.assertEqual(
            (line.priority, line.title.lender), ("SecondLien", "Financial Partners Cu")
        )
        self.assertAlmostEqual(line.payment, 0.0088 * 200569, places=2)
        self.assertAlmostEqual(first.payment + line.payment, 4470, places=2)

    def test_total_debt_is_the_bureau_total(self):
        recon = LR.reconcile(CARLSBAD, CARLSBAD_CREDIT, AS_OF)
        self.assertEqual(recon.total(LR.FIRST, LR.HELOC, LR.SECOND, LR.OTHER), 901153)

    def test_closed_history_never_becomes_a_lien(self):
        recon = LR.reconcile(CARLSBAD, CARLSBAD_CREDIT, AS_OF)
        self.assertEqual(recon.released, [])
        self.assertEqual(recon.flags, [])


class TitleAsOfTheCreditFile(SimpleTestCase):
    def test_a_lien_recorded_after_the_file_is_set_aside_and_the_first_it_replaced_put_back(
        self,
    ):
        # Refinanced after the file: the old first is closed on today's title.
        t = title(
            lien(903875, "2026-05-06", "VA", "Second", True),
            lien(60000, "2022-07-18", "LOC", "First", True, 480, "Navy Fcu"),
            lien(634260, "2020-08-06"),
        )
        credit = {
            "mortgage_overall_balance": 557375,
            "mortgage_highest_balance": 557375,
            "original_loan_amount": 634260,
            "original_loan_date": "20200805",
        }
        recon = LR.reconcile(t, credit, datetime.date(2026, 1, 27), home_equity=59718)
        self.assertEqual(
            roles(recon),
            [
                ("first", 557375, "credit_highest"),
                ("heloc", 59718, "credit_home_equity"),
            ],
        )
        self.assertEqual([l.amount for l in recon.later], [903875])
        self.assertIn("title_lien_recorded_after_credit_file", recon.flags)

    def test_a_file_older_than_the_refinance_gets_the_new_loans_scheduled_balance(self):
        t = title(
            lien(440000, "2025-08-19", "VA", "First", True), lien(329650, "2024-03-21")
        )
        credit = {
            "mortgage_overall_balance": 324539,
            "mortgage_highest_balance": 324539,
            "original_loan_amount": 329650,
            "original_loan_date": "20240327",
        }
        recon = LR.reconcile(t, credit, datetime.date(2025, 8, 22))
        first = recon.liens[0]
        self.assertEqual(
            (first.role, first.source, first.title.amount),
            ("first", "amortized", 440000),
        )
        self.assertAlmostEqual(first.balance, 440000, delta=1000)
        self.assertIn("credit_file_predates_refinance", recon.flags)


class OpenOnTitleButNotOwed(SimpleTestCase):
    def test_an_older_first_never_released_is_released_here(self):
        t = title(
            lien(381650, "2020-12-23", "VA", "First", True),
            lien(378000, "2020-02-19", "VA", "Second", True),
        )
        credit = {
            "mortgage_overall_balance": 333574,
            "mortgage_highest_balance": 333574,
            "original_loan_amount": 381650,
            "original_loan_date": "20210105",
        }
        recon = LR.reconcile(t, credit, datetime.date(2026, 1, 13))
        self.assertEqual(roles(recon), [("first", 333574, "credit_highest")])
        self.assertEqual([l.amount for l in recon.released], [378000])

    def test_a_later_subordinate_lien_takes_the_gap(self):
        # A VA partial claim / piggyback recorded after the first, in second position.
        t = title(
            lien(43983, "2022-07-01", "VA", "Second", True, 330),
            lien(556635, "2020-07-31", "VA", "First", True),
        )
        credit = {
            "mortgage_overall_balance": 534252,
            "mortgage_highest_balance": 490269,
            "original_loan_amount": 556635,
            "original_loan_date": "20200731",
        }
        recon = LR.reconcile(t, credit, datetime.date(2026, 1, 13), home_equity=37958)
        self.assertEqual(
            roles(recon),
            [
                ("first", 490269, "credit_highest"),
                ("second", 43983, "credit_gap"),
            ],
        )
        # Title first: home-equity debt with no second lien on the title is for a rep to verify.
        self.assertEqual(
            [(l.role, l.balance) for l in recon.unverified], [("heloc", 37958)]
        )
        self.assertIn("home_equity_without_title_lien", recon.flags)

    def test_a_closed_end_lien_the_credit_file_does_not_carry_is_released_and_flagged(
        self,
    ):
        t = title(
            lien(100000, "2023-05-16", "U", "Second", True, 120),
            lien(381650, "2020-12-23", "VA", "First", True),
        )
        credit = {
            "mortgage_overall_balance": 333574,
            "mortgage_highest_balance": 333574,
            "original_loan_amount": 381650,
            "original_loan_date": "20201223",
        }
        recon = LR.reconcile(t, credit, datetime.date(2026, 1, 13))
        self.assertEqual([l.amount for l in recon.released], [100000])
        self.assertIn("title_lien_without_credit_balance", recon.flags)

    def test_a_line_with_no_balance_anywhere_is_undrawn(self):
        t = title(
            lien(75000, "2025-02-01", "LOC", "Second", True),
            lien(260824, "2020-08-26", "VA", "First", True),
        )
        credit = {
            "mortgage_overall_balance": 240000,
            "mortgage_highest_balance": 240000,
        }
        recon = LR.reconcile(t, credit, datetime.date(2026, 1, 13))
        self.assertEqual(roles(recon)[1], ("heloc", 0, "undrawn"))


class DebtOffTheSubject(SimpleTestCase):
    def test_mortgage_debt_no_title_lien_explains_is_another_propertys(self):
        t = title(lien(792787, "2024-01-03", "VA", "First", True))
        credit = {
            "mortgage_overall_balance": 1338761,
            "mortgage_highest_balance": 787874,
            "original_loan_amount": 792787,
            "original_loan_date": "20240112",
        }
        recon = LR.reconcile(t, credit, datetime.date(2024, 10, 7))
        self.assertEqual(
            roles(recon),
            [
                ("first", 787874, "credit_highest"),
                ("other_property", 550887, "credit_gap"),
            ],
        )
        self.assertFalse(recon.liens[1].secured_by_subject)

    def test_a_line_cannot_be_the_first_when_the_largest_trade_exceeds_it(self):
        t = title(lien(100000, "2024-10-18", "LOC", "First", True))
        credit = {
            "mortgage_overall_balance": 320446,
            "mortgage_highest_balance": 320446,
        }
        recon = LR.reconcile(t, credit, datetime.date(2026, 3, 27), home_equity=87767)
        self.assertEqual(
            roles(recon),
            [
                ("first", 320446, "credit_highest"),
                ("heloc", 87767, "credit_home_equity"),
            ],
        )
        self.assertIn("first_mortgage_not_on_title", recon.flags)


class SoftPullRows(SimpleTestCase):
    def test_a_line_filed_as_revolving_is_found_by_its_limit(self):
        rows = [
            {"category": "mortgage", "balance": 700584, "payment": 3100},
            {
                "category": "revolving",
                "balance": 200569,
                "payment": 1765,
                "credit_limit": 215000,
            },
            {
                "category": "revolving",
                "balance": 4765,
                "payment": 78,
                "credit_limit": 12000,
            },
        ]
        recon = LR.reconcile(CARLSBAD, {}, AS_OF, rows=rows)
        self.assertEqual(
            roles(recon),
            [("first", 700584, "soft_pull"), ("heloc", 200569, "soft_pull")],
        )

    def test_a_mortgage_row_beyond_the_titles_liens_is_another_propertys(self):
        rows = [
            {"category": "mortgage", "balance": 700584, "payment": 3100},
            {"category": "mortgage", "balance": 300000, "payment": 1900},
        ]
        recon = LR.reconcile(
            title(lien(803982, "2020-10-14", "VA", "First", True)), {}, AS_OF, rows=rows
        )
        self.assertEqual(
            roles(recon),
            [("first", 700584, "soft_pull"), ("other_property", 300000, "soft_pull")],
        )


class TitleFirst(SimpleTestCase):
    def test_a_soft_pull_heloc_row_with_no_second_lien_on_the_title_is_unverified(self):
        rows = [
            {"category": "mortgage", "balance": 700584, "payment": 3100},
            {
                "category": "heloc",
                "balance": 60000,
                "payment": 500,
                "credit_limit": 75000,
            },
        ]
        t = title(lien(803982, "2020-10-14", "VA", "First", True))
        recon = LR.reconcile(t, {}, AS_OF, rows=rows)
        self.assertEqual(roles(recon), [("first", 700584, "soft_pull")])
        self.assertEqual(
            [(l.role, l.balance) for l in recon.unverified], [("heloc", 60000)]
        )
        self.assertIn("soft_pull_junior_without_title_lien", recon.flags)


def placed(recon):
    return [
        (l.role, round(l.balance or 0), l.property_ref, l.secured_by_subject)
        for l in recon.liens
    ]


VA_FIRST = title(lien(803982, "2020-10-14", "VA", "First", True, 350, "Quicken Loans"))
RENTAL = {
    "ref": "7",
    "open_loans": [{"LenderName": "Wells Fargo Home Mtg", "EstimatedBalance": 200000}],
}
CABIN = {
    "ref": "8",
    "open_loans": [{"LenderName": "U.S. Bank", "EstimatedBalance": 155000}],
}


class OffTheTitle(SimpleTestCase):
    """Rule 5 (lien_rules.csv, 2026-10-26): which property a trade no title lien explains is on."""

    def test_each_other_propertys_mortgage_goes_to_that_property(self):
        rows = [
            {
                "category": "mortgage",
                "balance": 700584,
                "payment": 3100,
                "lender": "ROCKET MORTGAGE",
            },
            {
                "category": "mortgage",
                "balance": 210000,
                "payment": 1650,
                "lender": "WELLS FARGO BANK NA",
            },
            {
                "category": "mortgage",
                "balance": 150000,
                "payment": 1100,
                "lender": "US BANK NA",
            },
            {
                "category": "mortgage",
                "balance": 90000,
                "payment": 700,
                "lender": "MR COOPER",
            },
        ]
        recon = LR.reconcile(VA_FIRST, {}, AS_OF, rows=rows)
        LR.place_off_title(recon, [RENTAL, CABIN], AS_OF, True)
        self.assertEqual(
            placed(recon),
            [
                ("first", 700584, None, True),
                ("other_property", 210000, "7", False),
                ("other_property", 150000, "8", False),
                ("other_property", 90000, None, False),
            ],
        )
        # Mortgage-sized, nothing dates it after the first: likelier a property Pre-Fi missed.
        self.assertEqual(recon.liens[3].hint, "possible_other_property")
        self.assertIn("unassigned_mortgage_debt", recon.flags)
        self.assertEqual([l.hint for l in recon.liens[:3]], [None, None, None])

    def test_a_bigger_rental_mortgage_is_not_the_subjects_first(self):
        rows = [
            {
                "category": "mortgage",
                "balance": 950000,
                "payment": 6100,
                "lender": "WELLS FARGO",
            },
            {
                "category": "mortgage",
                "balance": 700584,
                "payment": 3100,
                "lender": "ROCKET MORTGAGE",
            },
        ]
        recon = LR.reconcile(VA_FIRST, {}, AS_OF, rows=rows)
        rental = {
            "ref": "7",
            "open_loans": [{"LenderName": "Wells Fargo", "EstimatedBalance": 940000}],
        }
        LR.place_off_title(recon, [rental], AS_OF, True)
        self.assertEqual(
            placed(recon),
            [("first", 700584, None, True), ("other_property", 950000, "7", False)],
        )

    def test_a_different_lender_is_not_the_propertys_loan(self):
        rows = [
            {"category": "mortgage", "balance": 700584, "payment": 3100},
            {
                "category": "mortgage",
                "balance": 205000,
                "payment": 1600,
                "lender": "CHASE",
            },
        ]
        recon = LR.reconcile(VA_FIRST, {}, AS_OF, rows=rows)
        LR.place_off_title(recon, [RENTAL], AS_OF, True)
        self.assertEqual(recon.liens[1].property_ref, None)

    def test_bureau_debt_with_no_lender_is_placed_by_balance(self):
        t = title(lien(792787, "2024-01-03", "VA", "First", True))
        credit = {
            "mortgage_overall_balance": 1338761,
            "mortgage_highest_balance": 787874,
            "original_loan_amount": 792787,
            "original_loan_date": "20240112",
        }
        recon = LR.reconcile(t, credit, datetime.date(2024, 10, 7))
        other = {
            "ref": "9",
            "open_loans": [{"LenderName": "Any", "EstimatedBalance": 560000}],
        }
        LR.place_off_title(recon, [other], AS_OF, True)
        self.assertEqual(
            placed(recon),
            [("first", 787874, None, True), ("other_property", 550887, "9", False)],
        )

    def test_another_propertys_own_title_places_it_before_pre_fi(self):
        rental_title = title(
            lien(230000, "2019-05-01", "COV", "First", True, 360, "Wells Fargo")
        )
        rental = {
            "ref": "7",
            "title_liens": LR.title_as_of(LR.title_liens(rental_title), AS_OF)[0],
        }
        cabin = {
            "ref": "8",
            "open_loans": [{"LenderName": "Pennymac", "EstimatedBalance": 205000}],
        }
        rows = [
            {"category": "mortgage", "balance": 700584, "payment": 3100},
            {"category": "mortgage", "balance": 210000, "lender": "PENNYMAC"},
        ]
        recon = LR.reconcile(VA_FIRST, {}, AS_OF, rows=rows)
        LR.place_off_title(recon, [cabin, rental], AS_OF, True)
        self.assertEqual(recon.liens[1].property_ref, "7")
        self.assertIn("title lien on property 7", recon.liens[1].evidence)

    def test_a_free_and_clear_title_keeps_the_mortgage_on_the_subject_flagged(self):
        # Ruling 2026-10-26: 27 of 27 such trades on soft pulls were the client's own liens.
        t = title(lien(300000, "2012-06-21", "COV", "First", False))
        credit = {
            "mortgage_overall_balance": 240000,
            "mortgage_highest_balance": 240000,
        }
        recon = LR.reconcile(t, credit, AS_OF)
        LR.place_off_title(recon, [], AS_OF, title_lists_liens=False)
        self.assertEqual(placed(recon), [("first", 240000, None, True)])
        self.assertEqual(recon.liens[0].flag, "title_may_be_stale")
        self.assertIn("title_may_be_stale", recon.flags)
        self.assertNotIn("unassigned_mortgage_debt", recon.flags)

    def test_with_no_title_every_trade_stays_on_the_subject_flagged(self):
        credit = {
            "mortgage_overall_balance": 330000,
            "mortgage_highest_balance": 240000,
        }
        recon = LR.reconcile({}, credit, AS_OF)
        self.assertEqual(recon.liens[1].role, "other_property")  # reconcile's gap
        LR.place_off_title(recon, [], AS_OF, title_lists_liens=False)
        self.assertEqual(
            [(l.role, l.priority, round(l.balance), l.flag) for l in recon.liens],
            [
                ("first", "FirstLien", 240000, "title_may_be_stale"),
                ("second", "SecondLien", 90000, "title_may_be_stale"),
            ],
        )

    def stale(self, *liens):
        recon = LR.Recon(list(liens), [], [], [])
        LR.place_off_title(recon, [], AS_OF, title_lists_liens=False)
        return [(l.role, l.priority, l.balance, l.flag) for l in recon.liens]

    def test_with_no_title_the_largest_kept_loan_is_the_first(self):
        # Reconcile's first is not always the largest: position follows the balance.
        self.assertEqual(
            self.stale(
                LR.Lien(LR.FIRST, "FirstLien", 200000, 1200, "soft_pull"),
                LR.Lien(LR.OTHER, None, 300000, 1900, "soft_pull"),
                LR.Lien(LR.OTHER, None, 40000, 300, "soft_pull"),
            ),
            [
                ("second", "SecondLien", 200000, "title_may_be_stale"),
                ("first", "FirstLien", 300000, "title_may_be_stale"),
                ("second", "SecondLien", 40000, "title_may_be_stale"),
            ],
        )

    def test_with_no_title_a_mortgage_is_first_ahead_of_a_bigger_heloc(self):
        self.assertEqual(
            self.stale(
                LR.Lien(
                    LR.FIRST, "FirstLien", 250000, 2000, "soft_pull", category="heloc"
                ),
                LR.Lien(LR.OTHER, None, 180000, 1300, "soft_pull", category="mortgage"),
            ),
            [
                ("heloc", "SecondLien", 250000, "title_may_be_stale"),
                ("first", "FirstLien", 180000, "title_may_be_stale"),
            ],
        )

    def test_with_no_title_a_lone_heloc_is_the_first(self):
        self.assertEqual(
            self.stale(
                LR.Lien(LR.OTHER, None, 120000, 900, "soft_pull", category="heloc")
            ),
            [("heloc", "FirstLien", 120000, "title_may_be_stale")],
        )

    def test_behind_a_title_matched_first_every_kept_loan_is_a_second(self):
        titled = LR.Lien(
            LR.FIRST,
            "FirstLien",
            700584,
            3100,
            "soft_pull",
            LR.TitleLien.from_entry(lien(803982, "2020-10-14", "VA", "First", True)),
        )
        self.assertEqual(
            self.stale(
                titled,
                LR.Lien(LR.OTHER, None, 900000, 5000, "soft_pull"),
                LR.Lien(LR.OTHER, None, 40000, 300, "soft_pull"),
            ),
            [
                ("first", "FirstLien", 700584, None),
                ("second", "SecondLien", 900000, "title_may_be_stale"),
                ("second", "SecondLien", 40000, "title_may_be_stale"),
            ],
        )

    def test_with_no_title_another_propertys_loan_still_goes_there(self):
        rows = [
            {"category": "mortgage", "balance": 700584, "payment": 3100},
            {"category": "mortgage", "balance": 210000, "lender": "WELLS FARGO"},
        ]
        recon = LR.reconcile({}, {}, AS_OF, rows=rows)
        LR.place_off_title(recon, [RENTAL], AS_OF, title_lists_liens=False)
        self.assertEqual(
            placed(recon),
            [("first", 700584, None, True), ("other_property", 210000, "7", False)],
        )
        self.assertEqual([l.flag for l in recon.liens], ["title_may_be_stale", None])


class UnassignedHint(SimpleTestCase):
    """Where the rep should look for debt beyond what the title lists (ruling 2026-10-26)."""

    def first_and(self, *rows):
        rows = [{"category": "mortgage", "balance": 700584, "payment": 3100}, *rows]
        recon = LR.reconcile(VA_FIRST, {}, AS_OF, rows=rows)  # the first: recorded 2020
        LR.place_off_title(recon, [], AS_OF, True)
        self.assertEqual(
            [l.flag for l in recon.liens[1:]],
            ["unassigned_mortgage_debt"] * len(rows[1:]),
        )
        return [l.hint for l in recon.liens[1:]]

    def test_a_small_loan_opened_after_the_first_is_a_possible_subject_lien(self):
        # 60,000 is under 35% of the 700,584 first, opened 2023: a new line not yet recorded.
        row = {"category": "mortgage", "balance": 60000, "opened_year": 2023}
        self.assertEqual(self.first_and(row), ["possible_subject_lien"])

    def test_a_small_loan_opened_before_the_first_is_another_property(self):
        row = {"category": "mortgage", "balance": 60000, "opened_year": 2018}
        self.assertEqual(self.first_and(row), ["possible_other_property"])

    def test_a_mortgage_sized_loan_is_another_property_even_if_newer(self):
        row = {"category": "mortgage", "balance": 300000, "opened_year": 2023}
        self.assertEqual(self.first_and(row), ["possible_other_property"])

    def test_a_home_equity_type_is_a_possible_subject_lien(self):
        first = LR.Lien(
            LR.FIRST,
            "FirstLien",
            700584,
            3100,
            "soft_pull",
            LR.TitleLien.from_entry(lien(803982, "2020-10-14", "VA", "First", True)),
        )
        line = LR.Lien(LR.OTHER, None, 300000, 900, "soft_pull", category="heloc")
        recon = LR.Recon([first, line], [], [], [])
        LR.place_off_title(recon, [], AS_OF, True)
        self.assertEqual(line.hint, "possible_subject_lien")

    def test_with_nothing_to_go_on_it_is_another_property(self):
        # Bureau totals: the title's first takes the largest trade; the gap is unexplained.
        credit = {
            "mortgage_overall_balance": 790584,
            "mortgage_highest_balance": 700584,
        }
        recon = LR.reconcile(VA_FIRST, credit, AS_OF)
        LR.place_off_title(recon, [], AS_OF, True)
        self.assertEqual(
            [(l.role, round(l.balance), l.hint) for l in recon.liens],
            [
                ("first", 700584, None),
                ("other_property", 90000, "possible_other_property"),
            ],
        )


class MasterDocument(SimpleTestCase):
    """What the export reads: HELOC line amounts, property refs and REO."""

    USER = SimpleNamespace(
        address="9 FOLDED WAY", city="CARLSBAD", state="CA", zip_code="92010"
    )
    FS = SimpleNamespace(home_market_value=Decimal("1650000"))

    def doc(self, recon, others=()):
        return master_mismo.document(
            recon, self.USER, self.FS, AS_OF, "soft_pull", others
        )

    def test_a_drawn_heloc_carries_its_limit_and_an_undrawn_one_its_recorded_line(self):
        rows = [
            {"category": "mortgage", "balance": 700584, "payment": 3100},
            {
                "category": "heloc",
                "balance": 200569,
                "payment": 1765,
                "credit_limit": 210000,
            },
        ]
        drawn = self.doc(LR.reconcile(CARLSBAD, {}, AS_OF, rows=rows))["mortgages"][1]
        self.assertEqual(
            (
                drawn["liabilityType"],
                drawn["balance"],
                drawn["helocMaximumBalanceAmount"],
            ),
            ("HELOC", 200569.0, 210000.0),
        )
        undrawn = self.doc(LR.reconcile(CARLSBAD, {}, AS_OF, rows=rows[:1]))[
            "mortgages"
        ][1]
        self.assertEqual(
            (
                undrawn["liabilityType"],
                undrawn["balance"],
                undrawn["helocMaximumBalanceAmount"],
            ),
            ("HELOC", 0.0, 215000.0),
        )

    def test_a_closed_end_second_is_a_mortgage_loan_with_no_line(self):
        t = title(
            lien(100000, "2023-09-30", "SAS", "Second", True, 240, "Credit Union"),
            lien(803982, "2020-10-14", "VA", "First", True, 350),
        )
        rows = [
            {"category": "mortgage", "balance": 700584, "payment": 3100},
            {
                "category": "heloc",
                "balance": 90000,
                "payment": 900,
                "credit_limit": 100000,
            },
        ]
        second = self.doc(LR.reconcile(t, {}, AS_OF, rows=rows))["mortgages"][1]
        self.assertEqual(
            (
                second["liabilityType"],
                second["lienPriority"],
                second["helocMaximumBalanceAmount"],
            ),
            ("MortgageLoan", "SecondLien", None),
        )

    def test_other_properties_are_their_own_owned_property_with_their_own_liens(self):
        rows = [
            {"category": "mortgage", "balance": 700584, "payment": 3100},
            {
                "category": "mortgage",
                "balance": 210000,
                "payment": 1650,
                "lender": "WELLS FARGO",
            },
            {
                "category": "mortgage",
                "balance": 90000,
                "payment": 700,
                "lender": "MR COOPER",
            },
        ]
        recon = LR.reconcile(VA_FIRST, {}, AS_OF, rows=rows)
        LR.place_off_title(recon, [RENTAL], AS_OF, True)
        rental = SimpleNamespace(
            id=7,
            address="44 Rental Ave\nTempe, AZ 85281",
            estimated_value=Decimal("350000"),
            monthly_rent=Decimal("2400"),
            monthly_taxes=Decimal("300"),
            monthly_insurance=Decimal("100"),
            monthly_hoa=None,
        )
        cabin = SimpleNamespace(
            id=8,
            address="7 Pine Ln, Flagstaff, AZ 86001",
            estimated_value=None,
            monthly_rent=None,
            monthly_taxes=None,
            monthly_insurance=None,
            monthly_hoa=None,
        )
        doc = self.doc(recon, [rental, cabin])
        self.assertEqual(
            [
                (m["propertyRef"], m["securedBySubjectProperty"])
                for m in doc["mortgages"]
            ],
            [(None, True), ("7", False), (None, False)],
        )
        self.assertEqual(
            doc["otherProperties"][0],
            {
                "ref": "7",
                "address": {
                    "line1": "44 Rental Ave",
                    "city": "Tempe",
                    "state": "AZ",
                    "zip": "85281",
                },
                "estimatedValue": 350000.0,
                "monthlyRent": 2400.0,
                "maintenanceExpense": 400.0,
                "usage": "Investment",
            },
        )
        self.assertEqual(doc["otherProperties"][1]["usage"], "SecondHome")
        self.assertEqual([u["balance"] for u in doc["unassigned"]], [90000.0])

        root = ET.fromstring(master_mismo.to_xml(doc))
        ns = {"m": master_mismo.MISMO_NS}
        detail = lambda asset, name: asset.find(
            f"m:OWNED_PROPERTY/m:OWNED_PROPERTY_DETAIL/m:{name}", ns
        ).text
        subject, rent, cab = root.findall("m:ASSETS/m:ASSET", ns)
        self.assertEqual(detail(subject, "OwnedPropertyLienUPBAmount"), "700584.0")
        self.assertEqual(
            [
                detail(rent, n)
                for n in (
                    "OwnedPropertySubjectIndicator",
                    "OwnedPropertyLienUPBAmount",
                    "OwnedPropertyRentalIncomeGrossAmount",
                    "OwnedPropertyMaintenanceExpenseAmount",
                )
            ],
            ["false", "210000.0", "2400.0", "400.0"],
        )
        self.assertEqual(
            rent.find(
                "m:OWNED_PROPERTY/m:PROPERTY/m:PROPERTY_USE_SUMMARY/m:PropertyCurrentUsageType",
                ns,
            ).text,
            "Investment",
        )
        self.assertEqual(detail(cab, "OwnedPropertyLienUPBAmount"), "0.0")
        arcs = [
            (
                r.get(f"{{{master_mismo.XLINK_NS}}}from"),
                r.get(f"{{{master_mismo.XLINK_NS}}}to"),
            )
            for r in root.findall("m:RELATIONSHIPS/m:RELATIONSHIP", ns)
        ]
        self.assertEqual(arcs, [("ASSET_1", "LIABILITY_1"), ("ASSET_2", "LIABILITY_2")])


class Bands(SimpleTestCase):
    def test_nothing_owes_more_than_it_was_recorded_for(self):
        l = LR.TitleLien.from_entry(
            lien(100000, "2023-09-30", "SAS", "Second", True, 240)
        )
        low, high = LR.balance_band(l, datetime.date(2025, 10, 31))
        self.assertAlmostEqual(high, 110000.0)
        self.assertGreater(low, 80000)  # two years into a 20-year schedule

    def test_amortization_matches_the_closed_form(self):
        # 300k at 6% for 30 years: 1,798.65 a month; 12 payments leave 296,315.96.
        self.assertAlmostEqual(
            LR.amortized_balance(
                300000, 6.0, 360, datetime.date(2024, 1, 1), datetime.date(2025, 1, 1)
            ),
            296315.96,
            places=1,
        )


class MasterFile(TestCase):
    databases = ["default", "for_auth"]
    USER_ID = 930021

    def setUp(self):
        self.user = Users.objects.create(
            user_id=self.USER_ID,
            first_name="TEST",
            last_name="LIENS",
            address="9 FOLDED WAY",
            city="CARLSBAD",
            state="CA",
            zip_code="92010",
            fico=760,
        )
        post_save.disconnect(
            financial_status_refresh_cached_savings, sender=FinancialStatus
        )
        try:
            FinancialStatus.objects.create(
                user_id=self.USER_ID,
                **dict(
                    BASE,
                    created_at="2026-04-01",
                    home_market_value=Decimal("1650000"),
                    mortgage_overall_balance=Decimal("901153"),
                    mortgage_highest_balance=Decimal("700584"),
                    mortgage_monthly_payment=Decimal("4470"),
                    original_loan_amount=Decimal("803982"),
                    original_loan_date="20201014",
                    resolving_debt=Decimal("4765"),
                    resolving_debt_monthly_payment=Decimal("78"),
                    all_balances=Decimal("905918"),
                ),
            )
        finally:
            post_save.connect(
                financial_status_refresh_cached_savings, sender=FinancialStatus
            )
        PropertyRecord.objects.create(
            user_id=self.USER_ID,
            address_used="9 FOLDED WAY, CARLSBAD CA 92010",
            outcome=PropertyRecord.Outcome.HIT,
            payload=CARLSBAD,
            name_confirmed=True,
            fetched_at=timezone.now(),
            heloc_amount=Decimal("215000"),
        )

    def test_build_stores_the_reconciled_liens_as_mismo(self):
        master = master_mismo.build(self.USER_ID)
        doc = master.document
        self.assertEqual(
            (doc["mismoVersion"], doc["source"], doc["asOf"]),
            ("3.6", "bureau", "2026-04-01"),
        )
        self.assertEqual(
            [
                (m["liabilityType"], m["lienPriority"], m["balance"])
                for m in doc["mortgages"]
            ],
            [
                ("MortgageLoan", "FirstLien", 700584.0),
                ("HELOC", "SecondLien", 200569.0),
            ],
        )
        self.assertEqual(doc["mortgages"][0]["mortgageType"], "VA")
        self.assertIn("<LienPriorityType>SecondLien</LienPriorityType>", master.xml)
        root = ET.fromstring(master.xml)
        self.assertEqual(
            root.tag, "{http://www.mismo.org/residential/2009/schemas}DEAL"
        )
        self.assertEqual(
            [c.tag.split("}")[1] for c in root],
            ["ASSETS", "LIABILITIES", "RELATIONSHIPS"],
        )
        self.assertIn(
            "<OwnedPropertyLienUPBAmount>901153.0</OwnedPropertyLienUPBAmount>",
            master.xml,
        )
        self.assertEqual(master.xml.count("ASSET_IsAssociatedWith_LIABILITY"), 2)
        self.assertEqual(doc["unverified"], [])
        self.assertEqual(
            MasterMismoFile.objects.filter(user_id=self.USER_ID).count(), 1
        )
        master_mismo.build(self.USER_ID)
        self.assertEqual(
            MasterMismoFile.objects.filter(user_id=self.USER_ID).count(), 1
        )

    def test_a_title_for_another_address_is_not_used(self):
        Users.objects.filter(pk=self.USER_ID).update(address="1 OTHER ST")
        doc = master_mismo.build(self.USER_ID).document
        # No title: the trades stay on the house, and the rep is told to re-pull the title.
        self.assertEqual(
            [
                (m["role"], m["securedBySubjectProperty"], m["flag"], m["flagText"])
                for m in doc["mortgages"]
            ],
            [
                (
                    "first",
                    True,
                    "title_may_be_stale",
                    "title may be stale, re-pull title",
                ),
                (
                    "second",
                    True,
                    "title_may_be_stale",
                    "title may be stale, re-pull title",
                ),
            ],
        )
        self.assertIsNone(doc["mortgages"][0]["title"])
        self.assertEqual(
            [m["lienPriority"] for m in doc["mortgages"]], ["FirstLien", "SecondLien"]
        )
        self.assertIn(
            "<LienPriorityType>SecondLien</LienPriorityType>", master_mismo.to_xml(doc)
        )
        self.assertIn("no_title_record", doc["flags"])
        self.assertIn("title_may_be_stale", doc["flags"])
        self.assertEqual(doc["unassigned"], [])
        master = MasterMismoFile.objects.get(user_id=self.USER_ID)
        # Never $0 subject liens: 700,584 + 200,569, both arced to the subject.
        self.assertIn(
            "<OwnedPropertyLienUPBAmount>901153.0</OwnedPropertyLienUPBAmount>",
            master.xml,
        )
        self.assertEqual(master.xml.count("ASSET_IsAssociatedWith_LIABILITY"), 2)

    def test_a_title_for_another_property_places_its_liens_there(self):
        # The client moved: the title on file is for a house they still own.
        Users.objects.filter(pk=self.USER_ID).update(address="1 OTHER ST")
        house = PropertyEntry.objects.create(
            user_id=self.USER_ID,
            address="9 Folded Way\nCarlsbad, CA 92010",
            address_normalized="9 FOLDED WAY CARLSBAD CA 92010",
            raw_payload={"OpenLoans": []},
        )
        doc = master_mismo.build(self.USER_ID).document
        self.assertEqual(
            [(m["balance"], m["propertyRef"]) for m in doc["mortgages"]],
            [(700584.0, str(house.id)), (200569.0, str(house.id))],
        )
        self.assertEqual(doc["unassigned"], [])

    def test_other_properties_on_file_are_exported_but_never_the_subject(self):
        common = dict(
            user_id=self.USER_ID, open_loan_count=0, raw_payload={"OpenLoans": []}
        )
        PropertyEntry.objects.create(
            address="9 Folded Way\nCarlsbad, CA 92010",
            address_normalized="A",
            is_primary=True,
            **common,
        )
        # Not flagged primary ("Way" vs "WAY." spelling), but the subject's street all the same.
        PropertyEntry.objects.create(
            address="9 Folded Way., Carlsbad, CA 92010",
            address_normalized="B",
            **common,
        )
        rental = PropertyEntry.objects.create(
            address="44 Rental Ave\nTempe, AZ 85281",
            address_normalized="C",
            estimated_value=Decimal("350000"),
            monthly_rent=Decimal("2400"),
            **common,
        )
        master = master_mismo.build(self.USER_ID)
        self.assertEqual(
            [p["ref"] for p in master.document["otherProperties"]], [str(rental.id)]
        )
        self.assertIn(
            "<OwnedPropertySubjectIndicator>false</OwnedPropertySubjectIndicator>",
            master.xml,
        )
        # The subject's liens stay the subject's: 700,584 first + 200,569 line.
        self.assertIn(
            "<OwnedPropertyLienUPBAmount>901153.0</OwnedPropertyLienUPBAmount>",
            master.xml,
        )

    @override_settings(MISMO_EXPORT_SECRET="s3cret", SECURE_SSL_REDIRECT=False)
    def test_the_export_reads_it_with_its_service_token_only(self):
        url = f"/internal/clients/{self.USER_ID}/master-mismo/"
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(
            self.client.get(url, HTTP_X_GOODLOAN_SERVICE_TOKEN="wrong").status_code, 403
        )
        r = self.client.get(url, HTTP_X_GOODLOAN_SERVICE_TOKEN="s3cret")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.json()["mortgages"]), 2)
        self.assertEqual(
            self.client.get(
                "/internal/clients/1/master-mismo/",
                HTTP_X_GOODLOAN_SERVICE_TOKEN="s3cret",
            ).status_code,
            404,
        )


class TypedSecondIsTheBureauGap(SimpleTestCase):
    """A second typed on Edit Profile that the bureau files as a mortgage trade.

    The rep's 120,000 and the mortgage total's 120,107 over its largest trade
    are one loan: the second takes the gap with it, so no "other property"
    mortgage repeats it (services._absorb_stated_second does the same).
    """

    TITLE = title(
        lien(150000, "2021-03-01", "SAS", "Second", True, 360, "Second Lender"),
        lien(400000, "2020-06-01", "VA", "First", True, 360, "First Lender"),
    )
    CREDIT = {
        "mortgage_overall_balance": 480107,
        "mortgage_highest_balance": 360000,
        "mortgage_monthly_payment": 3100,
        "original_loan_amount": 400000,
        "original_loan_date": "20200601",
        "second_mortgage_balance": 120000,
        "second_mortgage_monthly_payment": 1000,
    }

    def test_the_second_takes_the_gap_and_nothing_is_left_as_another_property(self):
        recon = LR.reconcile(self.TITLE, self.CREDIT, AS_OF)
        self.assertIn((LR.SECOND, 120000, "file_second"), roles(recon))
        self.assertNotIn(LR.OTHER, [l.role for l in recon.liens])
        self.assertAlmostEqual(
            recon.total(LR.FIRST, LR.SECOND, LR.OTHER), 480000, delta=1
        )

    def test_a_gap_bigger_than_the_second_keeps_the_rest_as_another_property(self):
        credit = dict(self.CREDIT, mortgage_overall_balance=680107)
        recon = LR.reconcile(self.TITLE, credit, AS_OF)
        other = [l for l in recon.liens if l.role == LR.OTHER]
        self.assertEqual(len(other), 1)
        self.assertAlmostEqual(other[0].balance, 200107, delta=1)


PARTIAL_CLAIM = title(
    lien(43983, "2022-07-01", "VA", "Second", True, 330),
    lien(556635, "2020-07-31", "VA", "First", True),
)
PARTIAL_CLAIM_CREDIT = {
    "mortgage_overall_balance": 534252,
    "mortgage_highest_balance": 490269,
    "original_loan_amount": 556635,
    "original_loan_date": "20200731",
}


def reading(recon):
    return (
        roles(recon),
        [l.amount for l in recon.released],
        [(l.role, round(l.balance)) for l in recon.unverified],
    )


class EveryFeasibleReading(SimpleTestCase):
    """The gap and the bureau's home equity both fit the partial claim's band."""

    def readings(self):
        return LR.interpretations(
            PARTIAL_CLAIM,
            PARTIAL_CLAIM_CREDIT,
            datetime.date(2026, 1, 13),
            home_equity=37958,
        )

    def test_each_unit_the_junior_can_take_and_none_is_a_reading(self):
        first = ("first", 490269, "credit_highest")
        self.assertEqual(
            [reading(r) for r in self.readings()],
            [
                # The gap is the partial claim; home equity is unverified ...
                ([first, ("second", 43983, "credit_gap")], [], [("heloc", 37958)]),
                # ... or a line on the house the title does not show yet.
                (
                    [
                        first,
                        ("second", 43983, "credit_gap"),
                        ("heloc", 37958, "credit_home_equity"),
                    ],
                    [],
                    [],
                ),
                # Home equity is the partial claim; the gap is another property's.
                (
                    [
                        first,
                        ("second", 37958, "credit_home_equity"),
                        ("other_property", 43983, "credit_gap"),
                    ],
                    [],
                    [],
                ),
                # The partial claim was repaid and never released (home equity both ways).
                (
                    [first, ("other_property", 43983, "credit_gap")],
                    [43983],
                    [("heloc", 37958)],
                ),
                (
                    [
                        first,
                        ("other_property", 43983, "credit_gap"),
                        ("heloc", 37958, "credit_home_equity"),
                    ],
                    [43983],
                    [],
                ),
            ],
        )

    def test_the_greedy_pick_is_one_of_them(self):
        cases = [
            (CARLSBAD, CARLSBAD_CREDIT, AS_OF, {}),
            (
                PARTIAL_CLAIM,
                PARTIAL_CLAIM_CREDIT,
                datetime.date(2026, 1, 13),
                {"home_equity": 37958},
            ),
            (
                TypedSecondIsTheBureauGap.TITLE,
                TypedSecondIsTheBureauGap.CREDIT,
                AS_OF,
                {},
            ),
        ]
        for t, credit, as_of, kw in cases:
            greedy = reading(LR.reconcile(t, credit, as_of, **kw))
            self.assertIn(
                greedy,
                [reading(r) for r in LR.interpretations(t, credit, as_of, **kw)],
            )

    def test_a_lien_the_title_shows_closed_cannot_be_left_repaid(self):
        # The 150,000 first was refinanced after the file: put back as of the file's
        # date, its release recorded. Nothing on the file fits it, so no reading holds.
        t = title(
            lien(500000, "2026-05-01", "VA", "First", True),
            lien(150000, "2024-01-10", "VA", "First", False),
            lien(400000, "2020-06-01", "VA", "First", True),
        )
        credit = {
            "mortgage_overall_balance": 360000,
            "mortgage_highest_balance": 360000,
            "original_loan_amount": 400000,
            "original_loan_date": "20200601",
        }
        as_of = datetime.date(2026, 1, 13)
        self.assertEqual(LR.interpretations(t, credit, as_of), [])
        self.assertEqual(LR.bound([], lambda r: 0), (None, True))
        # The greedy pick keeps it owed, balance unknown, for the rep (pid 581 on the backtest).
        greedy = LR.reconcile(t, credit, as_of)
        self.assertEqual(greedy.released, [])
        self.assertIn(("second", 0, "unknown"), roles(greedy))
        self.assertIsNone(greedy.liens[-1].balance)
        self.assertIn("title_lien_without_credit_balance", greedy.flags)
        # With a gap its size, the one reading has it owed.
        credit["mortgage_overall_balance"] = 505000
        [only] = LR.interpretations(t, credit, as_of)
        self.assertIn(("second", 145000, "credit_gap"), roles(only))
        self.assertEqual(only.released, [])

    def test_liens_sharing_no_unit_are_separate_components(self):
        edges = {"a": ["gap"], "b": ["he"], "c": ["he", "rev"], "d": []}
        self.assertEqual(
            LR._components(["a", "b", "c", "d"], edges), [["a"], ["b", "c"], ["d"]]
        )
        b, c = (
            LR.TitleLien.from_entry(lien(50000, d, "LOC", "Second", True))
            for d in ("2022-01-01", "2023-01-01")
        )
        self.assertEqual(
            list(LR._matchings([b, c], {b: ["he"], c: ["he"]}, set())),
            [{b: "he"}, {c: "he"}, {}],
        )


class LeastFavorableBound(SimpleTestCase):
    # Cash to the borrower falls as more debt sits on the subject for the new loan to pay.
    cash = staticmethod(lambda r: 600000 - r.total(LR.FIRST, LR.HELOC, LR.SECOND))

    def readings(self):
        return EveryFeasibleReading.readings(self)

    def test_the_figure_is_its_least_favorable_reading_and_split_tiers_need_verification(
        self,
    ):
        # Subject debt 534,252 / 572,210 / 528,227 / 490,269 / 528,227: the worst
        # reading counts the unverified home equity as a line on the house.
        self.assertEqual(
            LR.bound(self.readings(), self.cash, [50000, 100000]), (27790, True)
        )

    def test_one_tier_releases_without_verification(self):
        self.assertEqual(
            LR.bound(self.readings(), self.cash, [10000, 150000]), (27790, False)
        )

    def test_the_patent_bands_are_no_offer_then_250_and_500_a_month(self):
        # Readings stand in as plain numbers here: the figure is the reading.
        same = lambda r: r
        self.assertEqual(LR.bound([-5, -1], same), (-5, False))  # no offer either way
        self.assertEqual(LR.bound([-1, 0], same), (-1, True))
        self.assertEqual(LR.bound([249, 250], same), (249, True))
        self.assertEqual(LR.bound([250, 499], same), (250, False))
        self.assertEqual(LR.bound([499, 500], same), (499, True))


class ExportOfDeducedStatuses(SimpleTestCase):
    USER = __import__("types").SimpleNamespace(
        address="1 MAIN ST", city="X", state="CA", zip_code="92010"
    )
    FS = __import__("types").SimpleNamespace(home_market_value=Decimal("900000"))

    def doc(self, recon, as_of):
        return master_mismo.document(recon, self.USER, self.FS, as_of, "bureau")

    def test_a_lien_repaid_but_never_released_is_a_zero_liability_off_the_subject(
        self,
    ):
        t = title(
            lien(381650, "2020-12-23", "VA", "First", True),
            lien(378000, "2020-02-19", "VA", "Second", True),
        )
        credit = {
            "mortgage_overall_balance": 333574,
            "mortgage_highest_balance": 333574,
            "original_loan_amount": 381650,
            "original_loan_date": "20210105",
        }
        as_of = datetime.date(2026, 1, 13)
        doc = self.doc(LR.reconcile(t, credit, as_of), as_of)
        [released] = doc["released"]
        self.assertEqual(
            (
                released["status"],
                released["balance"],
                released["lienPriority"],
                released["securedBySubjectProperty"],
            ),
            ("SatisfiedReleaseNotRecorded", 0.0, "SecondLien", False),
        )
        xml = master_mismo.to_xml(doc)
        root = ET.fromstring(xml)
        ns = {"m": master_mismo.MISMO_NS}
        self.assertEqual(len(root.findall("m:LIABILITIES/m:LIABILITY", ns)), 2)
        self.assertEqual(xml.count("<LiabilityExclusionIndicator>true<"), 1)
        # Only the owed first is associated with the subject.
        self.assertEqual(xml.count("ASSET_IsAssociatedWith_LIABILITY"), 1)
        self.assertIn(
            "<OwnedPropertyLienUPBAmount>333574.0</OwnedPropertyLienUPBAmount>", xml
        )

    def test_another_propertys_mortgage_is_priority_other_not_secured(self):
        t = title(lien(792787, "2024-01-03", "VA", "First", True))
        credit = {
            "mortgage_overall_balance": 1338761,
            "mortgage_highest_balance": 787874,
            "original_loan_amount": 792787,
            "original_loan_date": "20240112",
        }
        as_of = datetime.date(2024, 10, 7)
        doc = self.doc(LR.reconcile(t, credit, as_of), as_of)
        other = doc["mortgages"][1]
        self.assertEqual(
            (other["lienPriority"], other["securedBySubjectProperty"]),
            ("Other", False),
        )
        xml = master_mismo.to_xml(doc)
        self.assertIn("<LienPriorityType>Other</LienPriorityType>", xml)
        self.assertIn(
            "<LienPriorityTypeOtherDescription>NotSecuredBySubjectProperty<", xml
        )
        self.assertEqual(xml.count("ASSET_IsAssociatedWith_LIABILITY"), 1)
