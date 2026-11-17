"""An FHA client's new loan amount must follow their CURRENT debts.

Reported 2026-09-22 against client 356150: *"when we click cash available or
even second mortgage, it does not move the payment, only moved it by dollar."*

`fha_calculations` is written once by the pipeline and never again -- the sales
app has no writer for it. The overlay in `UserFinancialStatus` replaced the
derived loan amount with that frozen `new_offered_loan_amount`, so for an FHA
client every downstream figure (new payment, payment reduction, cash available,
LTV, rate) was pinned to a snapshot. 356150's row was built 2026-06-24 and her
soft pull ran 2026-09-21, 89 days later: adding a $195,000 second mortgage moved
her new payment by $0.00 and her payment reduction by $1.00 -- the $1 being the
placeholder payment the rep typed on the row, passing through the only path
still connected.

These tests pin the loan to the pipeline's OWN rule applied to current data:
base = derived loan (debt x 1.04, LTV-capped), capped again at the county
1-unit limit, then + 1.75% UFMIP financed on top. That rule is not invented --
`base_loan_amount x 1.0175 = new_offered_loan_amount` holds for all 17,126 FHA
rows in production, and `base_loan_amount / 1.04` reconciles to within $1 of
`all_balances - student_loan_balance` for 16,169 of them.
"""

from contextlib import contextmanager
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from sales_app.services import (
    FHA_UFMIP_RATE,
    UserFinancialStatus,
    annual_percentage_rate,
    calculate_payment_without_escrow,
    fha_loan_amount_is_derived_for,
    new_loan_amount,
)


class _FakeFhaRow:
    """Stand-in for the managed=False FhaCalculation row."""

    def __init__(self, *, new_offered_loan_amount, fha_limit, monthly_mip=213.12):
        self.new_offered_loan_amount = new_offered_loan_amount
        self.fha_limit = fha_limit
        self.monthly_mip = monthly_mip
        self.ufmip_amount = 0
        self.county_name = "WILLIAMSON COUN"
        self.loan_capped = False
        self.base_loan_amount = 0


@contextmanager
def _mocked_db(fha_row=None, property_value=None, derive=True):
    """Same shape as test_quoted_terms._mocked_db, plus the FHA row.

    `derive` defaults True: the recompute is allow-listed per client while it
    rolls out, and the allow-listed path is what most of these tests pin.
    """
    with patch("sales_app.services.FinancialMetrics") as mock_fm:
        mock_fm.objects.filter.return_value.values_list.return_value.order_by.return_value = (
            []
        )
        with patch("sales_app.services.FhaCalculation") as mock_fha:
            mock_fha.objects.filter.return_value.first.return_value = fha_row
            with patch(
                "sales_app.services.soft_pull_heloc_totals_from_entries",
                return_value=None,
            ):
                with patch(
                    "sales_app.services.property_estimated_value",
                    return_value=property_value,
                ):
                    with patch(
                        "sales_app.services.fha_loan_amount_is_derived_for",
                        return_value=derive,
                    ):
                        with patch(
                            "sales_app.services.get_base_rate", return_value=0.0675
                        ):
                            with patch(
                                "sales_app.services.get_cpi_data_for_year",
                                return_value={},
                            ):
                                yield


# Her real prod shape (financial_status 347160, read-only 2026-09-22), with the
# hand-added $195,000 second mortgage left out so tests can add it themselves.
HOME_VALUE = 1_000_000
STALE_FHA_LOAN = 520_437.57  # what the pipeline froze on 2026-06-24
COUNTY_LIMIT = 1_029_250.0  # TN187 Williamson, 1 unit, 2026


