"""Student loans are recorded but not consolidated unless a rep opts in."""

from decimal import Decimal

from django.test import SimpleTestCase, TestCase

from sales_app.models import FinancialStatus, Users
from sales_app.services import (
    VA_FUNDING_FEE_CASHOUT_DEFAULT,
    UserFinancialStatus,
    installment_debt_excluding_student,
    student_loan_consolidation,
)
from sales_app.tests.test_services import (
    _mock_user_financial_status_db_dependencies,
)
from sales_app.views import (
    _sort_nmb_subquery,
    _user_financial_status_named_fields,
    extract_financial_status_data,
)


class TestInstallmentDebtExcludingStudent(SimpleTestCase):
    """installment_debt means different things in the legacy and soft-pull regimes."""

    def test_legacy_regime_uses_the_net_column(self):
        # installment_debt INCLUDES the student loan; wo_student is the net figure.
        data = {
            "installmentDebt": 20000.0,
            "installmentDebtWoStudentDebt": 5000.0,
            "studentLoanBalance": 15000.0,
        }
        self.assertEqual(installment_debt_excluding_student(data), 5000.0)

    def test_soft_pull_regime_does_not_go_negative(self):
        # installment_debt is ALREADY net; subtracting student would give -12506.
        data = {
            "installmentDebt": 5000.0,
            "installmentDebtWoStudentDebt": 5000.0,
            "studentLoanBalance": 17506.0,
        }
        self.assertEqual(installment_debt_excluding_student(data), 5000.0)

    def test_all_installment_is_student_loan(self):
        # Production user 143895: the entire installment bucket is the student loan.
        data = {
            "installmentDebt": 564101.0,
            "installmentDebtWoStudentDebt": 0.0,
            "studentLoanBalance": 564101.0,
        }
        self.assertEqual(installment_debt_excluding_student(data), 0.0)

    def test_null_net_column_falls_back_to_subtraction(self):
        # 44 production rows have a NULL wo_student column, which reaches
        # services.py as 0 (views.py:1634-1636). The subtraction is correct there.
        data = {
            "installmentDebt": 20000.0,
            "installmentDebtWoStudentDebt": 0.0,
            "studentLoanBalance": 0.0,
        }
        self.assertEqual(installment_debt_excluding_student(data), 20000.0)

    def test_never_returns_negative(self):
        data = {
            "installmentDebt": 1000.0,
            "installmentDebtWoStudentDebt": 0.0,
            "studentLoanBalance": 90000.0,
        }
        self.assertEqual(installment_debt_excluding_student(data), 0.0)

    def test_negative_net_column_falls_back_to_subtraction(self):
        # 323 production rows have installment_debt_wo_student_loan ALREADY
        # negative in the database (a legacy data-quality artifact). `> 0` (not
        # `!= 0`) is what routes these away from returning that raw negative
        # value: they fall through to the subtraction below, which clamps at
        # zero. Changing the guard to `!= 0` would let this population through
        # unclamped and pass every other test in this file.
        data = {
            "installmentDebt": 1000.0,
            "installmentDebtWoStudentDebt": -500.0,
            "studentLoanBalance": 1500.0,
        }
        self.assertEqual(installment_debt_excluding_student(data), 0.0)

    def test_missing_keys_are_zero(self):
        self.assertEqual(installment_debt_excluding_student({}), 0.0)


class TestStudentLoanConsolidation(SimpleTestCase):
    """Excluded means 'not consolidated', never 'does not exist'."""

    DATA = {"studentLoanBalance": 564101.0, "studentLoanPayment": 214.0}

    def test_excluded_contributes_nothing(self):
        self.assertEqual(student_loan_consolidation(self.DATA, False), (0.0, 0.0))

    def test_included_contributes_balance_and_payment(self):
        self.assertEqual(
            student_loan_consolidation(self.DATA, True), (564101.0, 214.0)
        )

    def test_excluding_does_not_mutate_the_source_data(self):
        student_loan_consolidation(self.DATA, False)
        self.assertEqual(self.DATA["studentLoanBalance"], 564101.0)

    def test_missing_values_are_zero_when_included(self):
        self.assertEqual(student_loan_consolidation({}, True), (0.0, 0.0))


