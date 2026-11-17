"""Deed vs bureau. Every threshold here was measured, not chosen.

SimpleTestCase: reconcile() is a pure function. The "bureau" argument is a
plain dict, not a FinancialStatus instance, precisely so these tests need no
database -- the view does the attribute-to-dict conversion.
"""

from django.test import SimpleTestCase

from sales_app.property_timeline import reconcile


def timeline(events=None, **extra):
    base = {
        "owned_from": "2012-06-01",
        "properties_owned": 1,
        "linked_ids": [],
        "flags": [],
        "value_now": 700000,
        "balance_now": 400000,
        "events": events or [],
    }
    base.update(extra)
    return base


def loan(date, amount, kind="purchase_loan", open=True, label="Some Lender", **extra):
    event = {
        "date": date,
        "kind": kind,
        "amount": amount,
        "down": None,
        "label": label,
        "arms_length": None,
        "counterparty": None,
        "term": None,
        "loan_type": None,
        "interest_rate": None,
        "open": open,
        "maturity": None,
        "mine": True,
    }
    event.update(extra)
    return event


def bureau(**extra):
    base = {
        "original_loan_amount": None,
        "original_loan_date": None,
        "mortgage_overall_balance": None,
        "mortgage_current_rate": None,
        "mortgage_term_length": None,
        "lender": None,
        "purchase_price": None,
        "purchase_date": None,
        "heloc_balance": None,
        "second_mortgage_balance": None,
    }
    base.update(extra)
    return base


class OverallStatusTests(SimpleTestCase):
    def test_nothing_from_the_vendor_is_no_data_not_agreement(self):
        result = reconcile(timeline(), bureau(original_loan_amount=362051))
        self.assertEqual(result["status"], "no_data")

    def test_nothing_from_the_bureau_is_not_comparable_not_agreement(self):
        result = reconcile(timeline([loan("2012-06-20", 362051)]), bureau())
        self.assertEqual(result["status"], "not_comparable")

    def test_matching_sources_agree(self):
        result = reconcile(
            timeline([loan("2012-06-20", 362051)]),
            bureau(original_loan_amount=362051, original_loan_date="2012-06-25"),
        )
        self.assertEqual(result["status"], "agree")

    def test_conflicting_sources_differ(self):
        result = reconcile(
            timeline([loan("2012-06-20", 362051)]),
            bureau(original_loan_amount=56000, original_loan_date="2012-06-25"),
        )
        self.assertEqual(result["status"], "differ")

    def test_deed_events_with_no_liens_are_not_comparable(self):
        """Deed events exist (a sale), but none are liens -- _pick_deed_loan
        returns None and every field comparison is not_comparable."""
        result = reconcile(
            timeline([loan("2012-06-01", 700000, kind="purchase")]),
            bureau(original_loan_amount=362051),
        )
        self.assertEqual(result["status"], "not_comparable")


class DateToleranceTests(SimpleTestCase):
    """Deed = signing date, bureau = booking date, mean 18 days apart.

    Only 20 of 342 match to the day. 68% land inside 45 days. An equality
    comparator would flag 94% of the book as broken.
    """

    def test_a_thirty_day_gap_is_agreement(self):
        result = reconcile(
            timeline([loan("2012-06-01", 362051)]),
            bureau(original_loan_amount=362051, original_loan_date="2012-07-01"),
        )
        self.assertEqual(result["status"], "agree")

    def test_a_sixty_day_gap_is_a_finding(self):
        result = reconcile(
            timeline([loan("2012-06-01", 362051)]),
            bureau(original_loan_amount=362051, original_loan_date="2012-08-01"),
        )
        fields = {f["field"] for f in result["findings"]}
        self.assertIn("original_loan_date", fields)

    def test_an_unparseable_bureau_date_is_not_comparable_not_a_conflict(self):
        result = reconcile(
            timeline([loan("2012-06-01", 362051)]),
            bureau(original_loan_amount=362051, original_loan_date="see file"),
        )
        finding = next(f for f in result["findings"] if f["field"] == "original_loan_date")
        self.assertEqual(finding["verdict"], "not_comparable")

    def test_the_compact_vendor_date_form_is_compared_not_skipped(self):
        """"20120601.0" is a YYYYMMDD integer that went through a float.

        It was this test's own example of "unparseable" until 2026-09-18.
        That was a parser gap, not a fact about the data: the date is right
        there, and treating it as unreadable meant the page said "nothing to
        compare" for loans the two sources agree about exactly.
        """
        result = reconcile(
            timeline([loan("2012-06-01", 362051)]),
            bureau(original_loan_amount=362051, original_loan_date="20120601.0"),
        )
        finding = next(f for f in result["findings"] if f["field"] == "original_loan_date")
        self.assertEqual(finding["verdict"], "agree")

    def test_an_eight_digit_number_that_is_not_a_date_is_still_unreadable(self):
        """The compact form must not turn any 8 digits into a date."""
        result = reconcile(
            timeline([loan("2012-06-01", 362051)]),
            bureau(original_loan_amount=362051, original_loan_date="20121345"),
        )
        finding = next(f for f in result["findings"] if f["field"] == "original_loan_date")
        self.assertEqual(finding["verdict"], "not_comparable")


