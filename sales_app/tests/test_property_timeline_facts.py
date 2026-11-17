"""The eight-row two-source table (EXSTNGIMPL-47).

What these pin is mostly about honesty: that "only one source has this"
never renders as agreement, that a figure neither source gave never renders
as a conflict, and that the verdict shown here is the SAME verdict
reconcile reached -- one fact cannot have two answers on one page.
"""

from django.test import SimpleTestCase

from sales_app.property_timeline import facts as F
from sales_app.property_timeline.build import EVENT_KEYS


def event(**kw):
    base = {k: None for k in EVENT_KEYS}
    base["mine"] = True
    base.update(kw)
    return base


def timeline(events=None, **extra):
    base = {
        "owned_from": "2003-09-11",
        "properties_owned": 1,
        "linked_ids": [],
        "flags": [],
        "value_now": None,
        "balance_now": None,
        "events": events or [],
    }
    base.update(extra)
    return base


def findings(**extra):
    base = {"status": "agree", "findings": [], "deed_loan": None}
    base.update(extra)
    return base


def row(result, label):
    return next(f for f in result["facts"] if f["label"] == label)


class ShapeTests(SimpleTestCase):
    def test_the_table_has_the_mock_s_eight_rows_in_order(self):
        result = F.build_facts(timeline(), {}, findings())
        self.assertEqual(
            [f["label"] for f in result["facts"]],
            [
                "Purchase price",
                "Purchase date",
                "Original loan",
                "Balance owed",
                "Home value",
                "Interest rate",
                "Monthly payment",
                "Lender",
            ],
        )

    def test_every_row_carries_words_not_just_a_colour(self):
        """green/red alone fails deuteranopia -- the dot is never the only
        carrier of the verdict."""
        result = F.build_facts(timeline(), {}, findings())
        for f in result["facts"]:
            self.assertTrue(f["verdict_text"], f["label"])

    def test_nothing_known_is_never_a_conflict(self):
        result = F.build_facts(timeline(), {}, findings())
        self.assertEqual(result["conflicts"], 0)


class OneSidedTests(SimpleTestCase):
    """"Agree" and "only one source has this" are different answers."""

    def test_only_the_credit_file_is_not_agreement(self):
        result = F.build_facts(timeline(), {"purchase_price": 400000}, findings())
        self.assertEqual(row(result, "Purchase price")["verdict"], "credit_only")

    def test_only_the_deed_is_not_agreement(self):
        result = F.build_facts(
            timeline([event(kind="purchase", date="2003-09-11", amount=400000)]),
            {},
            findings(),
        )
        self.assertEqual(row(result, "Purchase price")["verdict"], "deed_only")

    def test_neither_source_is_its_own_answer(self):
        result = F.build_facts(timeline(), {}, findings())
        self.assertEqual(row(result, "Home value")["verdict"], "neither")

    def test_a_one_sided_row_is_not_counted_as_a_conflict(self):
        result = F.build_facts(timeline(), {"purchase_price": 400000}, findings())
        self.assertEqual(result["conflicts"], 0)


class MoneyTests(SimpleTestCase):
    def test_identical_money_agrees_exactly(self):
        result = F.build_facts(
            timeline([event(kind="purchase", date="2003-09-11", amount=400000)]),
            {"purchase_price": 400000},
            findings(),
        )
        fact = row(result, "Purchase price")
        self.assertEqual(fact["verdict"], "agree")
        self.assertEqual(fact["verdict_text"], "Agree, exactly")

    def test_a_modest_gap_is_named(self):
        """The mock's own row: $1,027,970 against $1,124,000 is 9% apart."""
        result = F.build_facts(
            timeline(value_now=1124000),
            {"home_market_value": 1027970},
            findings(),
        )
        fact = row(result, "Home value")
        self.assertEqual(fact["verdict"], "apart")
        self.assertEqual(fact["verdict_text"], "9% apart")

    def test_a_large_gap_is_just_a_conflict(self):
        """$56,000 against $362,051 is not "85% apart", it is another loan."""
        result = F.build_facts(
            timeline(balance_now=362051),
            {"mortgage_overall_balance": 611364},
            findings(),
        )
        self.assertEqual(row(result, "Balance owed")["verdict"], "conflict")

    def test_the_gap_is_measured_against_the_larger_figure(self):
        """So it cannot exceed 100% and means the same either way round."""
        a = F.build_facts(timeline(value_now=110), {"home_market_value": 100}, findings())
        b = F.build_facts(timeline(value_now=100), {"home_market_value": 110}, findings())
        self.assertEqual(
            row(a, "Home value")["verdict_text"], row(b, "Home value")["verdict_text"]
        )

    def test_a_real_zero_is_a_figure_not_a_missing_value(self):
        result = F.build_facts(
            timeline(balance_now=0), {"mortgage_overall_balance": 0}, findings()
        )
        self.assertEqual(row(result, "Balance owed")["verdict"], "agree")
        self.assertEqual(row(result, "Balance owed")["credit_display"], "$0")