def _fha_data(extra_revolving=0, revolving_payment=3_273):
    """`extra_revolving` adds debt the way a soft-pull save does.

    total_non_mortgage() takes min(aggregate, sum-of-parts), so raising only the
    revolving column moves nothing -- update_financial_status_from_soft_pull
    rewrites the aggregate (current_balances / non_mortgage_heloc_balances) and
    the category column together, and the fixture has to do the same or it is
    testing a state production never produces.
    """
    revolving = 113_821 + extra_revolving
    non_mortgage_aggregate = 292_511 + extra_revolving
    data = [0] * 53
    data[0] = 356150
    data[1] = "Catherine"
    data[2] = "Trujillo"
    data[4] = "catherine@example.com"
    data[6] = "196909"
    data[11] = 651  # fico
    data[12] = 347160
    data[13] = 356150
    data[15] = HOME_VALUE
    data[17] = 3535  # property taxes / yr
    data[20] = 8033  # total monthly payment
    data[21] = non_mortgage_aggregate  # current (non-mortgage) balances
    data[22] = non_mortgage_aggregate
    data[23] = 302_898  # mortgage overall balance
    data[24] = 382_839  # original loan amount
    data[26] = 302_898  # mortgage highest balance
    data[27] = 2381
    data[28] = 2381
    data[29] = "20210505"
    data[31] = 3.10  # current rate
    data[32] = 360
    data[34] = revolving
    data[35] = revolving_payment
    data[38] = 107_171  # installment
    data[39] = 107_171  # installment without student
    data[40] = 1023
    data[43] = 71_519  # auto
    data[44] = 1355
    data[46] = 77_565  # student balance (not consolidated by default)
    data[47] = 0
    data[48] = 360  # new term
    data[50] = 3  # LEVEL_FHA
    data[51] = 0  # homeowners insurance / yr
    return data


def _derived_base(ufs, home_value=HOME_VALUE):
    """The loan the generic (non-FHA) rule produces for this client."""
    base, _cost, _leftover = new_loan_amount(
        total_current_debt=float(ufs.total_current_balance),
        mortgage_balance=float(ufs.financial_data.get("mortgageHighestBalance") or 0),
        level=3,
        home_value=home_value,
    )
    return base