class MoneyTests(SimpleTestCase):
    """84.5% match to the dollar. A mismatch here is real."""

    def test_an_exact_amount_match_agrees(self):
        result = reconcile(
            timeline([loan("2012-06-20", 362051)]),
            bureau(original_loan_amount=362051),
        )
        finding = next(f for f in result["findings"] if f["field"] == "original_loan_amount")
        self.assertEqual(finding["verdict"], "agree")

    def test_a_dollar_off_is_a_conflict_not_a_rounding_allowance(self):
        result = reconcile(
            timeline([loan("2012-06-20", 362051)]),
            bureau(original_loan_amount=362050),
        )
        finding = next(f for f in result["findings"] if f["field"] == "original_loan_amount")
        self.assertNotEqual(finding["verdict"], "agree")

    def test_a_sub_dollar_difference_is_not_agreement(self):
        """int() truncation used to hide sub-dollar gaps: 362051.90 and
        362051.10 both floor to 362051 and reported "agree" despite an
        80-cent gap."""
        result = reconcile(
            timeline([loan("2012-06-20", 362051.90)]),
            bureau(original_loan_amount=362051.10),
        )
        finding = next(f for f in result["findings"] if f["field"] == "original_loan_amount")
        self.assertNotEqual(finding["verdict"], "agree")


class ArbiterTests(SimpleTestCase):
    """The tiebreak is a number NEITHER vendor supplied: the balance owed.

    An original loan cannot sit far below the balance still outstanding.
    Threshold 0.5. This took below-half-balance from 44 to 0.
    """

    def test_a_bureau_loan_far_below_the_balance_loses(self):
        result = reconcile(
            timeline([loan("2012-06-20", 362051)]),
            bureau(original_loan_amount=56000, mortgage_overall_balance=611364),
        )
        finding = next(f for f in result["findings"] if f["field"] == "original_loan_amount")
        self.assertEqual(finding["verdict"], "deed_wins")

    def test_a_deed_loan_far_below_the_balance_loses(self):
        result = reconcile(
            timeline([loan("2019-06-20", 15000)]),
            bureau(original_loan_amount=201699, mortgage_overall_balance=201699),
        )
        finding = next(f for f in result["findings"] if f["field"] == "original_loan_amount")
        self.assertEqual(finding["verdict"], "bureau_wins")

    def test_with_no_balance_there_is_no_arbiter_and_neither_wins(self):
        result = reconcile(
            timeline([loan("2012-06-20", 362051)]),
            bureau(original_loan_amount=56000),
        )
        finding = next(f for f in result["findings"] if f["field"] == "original_loan_amount")
        self.assertEqual(finding["verdict"], "unresolved")

    def test_both_plausible_against_the_balance_stays_unresolved(self):
        result = reconcile(
            timeline([loan("2012-06-20", 362051)]),
            bureau(original_loan_amount=350000, mortgage_overall_balance=300000),
        )
        finding = next(f for f in result["findings"] if f["field"] == "original_loan_amount")
        self.assertEqual(finding["verdict"], "unresolved")