def _user_143895_data():
    """Production user 143895, the client that exposed the bug.

    $564,101 of student loans against an $808,000 home. Index map is documented
    in test_services.py near line 1841.
    """
    data = [0] * 53
    data[0] = 143895
    data[1] = "Student"
    data[2] = "Heavy"
    data[4] = "143895@example.com"
    data[6] = "197001"
    data[11] = 720
    data[12] = 139158
    data[13] = 143895
    data[15] = 808000      # homeMarketValue
    data[16] = 700000
    data[17] = 8000        # propertyTaxes
    data[18] = "201501"
    data[20] = 7403        # monthlyPayment
    data[21] = 327702      # currentBalances
    data[22] = 694506      # nonMortgageHelocBalances
    data[23] = 201813      # mortgageOverallBalance
    data[24] = 229042      # originalLoanAmount
    data[26] = 201813      # mortgageHighestBalance
    data[27] = 2443        # mortgageMonthlyPayment
    data[28] = 2443
    data[29] = "20150115"
    data[31] = 2.50        # mortgageCurrentRate
    data[32] = 306         # mortgageTermLength
    data[34] = 94153       # revolvingDebt
    data[35] = 3924        # revolvingDebtMonthlyPayment
    data[36] = 0
    data[38] = 564101      # installmentDebt (legacy regime: includes student)
    data[39] = 0           # installmentDebtWoStudentDebt
    data[40] = 0
    data[41] = 0
    data[43] = 31736       # autoLoanTotalBalance
    data[44] = 662
    data[45] = 374
    data[46] = 564101      # studentLoanBalance
    data[47] = 214         # studentLoanPayment
    data[48] = 360
    data[50] = 1           # level 1
    data[51] = 1500
    return data


class TestStudentLoanEffectOnSavings(SimpleTestCase):
    """The 143895 regression: a large student loan must not eat the offer."""

    def test_excluded_by_default_keeps_the_offer_intact(self):
        with _mock_user_financial_status_db_dependencies():
            u = UserFinancialStatus(_user_143895_data())
        self.assertAlmostEqual(u.non_mortgage_balance, 125889.0, places=2)
        self.assertEqual(u.leftover_debt, 0)
        self.assertLess(u.new_ltv, 0.5)
        self.assertGreater(u.monthly_savings_with_taxes, 4000.0)
        # Payment side of the gate: excluded means the student payment never
        # joins total_non_mortgage_payment / total_monthly_payment either.
        self.assertAlmostEqual(u.total_non_mortgage_payment, 4960.0, places=2)
        self.assertAlmostEqual(u.total_monthly_payment, 7403.0, places=2)

    def test_including_costs_the_borrower_thousands(self):
        """Consolidating this loan is materially worse for the borrower.

        This used to assert `monthly_savings_with_taxes < 0` outright, matching
        the real 143895 outcome (-$137.50). That does not hold under this
        suite's shared mock: _mock_user_financial_status_db_dependencies pins
        get_base_rate at a flat 5.75%, and at that rate the LTV/loan-size
        surcharges only push new_rate_goodloan to 6.5% -- cheap enough that
        this fixture nets *positive* ~$952/mo even with the loan included.
        Re-running with get_base_rate patched to 0.0775 (production's real
        cash-out base at the time) reproduces new_rate_goodloan == 0.085 --
        exactly the "worst LTV tier" 8.5% this bug report cites -- and the
        fixture goes negative (-$71/mo), the same direction as the real
        -$137.50. So the sign flip is real, but it is a function of the rate
        environment (base_rates is a live table), not of student-loan
        consolidation specifically. Pinning `< 0` here would make this a test
        of rate pricing that happens to fail whenever base rates move, not a
        test of the consolidation gate. Do not restore that assertion --
        instead pin the rate-independent invariant: including this loan costs
        the borrower thousands per month relative to excluding it, at any rate.
        """
        with _mock_user_financial_status_db_dependencies():
            excluded = UserFinancialStatus(_user_143895_data())
            included = UserFinancialStatus(
                _user_143895_data(), consolidate_student_loans=True
            )
        self.assertAlmostEqual(included.non_mortgage_balance, 689990.0, places=2)
        self.assertGreater(included.leftover_debt, 100000.0)
        # EXSTNGIMPL-384: the VA funding fee now counts INSIDE the LTV
        # ceiling (George via Salvador), so the base loan shrinks to make room
        # for it. The financed total still sits exactly on the ceiling -- that
        # is the invariant -- while new_ltv, which is deliberately measured on
        # the loan BEFORE the financed fee, is the ceiling discounted by the
        # fee rate. Pinned as that relationship rather than as 0.968054, so a
        # rate change does not fail a test about student-loan consolidation.
        home_value = float(included.financial_data.get("homeMarketValue") or 0)
        self.assertAlmostEqual(
            float(included.new_loan_amount) / home_value, 1.0, places=4
        )
        self.assertAlmostEqual(
            included.new_ltv,
            1.0 / (1.0 + VA_FUNDING_FEE_CASHOUT_DEFAULT),
            places=4,
        )
        self.assertGreater(
            excluded.monthly_savings_with_taxes - included.monthly_savings_with_taxes,
            3000.0,
        )
        # Payment side of the gate: pin both regimes so a revert of the
        # `+ _student_payment` gating in total_non_mortgage_payment can't
        # slip through unnoticed. (Reverting it to the old unconditional
        # `+ studentLoanPayment` still satisfies every other assertion in
        # this class -- these two lines are what actually catch it.)
        self.assertAlmostEqual(excluded.total_non_mortgage_payment, 4960.0, places=2)
        self.assertAlmostEqual(excluded.total_monthly_payment, 7403.0, places=2)
        self.assertAlmostEqual(included.total_non_mortgage_payment, 5174.0, places=2)
        self.assertAlmostEqual(included.total_monthly_payment, 7617.0, places=2)

    def test_raw_student_figures_survive_exclusion(self):
        """Excluded must never mean 'does not exist' -- the page still shows it."""
        with _mock_user_financial_status_db_dependencies():
            u = UserFinancialStatus(_user_143895_data())
        self.assertEqual(u.financial_data["studentLoanBalance"], 564101)
        self.assertEqual(u.financial_data["studentLoanPayment"], 214)
        self.assertFalse(u.financial_data["consolidateStudentLoans"])

    def test_install_balance_without_edu_is_never_negative(self):
        """services.py used to compute installmentDebt - studentLoanBalance directly."""
        data = _user_143895_data()
        data[38] = 5000    # soft-pull regime: already net of student
        data[39] = 5000
        data[46] = 17506
        with _mock_user_financial_status_db_dependencies():
            u = UserFinancialStatus(data)
        self.assertEqual(u.install_balance_without_edu, 5000.0)

    def test_null_wo_student_installment_reaches_non_mortgage_balance(self):
        """A legacy row with NULL wo_student must not drop its installment debt.

        total_non_mortgage used to be called with the raw data[39] column
        instead of install_balance_without_edu. For the 44 production rows
        where installment_debt_wo_student_loan is NULL (-> 0 by the time it
        reaches services.py) but studentLoanBalance is also 0, the old code
        passed 0 as the installment balance and the real, non-student
        installment debt vanished from the payoff -- understating the payoff
        and overstating savings, the wrong direction for a sales tool.

        Here installmentDebt=20000, installmentDebtWoStudentDebt=0,
        studentLoanBalance=0: installment_debt_excluding_student falls back to
        the subtraction (20000 - 0 = 20000), so install_balance_without_edu is
        20000, not 0. nonMortgageHelocBalances (data[22]) stays the fixture's
        694506, which is non-zero, so total_non_mortgage takes the `min`
        branch: min(694506, revolvingDebt(94153) + 20000 + autoLoan(31736))
        = min(694506, 145889) = 145889. No student loan is added on top since
        consolidate_student_loans defaults False. Expected non_mortgage_balance
        is therefore 145889.0 -- the $20,000 is present, not dropped.
        """
        data = _user_143895_data()
        data[38] = 20000   # installmentDebt: real, non-student installment debt
        data[39] = 0       # installmentDebtWoStudentDebt: NULL column -> 0
        data[46] = 0       # studentLoanBalance: none on this row
        with _mock_user_financial_status_db_dependencies():
            u = UserFinancialStatus(data)
        self.assertEqual(u.install_balance_without_edu, 20000.0)
        self.assertAlmostEqual(u.non_mortgage_balance, 145889.0, places=2)