class FhaLoanAmountFollowsCurrentDebtTests(SimpleTestCase):
    def test_loan_amount_is_derived_not_the_frozen_pipeline_value(self):
        """The stale new_offered_loan_amount must not be used verbatim."""
        row = _FakeFhaRow(
            new_offered_loan_amount=STALE_FHA_LOAN, fha_limit=COUNTY_LIMIT
        )
        with _mocked_db(fha_row=row):
            ufs = UserFinancialStatus(_fha_data())

        expected = _derived_base(ufs) * (1 + FHA_UFMIP_RATE)
        self.assertAlmostEqual(ufs.new_loan_amount, expected, places=2)
        self.assertNotAlmostEqual(ufs.new_loan_amount, STALE_FHA_LOAN, places=2)

    def test_base_is_capped_at_the_county_limit_with_ufmip_on_top(self):
        """UFMIP is allowed above the max base loan, so the cap is on the base."""
        row = _FakeFhaRow(new_offered_loan_amount=STALE_FHA_LOAN, fha_limit=400_000.0)
        with _mocked_db(fha_row=row):
            ufs = UserFinancialStatus(_fha_data())

        self.assertAlmostEqual(
            ufs.new_loan_amount, 400_000.0 * (1 + FHA_UFMIP_RATE), places=2
        )

    def test_adding_debt_raises_the_new_payment(self):
        """The reported bug: more debt to consolidate must cost more per month."""
        row = _FakeFhaRow(
            new_offered_loan_amount=STALE_FHA_LOAN, fha_limit=COUNTY_LIMIT
        )
        with _mocked_db(fha_row=row):
            before = UserFinancialStatus(_fha_data()).to_dict()["calculatedData"]
        with _mocked_db(fha_row=row):
            after = UserFinancialStatus(_fha_data(extra_revolving=195_000)).to_dict()[
                "calculatedData"
            ]

        self.assertGreater(
            after["newPaymentGoodLoanNoEscrow"],
            before["newPaymentGoodLoanNoEscrow"] + 100,
        )

    def test_adding_debt_lowers_cash_available(self):
        """Cash available rose with debt while the loan was frozen.

        $100,000 rather than the reported $195,000: since ISA-08 FHA is capped
        at 80% LTV, and $195,000 more would push this $1M home past the
        $800,000 ceiling. Past it the loan stops growing and the rest becomes
        leftover debt -- which totalAvailableCashOut still counts as cleared
        (true of every 80% product; a separate question from this ticket).
        """
        row = _FakeFhaRow(
            new_offered_loan_amount=STALE_FHA_LOAN, fha_limit=COUNTY_LIMIT
        )
        with _mocked_db(fha_row=row):
            before = UserFinancialStatus(_fha_data()).to_dict()["calculatedData"]
        with _mocked_db(fha_row=row):
            after = UserFinancialStatus(_fha_data(extra_revolving=100_000)).to_dict()[
                "calculatedData"
            ]

        self.assertLess(after["totalAvailableCashOut"], before["totalAvailableCashOut"])

    def test_a_quote_still_beats_the_fha_overlay(self):
        """Regression guard for EXSTNGIMPL quoted terms (PR #327)."""
        row = _FakeFhaRow(
            new_offered_loan_amount=STALE_FHA_LOAN, fha_limit=COUNTY_LIMIT
        )
        with _mocked_db(fha_row=row):
            ufs = UserFinancialStatus(
                _fha_data(), quoted_loan_amount=525_000, quoted_rate=7.375
            )

        self.assertAlmostEqual(ufs.new_loan_amount, 525_000.0, places=2)

    def test_a_quoted_fha_loan_carries_its_premiums(self):
        """Salvador, 2026-10-19: MIP always counts, quotes included. The quote
        is the financed lien; its base is the quote less the 1.75% UFMIP, and
        both premiums come from that base, into the payment and the APR."""
        row = _FakeFhaRow(
            new_offered_loan_amount=STALE_FHA_LOAN, fha_limit=COUNTY_LIMIT
        )
        with _mocked_db(fha_row=row):
            ufs = UserFinancialStatus(
                _fha_data(), quoted_loan_amount=525_000, quoted_rate=7.375
            )

        base = 525_000 / (1 + FHA_UFMIP_RATE)
        self.assertAlmostEqual(ufs.fha_ufmip, 525_000 - base, places=2)
        self.assertIsNotNone(ufs.fha_annual_mip_rate)
        self.assertAlmostEqual(
            ufs.fha_monthly_mip, round(base * ufs.fha_annual_mip_rate / 12, 2), places=2
        )
        pi_only = calculate_payment_without_escrow(0.07375, 525_000, 360)
        self.assertAlmostEqual(
            ufs.new_payment_without_escrow, pi_only + ufs.fha_monthly_mip, places=2
        )
        # Both premiums count: higher than the same loan's APR with only the 4%
        # closing costs and no MIP.
        no_premium_apr = annual_percentage_rate(525_000 - base * 0.04, pi_only, 360)
        self.assertGreater(ufs.apr, no_premium_apr)

    def test_ltv_excludes_the_financed_ufmip(self):
        """FHA determines LTV on the BASE loan, not the financed balance.

        pipeline/common/fha/calculator.py: "The MIP rate and LTV were determined
        on the BASE loan ... (UFMIP excluded from LTV, per FHA)." Counting UFMIP
        pushed 356150 over 100% LTV against her $836,000 vendor value, and hands
        calculate_new_rate()'s 0.5% above-90% surcharge to any client whose base
        sits in the ~1.75% band just under that threshold.
        """
        row = _FakeFhaRow(
            new_offered_loan_amount=STALE_FHA_LOAN, fha_limit=COUNTY_LIMIT
        )
        with _mocked_db(fha_row=row, property_value=836_000):
            ufs = UserFinancialStatus(_fha_data())

        base = ufs.new_loan_amount / (1 + FHA_UFMIP_RATE)
        self.assertAlmostEqual(ufs.new_ltv, base / 836_000.0, places=6)

    def test_client_off_the_allowlist_keeps_the_pipeline_figure(self):
        """Rollout guard: only allow-listed clients get the derived amount.

        Recomputing for everyone would restate 3,638 of the 17,126 FHA clients'
        loan amounts (3,418 down, 220 up) -- client-facing quotes that also went
        out on their book and mailer. The fix lands on 356150 first; widening is
        FHA_DERIVE_LOAN_AMOUNT_USER_IDS, not a code change.
        """
        row = _FakeFhaRow(
            new_offered_loan_amount=STALE_FHA_LOAN, fha_limit=COUNTY_LIMIT
        )
        with _mocked_db(fha_row=row, derive=False):
            ufs = UserFinancialStatus(_fha_data())

        self.assertAlmostEqual(ufs.new_loan_amount, STALE_FHA_LOAN, places=2)

    def test_non_fha_client_is_untouched(self):
        """No FHA row -> no UFMIP, no county cap, exactly as before."""
        with _mocked_db(fha_row=None):
            ufs = UserFinancialStatus(_fha_data())

        self.assertAlmostEqual(ufs.new_loan_amount, _derived_base(ufs), places=2)