class RateTests(SimpleTestCase):
    """Deeds carry eighths; mortgage_current_rate is Decimal(15,2)."""

    def test_six_three_seven_five_matches_six_three_eight(self):
        result = reconcile(
            timeline([loan("2012-06-20", 362051, interest_rate=6.375)]),
            bureau(original_loan_amount=362051, mortgage_current_rate=6.38),
        )
        finding = next(f for f in result["findings"] if f["field"] == "mortgage_rate")
        self.assertEqual(finding["verdict"], "agree")

    def test_a_zero_rate_is_unknown_never_zero_percent(self):
        """315 of 707 rows store the vendor's unknown as 0.000."""
        result = reconcile(
            timeline([loan("2012-06-20", 362051, interest_rate=0.0)]),
            bureau(original_loan_amount=362051, mortgage_current_rate=6.38),
        )
        finding = next(f for f in result["findings"] if f["field"] == "mortgage_rate")
        self.assertEqual(finding["verdict"], "not_comparable")
        self.assertIsNone(finding["deed"])

    def test_a_genuinely_different_rate_is_a_conflict(self):
        result = reconcile(
            timeline([loan("2012-06-20", 362051, interest_rate=3.25)]),
            bureau(original_loan_amount=362051, mortgage_current_rate=6.38),
        )
        finding = next(f for f in result["findings"] if f["field"] == "mortgage_rate")
        self.assertEqual(finding["verdict"], "differ")


class SecondLienTests(SimpleTestCase):
    """openMortgageBalance EXCLUDES second liens. Sum the open liens."""

    def test_open_liens_are_summed_not_read_from_balance_now(self):
        result = reconcile(
            timeline(
                [
                    loan("2007-05-04", 362051),
                    loan("2019-06-20", 156000, kind="second"),
                ],
                balance_now=362051,
            ),
            bureau(mortgage_overall_balance=611364),
        )
        self.assertEqual(result["open_liens_total"], 518051)

    def test_the_unexplained_residue_is_reported_not_hidden(self):
        """203954: $611,364 bureau vs $518,051 of deed liens."""
        result = reconcile(
            timeline(
                [
                    loan("2007-05-04", 362051),
                    loan("2019-06-20", 156000, kind="second"),
                ]
            ),
            bureau(mortgage_overall_balance=611364),
        )
        self.assertEqual(result["residue"], 93313)

    def test_a_closed_lien_is_not_counted(self):
        result = reconcile(
            timeline(
                [
                    loan("2007-05-04", 362051),
                    loan("2001-01-01", 99000, open=False),
                ]
            ),
            bureau(mortgage_overall_balance=362051),
        )
        self.assertEqual(result["open_liens_total"], 362051)

    def test_open_liens_are_reported_even_when_the_bureau_has_nothing_to_compare(self):
        """The deed telling us about $518,051 of open liens is a real fact
        worth showing a rep even when the credit file has nothing to
        compare it against -- "nothing to compare" must not be allowed to
        swallow data we actually have."""
        result = reconcile(
            timeline(
                [
                    loan("2007-05-04", 362051),
                    loan("2019-06-20", 156000, kind="second"),
                ]
            ),
            bureau(),
        )
        self.assertEqual(result["status"], "not_comparable")
        self.assertEqual(result["open_liens_total"], 518051)
        self.assertIsNone(result["residue"])

    def test_zero_open_liens_still_reports_the_whole_balance_as_residue(self):
        """None of the bureau's balance is explained by the deed -- the
        strongest Review Queue signal there is. Used to render as "no data"
        because a legitimate open_liens_total of 0 was folded into None by
        `sum(...) or None`."""
        result = reconcile(
            timeline([loan("2001-01-01", 99000, open=False)]),
            bureau(mortgage_overall_balance=611364),
        )
        self.assertEqual(result["open_liens_total"], 0)
        self.assertEqual(result["residue"], 611364)

    def test_a_negative_residue_is_returned_not_clamped(self):
        """Deed liens exceeding the bureau's balance can mean a stale
        bureau balance, or a deed lien already paid down. Report it as-is;
        the sign is the signal."""
        result = reconcile(
            timeline([loan("2007-05-04", 362051)]),
            bureau(mortgage_overall_balance=100000),
        )
        self.assertEqual(result["residue"], -262051)