class DateTests(SimpleTestCase):
    def test_the_same_day_agrees_exactly(self):
        result = F.build_facts(
            timeline([event(kind="purchase", date="2003-09-11", amount=1)]),
            {"purchase_date": "20030911", "purchase_price": 1},
            findings(),
        )
        self.assertEqual(row(result, "Purchase date")["verdict"], "agree")

    def test_a_near_date_says_how_near(self):
        """Signing vs booking. Saying "22 days apart" in the same breath as
        "Agree" is what stops a rep treating it as a discrepancy."""
        result = F.build_facts(
            timeline([event(kind="purchase", date="2003-09-11", amount=1)]),
            {"purchase_date": "20031003", "purchase_price": 1},
            findings(),
        )
        fact = row(result, "Purchase date")
        self.assertEqual(fact["verdict"], "near")
        self.assertEqual(fact["verdict_text"], "Agree — 22 days apart")

    def test_a_far_date_is_a_conflict_that_names_the_gap(self):
        result = F.build_facts(
            timeline([event(kind="purchase", date="2003-09-11", amount=1)]),
            {"purchase_date": "20100911", "purchase_price": 1},
            findings(),
        )
        fact = row(result, "Purchase date")
        self.assertEqual(fact["verdict"], "conflict")
        self.assertIn("days apart", fact["verdict_text"])

    def test_an_unreadable_date_is_not_a_conflict(self):
        result = F.build_facts(
            timeline([event(kind="purchase", date="2003-09-11", amount=1)]),
            {"purchase_date": "see file", "purchase_price": 1},
            findings(),
        )
        self.assertEqual(row(result, "Purchase date")["verdict"], "neither")


class TextTests(SimpleTestCase):
    def test_a_lender_present_but_blank_says_so(self):
        """An em dash reads as "not applicable"; this field IS applicable and
        empty, which is the hole the book email fell through."""
        result = F.build_facts(
            timeline(), {"lender": ""}, findings(deed_loan={"label": "Groves Capital"})
        )
        fact = row(result, "Lender")
        self.assertEqual(fact["credit_display"], "(blank)")
        self.assertEqual(fact["verdict"], "deed_only")

    def test_lender_comparison_ignores_case(self):
        result = F.build_facts(
            timeline(),
            {"lender": "groves capital"},
            findings(deed_loan={"label": "Groves Capital"}),
        )
        self.assertEqual(row(result, "Lender")["verdict"], "agree")


class ReconcileAgreementTests(SimpleTestCase):
    """One fact cannot have two answers on one page."""

    def _findings(self, verdict):
        return findings(
            findings=[
                {
                    "field": "original_loan_amount",
                    "deed": 362051,
                    "bureau": 56000,
                    "verdict": verdict,
                    "why": "",
                }
            ],
            deed_loan={"amount": 362051, "date": "2012-06-01", "label": "X"},
        )

    def test_the_original_loan_row_comes_from_reconcile_not_a_second_compare(self):
        """reconcile resolved WHICH loan; comparing again here could pick a
        different one and contradict the timeline above."""
        result = F.build_facts(timeline(), {"original_loan_amount": 56000},
                               self._findings("deed_wins"))
        fact = row(result, "Original loan")
        self.assertEqual(fact["verdict"], "conflict")
        self.assertEqual(fact["credit_display"], "$56,000")
        self.assertEqual(fact["deed_display"], "$362,051")

    def test_an_arbiter_win_is_still_a_conflict_to_a_reader(self):
        for verdict in ("deed_wins", "bureau_wins", "unresolved", "differ"):
            result = F.build_facts(timeline(), {}, self._findings(verdict))
            self.assertEqual(row(result, "Original loan")["verdict"], "conflict", verdict)

    def test_reconcile_agreement_is_agreement(self):
        result = F.build_facts(timeline(), {}, self._findings("agree"))
        self.assertEqual(row(result, "Original loan")["verdict"], "agree")

    def test_not_comparable_falls_back_to_the_one_sided_reading(self):
        result = F.build_facts(timeline(), {}, self._findings("not_comparable"))
        self.assertIn(
            row(result, "Original loan")["verdict"],
            ("credit_only", "deed_only", "neither"),
        )


class MonthlyPaymentTests(SimpleTestCase):
    def test_the_deed_never_has_a_payment_so_the_row_says_credit_file_only(self):
        result = F.build_facts(
            timeline(), {"mortgage_monthly_payment": 4127}, findings()
        )
        fact = row(result, "Monthly payment")
        self.assertEqual(fact["verdict"], "credit_only")
        self.assertEqual(fact["credit_display"], "$4,127")

    def test_it_reads_the_mortgage_payment_not_the_aggregate(self):
        """`monthly_payment` is the all-debts aggregate and has held
        $999,842. `mortgage_monthly_payment` is the one this row means."""
        result = F.build_facts(
            timeline(),
            {"monthly_payment": 999842, "mortgage_monthly_payment": 4127},
            findings(),
        )
        self.assertEqual(row(result, "Monthly payment")["credit_display"], "$4,127")