class FhaDeriveAllowlistTests(SimpleTestCase):
    """Who gets the recomputed amount, driven by settings rather than code.

    356150 is the client the bug was reported on and the only FHA client in the
    book with a soft pull. Widening the rollout is a settings change; "__all__"
    turns it on for every FHA client at once.
    """

    @override_settings(FHA_DERIVE_LOAN_AMOUNT_USER_IDS=[356150])
    def test_listed_client_is_derived(self):
        self.assertTrue(fha_loan_amount_is_derived_for(356150))

    @override_settings(FHA_DERIVE_LOAN_AMOUNT_USER_IDS=[356150])
    def test_other_clients_are_not(self):
        self.assertFalse(fha_loan_amount_is_derived_for(360793))

    @override_settings(FHA_DERIVE_LOAN_AMOUNT_USER_IDS=[356150])
    def test_string_ids_still_match(self):
        """user_id arrives as a string from some positional paths."""
        self.assertTrue(fha_loan_amount_is_derived_for("356150"))

    @override_settings(FHA_DERIVE_LOAN_AMOUNT_USER_IDS="__all__")
    def test_all_sentinel_turns_it_on_for_everyone(self):
        self.assertTrue(fha_loan_amount_is_derived_for(999999))

    @override_settings(FHA_DERIVE_LOAN_AMOUNT_USER_IDS=[])
    def test_empty_list_disables_it(self):
        self.assertFalse(fha_loan_amount_is_derived_for(356150))

    @override_settings(FHA_DERIVE_LOAN_AMOUNT_USER_IDS=[356150])
    def test_missing_user_id_is_not_derived(self):
        self.assertFalse(fha_loan_amount_is_derived_for(None))


class VendorHomeValueTests(SimpleTestCase):
    """The Pre-Fi property record beats financial_status.home_market_value.

    356150's financial_status carries $1,000,000 -- an exact multiple of 100k,
    true of only 578 of 229,064 rows -- while her Pre-Fi property record, pulled
    2026-09-21, says $836,000. Cash available is (max_ltv - ltv) x home value,
    so the placeholder was inflating it by roughly $164,000.
    """

    def test_vendor_value_is_preferred_when_present(self):
        row = _FakeFhaRow(
            new_offered_loan_amount=STALE_FHA_LOAN, fha_limit=COUNTY_LIMIT
        )
        with _mocked_db(fha_row=row, property_value=836_000):
            ufs = UserFinancialStatus(_fha_data())

        self.assertAlmostEqual(
            float(ufs.financial_data["homeMarketValue"]), 836_000.0, places=2
        )

    def test_stored_value_used_when_no_vendor_record(self):
        row = _FakeFhaRow(
            new_offered_loan_amount=STALE_FHA_LOAN, fha_limit=COUNTY_LIMIT
        )
        with _mocked_db(fha_row=row, property_value=None):
            ufs = UserFinancialStatus(_fha_data())

        self.assertAlmostEqual(
            float(ufs.financial_data["homeMarketValue"]), float(HOME_VALUE), places=2
        )

    def test_vendor_value_feeds_cash_available(self):
        row = _FakeFhaRow(
            new_offered_loan_amount=STALE_FHA_LOAN, fha_limit=COUNTY_LIMIT
        )
        with _mocked_db(fha_row=row, property_value=836_000):
            low = UserFinancialStatus(_fha_data()).to_dict()["calculatedData"]
        with _mocked_db(fha_row=row, property_value=None):
            high = UserFinancialStatus(_fha_data()).to_dict()["calculatedData"]

        self.assertLess(low["totalAvailableCashOut"], high["totalAvailableCashOut"])


# ISA-08. FHA consolidates debt, so it is a cash-out refinance, and HUD 4000.1
# caps an FHA cash-out at 80% LTV. The ticket's reference client: $380,000 of
# debt against a $400,000 home.
CAPPED_HOME_VALUE = 400_000
CASHOUT_CEILING = 0.8 * CAPPED_HOME_VALUE  # $320,000 base