class EntityResolutionTests(SimpleTestCase):
    """Resolve WHICH loan before comparing any field.

    Amount and date fail together 50 times and apart once. Comparing the
    bureau's loan against the wrong deed loan manufactures conflicts.
    """

    def test_the_bureau_loan_is_matched_to_the_nearest_dated_deed_loan(self):
        result = reconcile(
            timeline(
                [
                    loan("2007-05-04", 362051),
                    loan("2019-06-20", 280000, kind="refinance"),
                ]
            ),
            bureau(original_loan_amount=280000, original_loan_date="2019-07-01"),
        )
        self.assertEqual(result["status"], "agree")

    def test_a_purchase_loan_is_preferred_when_no_date_disambiguates(self):
        result = reconcile(
            timeline(
                [
                    loan("2007-05-04", 362051),
                    loan("2019-06-20", 280000, kind="refinance"),
                ]
            ),
            bureau(original_loan_amount=362051),
        )
        finding = next(f for f in result["findings"] if f["field"] == "original_loan_amount")
        self.assertEqual(finding["verdict"], "agree")

    def test_a_bureau_date_decades_from_any_deed_loan_falls_back_to_the_purchase_loan(self):
        """The nearest-by-date match has no bound of its own -- a bureau
        date decades away from every deed loan must not force a match onto
        whichever loan happens to be nearest in time."""
        result = reconcile(
            timeline(
                [
                    loan("2007-05-04", 362051),
                    loan("2019-06-20", 280000, kind="refinance"),
                ]
            ),
            bureau(original_loan_amount=362051, original_loan_date="1985-01-01"),
        )
        finding = next(f for f in result["findings"] if f["field"] == "original_loan_amount")
        self.assertEqual(finding["verdict"], "agree")

    def test_an_exact_amount_match_beats_a_same_day_second_lien(self):
        """Client 157683, the case that forced money ahead of date.

        A $100,000 HELOC recorded the very day the bureau names, against a
        $249,158 purchase loan matching the bureau's amount to the dollar.
        On date alone the HELOC wins, and the arbiter then announces that
        $100,000 cannot support the balance -- a conflict manufactured by
        comparing the right client's bureau figures against the wrong loan.

        Money matches exactly 84.5% of the time and dates only 20 times in
        342, so the exact amount is the stronger evidence and goes first.
        """
        result = reconcile(
            timeline(
                [
                    loan("2020-07-16", 249158),
                    loan("2024-02-02", 100000, kind="second"),
                ]
            ),
            bureau(
                original_loan_amount=249158,
                original_loan_date="20240202",
                mortgage_overall_balance=219865,
            ),
        )
        self.assertEqual(result["deed_loan"]["amount"], 249158)
        finding = next(f for f in result["findings"] if f["field"] == "original_loan_amount")
        self.assertEqual(finding["verdict"], "agree")

    def test_the_date_still_decides_when_no_amount_matches_exactly(self):
        """Money first does not mean date never. With no exact match the
        nearest dated lien is still the best entity evidence there is."""
        result = reconcile(
            timeline(
                [
                    loan("2007-05-04", 362051),
                    loan("2019-06-20", 280000, kind="refinance"),
                ]
            ),
            bureau(original_loan_amount=279000, original_loan_date="2019-07-01"),
        )
        self.assertEqual(result["deed_loan"]["amount"], 280000)

    def test_two_liens_of_the_same_amount_are_split_by_date(self):
        """A refinance for the identical amount is a real shape in the book."""
        result = reconcile(
            timeline(
                [
                    loan("2007-05-04", 280000),
                    loan("2019-06-20", 280000, kind="refinance"),
                ]
            ),
            bureau(original_loan_amount=280000, original_loan_date="20190701"),
        )
        self.assertEqual(result["deed_loan"]["date"], "2019-06-20")