class TestSortAnnotationMatchesCalculation(TestCase):
    """The list sort and the detail page must compute one non-mortgage balance.

    The expression diverged 2026-03-19 (49e230fc dropped the student
    subtraction from total_non_mortgage) and again 2026-07-16 (006643b9 added
    the balance back unconditionally). This class pins the expression back
    together. It does NOT test row selection: the annotation reads the newest
    financial_status row per user while get_user_financial_data reads the
    oldest -- a separate, pre-existing discrepancy tracked elsewhere.
    """

    # (label, installment_debt, wo_student, student, nmh, consolidate)
    CASES = [
        ("legacy excluded", 564101, 0, 564101, 694506, False),
        ("legacy included", 564101, 0, 564101, 694506, True),
        ("soft-pull excluded", 5000, 5000, 17506, 130000, False),
        ("soft-pull included", 5000, 5000, 17506, 130000, True),
        ("no nmh excluded", 20000, 5000, 15000, 0, False),
        ("no nmh included", 20000, 5000, 15000, 0, True),
        ("no student loan", 20000, 20000, 0, 145889, False),
        # The two populations where wo_student is NOT a usable net figure. Without
        # these the matrix certifies a parity it never tested: every case above has
        # either wo_student > 0 or installment_debt - student == 0, so both surfaces
        # agree by accident rather than because they implement the same rule.
        ("null wo_student", 20000, 0, 0, 0, False),            # 44 production rows
        ("negative wo_student", 5000, -12506, 17506, 0, False),  # 323 production rows
        # Real SQL NULL (not Decimal(0)) on the two columns that have their own
        # isnull branches -- Coalesce and Q(non_mortgage_heloc_balances__isnull)
        # are otherwise never exercised against an actual NULL. Both hold parity
        # today; they exist to catch a future refactor (e.g. `__gt=0` ->
        # `__gte=0`) that would make a real NULL match neither Case branch and
        # return NULL for the whole annotation while this matrix stayed green.
        ("real NULL wo_student", 20000, None, 0, 0, False),
        ("real NULL nmh", 20000, 5000, 15000, None, False),
    ]

    def _make(self, label, installment, wo_student, student, nmh, consolidate):
        def _dec(x):
            return None if x is None else Decimal(x)

        user = Users.objects.create(
            first_name="Parity",
            last_name="Case",
            email=f"parity-{label}@example.com",
        )
        fs = FinancialStatus.objects.create(
            user=user,
            created_at="2026-07-28",
            home_market_value=Decimal("808000.00"),
            resolving_debt=Decimal("94153.00"),
            installment_debt=_dec(installment),
            installment_debt_wo_student_loan=_dec(wo_student),
            auto_loan_total_balance=Decimal("31736.00"),
            student_loan_balance=_dec(student),
            student_loan_payment=Decimal("214.00"),
            non_mortgage_heloc_balances=_dec(nmh),
            mortgage_overall_balance=Decimal("201813.00"),
            consolidate_student_loans=consolidate,
            # Required (NOT NULL, no default); 360 to match _user_143895_data()'s
            # data[48], so _make stays the true ORM twin of that fixture.
            new_term_with_goodloan=360,
        )
        return user, fs

    def test_annotation_matches_services_for_every_regime(self):
        for label, installment, wo, student, nmh, consolidate in self.CASES:
            with self.subTest(case=label):
                user, fs = self._make(label, installment, wo, student, nmh, consolidate)

                # The views-layer wiring is otherwise untested end to end: every
                # other test constructs UserFinancialStatus with the keyword
                # already known. A typo in the getattr attribute string would
                # return False forever and look exactly like "not yet migrated".
                self.assertEqual(
                    _user_financial_status_named_fields(fs)["consolidate_student_loans"],
                    consolidate,
                )

                annotated = (
                    Users.objects.filter(pk=user.pk)
                    .annotate(nmb=_sort_nmb_subquery())
                    .values_list("nmb", flat=True)[0]
                )

                data = _user_143895_data()
                data[22] = nmh
                data[38] = installment
                data[39] = wo
                data[46] = student
                with _mock_user_financial_status_db_dependencies():
                    u = UserFinancialStatus(
                        data, consolidate_student_loans=consolidate
                    )

                self.assertAlmostEqual(
                    float(annotated),
                    float(u.non_mortgage_balance),
                    places=2,
                    msg=f"{label}: sort says {annotated}, detail says {u.non_mortgage_balance}",
                )

    def test_annotation_never_goes_negative(self):
        """398 production rows would go negative under the old subtraction.

        wo_student=0 (not >0) is required to actually reach the
        Greatest(..., Z) clamp; a positive wo_student takes the first `When`
        branch and never exercises it. Verified: the pre-fix annotation on
        this fixture returns -69111.00; the fixed one returns 125889.00.
        """
        user, _ = self._make("never negative", 5000, 0, 200000, 0, False)
        annotated = (
            Users.objects.filter(pk=user.pk)
            .annotate(nmb=_sort_nmb_subquery())
            .values_list("nmb", flat=True)[0]
        )
        self.assertGreaterEqual(float(annotated), 0.0)


class TestConsolidateStudentLoansPostHandling(SimpleTestCase):
    """An unchecked checkbox posts nothing, so absence is ambiguous without the marker."""

    def test_marker_absent_leaves_the_field_untouched(self):
        """A partial post must not silently clear a rep's opt-in."""
        result = extract_financial_status_data({})
        self.assertNotIn("consolidate_student_loans", result)

    def test_marker_present_and_box_ticked_sets_true(self):
        result = extract_financial_status_data({
            "consolidate_student_loans_present": "1",
            "consolidate_student_loans": "on",
        })
        self.assertIs(result["consolidate_student_loans"], True)

    def test_marker_present_and_box_unticked_sets_false(self):
        """The case field_mapping's `if not value: continue` could never express."""
        result = extract_financial_status_data({
            "consolidate_student_loans_present": "1",
        })
        self.assertIs(result["consolidate_student_loans"], False)