def _fha_380k_on_400k(level=3, home_value=CAPPED_HOME_VALUE):
    """$300,000 mortgage + $80,000 of cards = $380,000 to consolidate."""
    data = _fha_data()
    data[15] = home_value
    data[21] = data[22] = 80_000  # non-mortgage aggregates
    data[23] = data[26] = 300_000  # mortgage balance
    data[24] = 320_000
    data[34] = 80_000  # revolving
    data[35] = 2_400
    data[38] = data[39] = data[40] = 0  # installment
    data[43] = data[44] = 0  # auto
    data[46] = 0  # student
    data[50] = level
    return data


class FhaCashoutLtvCapTests(SimpleTestCase):
    """The FHA base loan never exceeds 80% of the home (ISA-08)."""

    def _ufs(self, *, derive, row=None, level=3, home_value=CAPPED_HOME_VALUE):
        row = row or _FakeFhaRow(
            new_offered_loan_amount=380_000 * (1 + FHA_UFMIP_RATE),
            fha_limit=COUNTY_LIMIT,
        )
        row.base_loan_amount = 380_000
        with _mocked_db(fha_row=row, derive=derive):
            return UserFinancialStatus(
                _fha_380k_on_400k(level=level, home_value=home_value)
            )

    def test_the_fixture_is_the_ticket_client(self):
        ufs = self._ufs(derive=True)
        self.assertAlmostEqual(float(ufs.total_current_balance), 380_000, places=2)

    def test_derived_base_is_capped_at_80_percent(self):
        """$380k debt on a $400k home: base $320,000, UFMIP on top of it."""
        ufs = self._ufs(derive=True)
        self.assertAlmostEqual(
            ufs.new_loan_amount, CASHOUT_CEILING * (1 + FHA_UFMIP_RATE), places=2
        )
        self.assertAlmostEqual(
            ufs.fha_ufmip, CASHOUT_CEILING * FHA_UFMIP_RATE, places=2
        )
        self.assertAlmostEqual(ufs.new_ltv, 0.8, places=6)

    def test_derived_excess_goes_to_leftover_debt(self):
        """$320,000 is lent, $307,692.31 of it to debt: $72,307.69 stays."""
        ufs = self._ufs(derive=True)
        self.assertAlmostEqual(
            ufs.leftover_debt, 380_000 - CASHOUT_CEILING / 1.04, places=2
        )
        self.assertGreater(ufs.leftover_payment, 0)

    def test_pipeline_base_is_capped_too(self):
        """Most FHA clients keep the pipeline's frozen amount; it is capped as well.

        Frozen base $380,000 (95% LTV) -> $320,000; the $60,000 of loan it
        loses is $60,000 / 1.04 of debt left over, and UFMIP is charged on the
        capped base.
        """
        ufs = self._ufs(derive=False)
        self.assertAlmostEqual(
            ufs.new_loan_amount, CASHOUT_CEILING * (1 + FHA_UFMIP_RATE), places=2
        )
        self.assertAlmostEqual(
            ufs.leftover_debt, (380_000 - CASHOUT_CEILING) / 1.04, places=2
        )
        self.assertAlmostEqual(
            ufs.fha_ufmip, CASHOUT_CEILING * FHA_UFMIP_RATE, places=2
        )
        self.assertAlmostEqual(ufs.new_ltv, 0.8, places=6)

    def test_pipeline_base_under_the_cap_is_untouched(self):
        row = _FakeFhaRow(
            new_offered_loan_amount=300_000 * (1 + FHA_UFMIP_RATE),
            fha_limit=COUNTY_LIMIT,
        )
        with _mocked_db(fha_row=row, derive=False):
            row.base_loan_amount = 300_000
            ufs = UserFinancialStatus(_fha_380k_on_400k())
        self.assertAlmostEqual(
            ufs.new_loan_amount, 300_000 * (1 + FHA_UFMIP_RATE), places=2
        )
        self.assertEqual(ufs.leftover_debt, 0.0)

    def test_a_lower_county_limit_still_binds(self):
        row = _FakeFhaRow(
            new_offered_loan_amount=380_000 * (1 + FHA_UFMIP_RATE), fha_limit=300_000.0
        )
        ufs = self._ufs(derive=True, row=row)
        self.assertAlmostEqual(
            ufs.new_loan_amount, 300_000 * (1 + FHA_UFMIP_RATE), places=2
        )
        self.assertAlmostEqual(ufs.leftover_debt, 380_000 - 300_000 / 1.04, places=2)

    def test_a_va_borrower_with_an_fha_row_is_not_capped(self):
        """Levels 1-2 are VA products; the overlay already charges them no MIP."""
        ufs = self._ufs(derive=False, level=1)
        self.assertAlmostEqual(
            ufs.new_loan_amount, 380_000 * (1 + FHA_UFMIP_RATE), places=2
        )

    @override_settings(FHA_CASHOUT_LTV_CAP_ENABLED=False)
    def test_switching_the_cap_off_restores_the_old_sizing(self):
        derived = self._ufs(derive=True)
        self.assertGreater(
            derived.new_loan_amount / (1 + FHA_UFMIP_RATE), CASHOUT_CEILING + 1
        )
        pipeline = self._ufs(derive=False)
        self.assertAlmostEqual(
            pipeline.new_loan_amount, 380_000 * (1 + FHA_UFMIP_RATE), places=2
        )

    def test_no_home_value_does_not_offer_a_zero_loan(self):
        """80% of an unknown home is not $0. Sizing falls back until M11."""
        with self.assertLogs("sales_app.services", level="WARNING") as logs:
            base, _cost, _leftover = new_loan_amount(
                total_current_debt=380_000,
                mortgage_balance=300_000,
                level=3,
                home_value=0,
            )
        self.assertIn("FHA 80% LTV cap not applied", "\n".join(logs.output))
        self.assertGreater(base, 0)
        self.assertEqual(
            (base, _cost, _leftover),
            new_loan_amount(
                total_current_debt=380_000,
                mortgage_balance=300_000,
                level=1,
                home_value=0,
            ),
        )


class FhaCashoutCeilingWithoutAHomeValueTests(SimpleTestCase):
    def test_no_home_value_leaves_the_base_uncapped_and_logs_the_client(self):
        """A pipeline base with no home value to measure stays as it is."""
        row = _FakeFhaRow(
            new_offered_loan_amount=380_000 * (1 + FHA_UFMIP_RATE),
            fha_limit=COUNTY_LIMIT,
        )
        row.base_loan_amount = 380_000
        with self.assertLogs("sales_app.services", level="WARNING") as logs:
            with _mocked_db(fha_row=row, derive=False):
                ufs = UserFinancialStatus(_fha_380k_on_400k(home_value=0))
        self.assertAlmostEqual(
            ufs.new_loan_amount, 380_000 * (1 + FHA_UFMIP_RATE), places=2
        )
        self.assertIn(
            "FHA 80% LTV cap not applied for user 356150", "\n".join(logs.output)
        )


class FhaCashoutCapLeavesOtherLevelsAloneTests(SimpleTestCase):
    """Non-FHA levels size exactly as before (ISA-08)."""

    def test_generic_sizing_is_unchanged_for_every_other_level(self):
        # (level, expected base) for $380k debt / $300k mortgage / $400k home.
        expected = {
            1: 395_200.0,  # 100%: max(home, mortgage) = $400k, not binding
            2: 307_500.0,  # IRRRL: mortgage x 1.025, never capped
            5: 320_000.0,  # DSCR 80%
            6: 320_000.0,  # Conventional 80%
            8: 320_000.0,  # general cash-out 80%
        }
        for level, base in expected.items():
            with self.subTest(level=level):
                got, _cost, _leftover = new_loan_amount(
                    total_current_debt=380_000,
                    mortgage_balance=300_000,
                    level=level,
                    home_value=400_000,
                )
                self.assertAlmostEqual(got, base, places=2)

    def test_fha_level_is_now_capped_like_the_80_percent_products(self):
        got, _cost, leftover = new_loan_amount(
            total_current_debt=380_000,
            mortgage_balance=300_000,
            level=3,
            home_value=400_000,
        )
        self.assertAlmostEqual(got, 320_000.0, places=2)
        self.assertAlmostEqual(leftover, 380_000 - 320_000 / 1.04, places=2)
