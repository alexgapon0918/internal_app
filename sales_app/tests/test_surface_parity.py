"""Every number identical on every surface (sales_app/surface_parity.py).

Eight clients, written to the test database the way a soft pull leaves them,
and every surface rendered through its real view. A printed figure that
differs from the engine's, at the precision the surface printed, fails the
test with the surface, the figure, and both values.

The 365707-style file is the one test_one_quote_debt_rule mocks: the same
balances, written as rows here (financial_status holds the ticked totals, the
unticked accounts are SoftPullEntry rows), so the checker reads it exactly as
it reads a production client.
"""

import csv
import importlib.util
import io
import json
import os
import tempfile
from datetime import date
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TestCase, override_settings

from sales_app import dscr_book, surface_parity, views
from sales_app.client_types import (
    LEVEL_DSCR,
    LEVEL_FHA,
    LEVEL_HELOC,
    LEVEL_IRRRL,
    LEVEL_VA_CASHOUT,
)
from sales_app.management.commands import check_surface_parity as surface_parity_command
from sales_app.management.commands.seed_dscr_demo_clients import CLIENTS as DSCR_CLIENTS
from sales_app.management.commands.seed_dscr_demo_clients import Command as SeedDscr
from sales_app.models import (
    BaseRate,
    FhaCalculation,
    FinancialMetrics,
    FinancialStatus,
    SoftPullEntry,
    Users,
)
from sales_app.tests.test_ssp_figures_396 import UNTICKED_BALANCE, UNTICKED_PAYMENT

# 365707's file (test_ssp_figures_396._her_file), by column.
HER_FILE = dict(
    home_market_value=425_000,
    property_taxes=7_374,
    purchase_date="01/08/2016",
    purchase_price=300_000,
    monthly_payment=6_016,
    current_balances=163_000,
    non_mortgage_heloc_balances=163_000,
    mortgage_overall_balance=212_000,
    original_loan_amount=260_000,
    mortgage_highest_balance=212_000,
    mortgage_monthly_payment=2_012,
    mortgage_highest_payment=2_012,
    original_loan_date="20160801",
    mortgage_current_rate=D("7.78"),
    mortgage_term_length=360,
    resolving_debt=70_000,
    resolving_debt_monthly_payment=1_500,
    installment_debt=38_000,
    installment_debt_wo_student_loan=38_000,
    installment_total_monthly_payment=1_104,
    auto_loan_total_balance=55_000,
    auto_loan_max_payment=1_400,
    new_term_with_goodloan=360,
    homeowners_insurance_annual=1_500,
)

BASE_RATES = {
    "cashout": "0.06250",
    "irrrl": "0.05750",
    "fha": "0.06250",
    "heloc": "0.08000",
    "dscr": "0.07250",
    "conventional": "0.06500",
    "purchase": "0.06500",
    "cashout_general": "0.06750",
}


# The ticked accounts behind financial_status's totals, as the soft-pull page
# lists them: (category, balance, payment).
TICKED_ROWS = (
    ("mortgage", 212_000, 2_012),
    ("revolving", 70_000, 1_500),
    ("installment", 38_000, 1_104),
    ("auto_loan", 55_000, 1_400),
)
BUREAU_DTI = 35


def _client(name, level, fico=760, unticked=False, fha=False, **columns):
    user = Users.objects.create(
        first_name="Parity",
        last_name=name.title(),
        email=f"parity-{name}@example.com",
        phone_number="2025550100",
        birth_date="197001",
        address="1 Test St",
        city="Testville",
        state="MD",
        zip_code="20745",
        fico=fico,
    )
    if fha:
        # The pipeline's FHA row: its presence is the FHA flag (MIP, UFMIP).
        # Written before financial_status, whose save caches the saving.
        FhaCalculation.objects.create(
            user_id=user.user_id,
            loan_type="FHA",
            county_name="Prince George's",
            fha_limit=D("524225"),
            ufmip_amount=D("5950"),
            monthly_mip=D("155.83"),
            annual_mip_rate=D("0.0055"),
            loan_capped=False,
            limit_year=date.today().year,
            base_loan_amount=D("340000"),
            new_offered_loan_amount=D("345950"),
        )
    fs = FinancialStatus.objects.create(
        user=user,
        created_at=date.today(),
        data_as_of=date.today(),
        level=level,
        **{**HER_FILE, **columns},
    )
    for category, balance, payment in TICKED_ROWS:
        SoftPullEntry.objects.create(
            user_id=user.user_id,
            user_fin_id=fs.financial_status_id,
            category=category,
            balance_amount=balance,
            payment_amount=payment,
            ownership="personal",
            lender="Ticked",
            flag_for_including=True,
        )
    # The bureau's DTI, which the engine backs income out of.
    FinancialMetrics.objects.create(
        user=user, created_date=date.today(), debt_to_income=BUREAU_DTI
    )
    if unticked:
        SoftPullEntry.objects.create(
            user_id=user.user_id,
            user_fin_id=fs.financial_status_id,
            category=SoftPullEntry.Category.REVOLVING,
            balance_amount=UNTICKED_BALANCE,
            payment_amount=UNTICKED_PAYMENT,
            ownership="personal",
            lender="Kept Card",
            flag_for_including=False,
        )
    # As the soft-pull save does after writing rows (update_financial_status_
    # from_soft_pull): the save is what refreshes the client list's figures.
    fs.save()
    return user.user_id


def _dscr_client():
    user = SeedDscr()._seed(DSCR_CLIENTS[0])
    Users.objects.filter(pk=user.user_id).update(
        fico=760, birth_date="197001", city="Columbus", state="OH", zip_code="43221"
    )
    fs = FinancialStatus.objects.get(user_id=user.user_id)
    for column, value in dict(
        purchase_date="01/05/2018",
        purchase_price=380_000,
        original_loan_amount=320_000,
        original_loan_date="20180501",
        property_taxes=6_200,
        homeowners_insurance_annual=1_400,
        # The personal debts the seed writes as soft-pull rows, as the
        # soft-pull save totals them (business debts stay out).
        monthly_payment=2_740,
        current_balances=49_600,
        non_mortgage_heloc_balances=49_600,
        resolving_debt=18_400,
        resolving_debt_monthly_payment=552,
        auto_loan_total_balance=31_200,
        auto_loan_max_payment=689,
        data_as_of=date.today(),
    ).items():
        setattr(fs, column, value)
    fs.save()  # through the signal, so the client list's cached saving is current
    return user.user_id


FIXTURES = {
    # name: (builder, level)
    "ticked_unticked": (
        lambda: _client("unticked", LEVEL_FHA, unticked=True),
        LEVEL_FHA,
    ),
    "fha_mip": (lambda: _client("fha", LEVEL_FHA, fha=True), LEVEL_FHA),
    "va_cashout": (
        lambda: _client(
            "va",
            LEVEL_VA_CASHOUT,
            va_benefit_used_before="yes",
            va_funding_fee_exempt="no",
        ),
        LEVEL_VA_CASHOUT,
    ),
    "irrrl": (
        lambda: _client(
            "irrrl",
            LEVEL_IRRRL,
            va_loan_date="20230301",
            original_loan_date="20230301",
            mortgage_current_rate=D("7.875"),
        ),
        LEVEL_IRRRL,
    ),
    "heloc": (lambda: _client("heloc", LEVEL_HELOC), LEVEL_HELOC),
    "dscr": (_dscr_client, LEVEL_DSCR),
    "rate_override": (lambda: _client("override", LEVEL_VA_CASHOUT), LEVEL_VA_CASHOUT),
    "blank_fico": (lambda: _client("nofico", LEVEL_FHA, fico=None), LEVEL_FHA),
}

# How many figures the checker must read off each main surface for the
# 365707-style file; a floor, so a template rewrite that hides them fails.
MIN_FIGURES_READ = {
    "portal": 8,
    "fifteen_year": 3,
    "soft_pull": 5,
    "client_list": 2,
    "book": 25,
    "short_book": 15,
    "customer_pdf": 12,
    "one_pagers": 10,
    "rebuttals": 10,
    "second_letter": 2,
    "third_letter": 1,
    "fourth_letter": 3,
    "fifth_letter": 1,
    "email": 3,
    "mailer_row": 10,
}

# Disagreements the checker found on the base branch, each with the template
# or view that prints the other number. The test fails on any real mismatch
# NOT listed here (a new drift) and on any listed one that has gone (fixed:
# delete its line). (fixture, surface, figure) -> where and why.
_SOFT_PULL_TOTALS = (
    "templates/soft_pull.html:1377,1425,1829,1842 print views.py:8667-8677, "
)
_UNTICKED = (
    _SOFT_PULL_TOTALS + "which sum ticked rows only: the unticked $991/mo is missing"
)
_DSCR_BUSINESS = _SOFT_PULL_TOTALS + "which add business debts the engine keeps out"
_DSCR_SCENARIO = (
    "sales_app/dscr.py:1034 (benefits_overview) prices the max-cash scenario; "
    "the dashboard's Existing Plan vs. GoodLoan (partials/dscr_projection.html:182) "
    "the debt-payoff one"
)
# Rounding-only mismatches (a number within one printed unit, or 0.1%, of the
# engine's) are what sales_app/figures.py (round-once, #573) removes. Until it
# lands they are reported, not failed; once it has, they fail like any other.
ROUND_ONCE_LANDED = importlib.util.find_spec("sales_app.figures") is not None
# #571 (DSCR: one plan on every DSCR surface) adds dscr_book.plan_context.
DSCR_PLAN_LANDED = hasattr(dscr_book, "plan_context")
LANDED = {"round_once"} if ROUND_ONCE_LANDED else set()
LANDED |= {"dscr_plan"} if DSCR_PLAN_LANDED else set()

KNOWN_REAL = {
    ("ticked_unticked", "soft_pull", "current_total_payment"): _UNTICKED,
    ("ticked_unticked", "soft_pull", "current_total_balance"): _UNTICKED,
    ("ticked_unticked", "soft_pull", "non_mortgage_balance"): _UNTICKED,
    ("ticked_unticked", "soft_pull", "non_mortgage_payment"): _UNTICKED,
    ("rate_override", "client_list", "monthly_savings"): (
        "views.py:3920 _set_file_base_rate does not refresh "
        "cached_monthly_savings, which the list prints (views.py:1623); "
        "fixed on fix/savings-cache-base-rate"
    ),
    ("irrrl", "soft_pull", "current_total_payment"): (
        _SOFT_PULL_TOTALS + "which take the mortgage row's P&I; the engine's "
        "current payment carries escrow"
    ),
    ("irrrl", "book", "goodloan_term_years"): (
        "templates/pdf_book.html:2519 prints years SAVED "
        "(termReductionWithSavingsAppliedToRemainingTerm) as 'debt-free in N years'"
    ),
    ("dscr", "portal", "dscr_payments_goodloan"): _DSCR_SCENARIO,
    ("dscr", "portal", "dscr_cash_flow_goodloan"): _DSCR_SCENARIO,
    ("dscr", "soft_pull", "current_total_payment"): _DSCR_BUSINESS,
    ("dscr", "soft_pull", "current_total_balance"): _DSCR_BUSINESS,
    ("dscr", "soft_pull", "non_mortgage_balance"): _DSCR_BUSINESS,
    ("dscr", "soft_pull", "non_mortgage_payment"): _DSCR_BUSINESS,
    ("dscr", "book", "dscr_cash_available"): (
        "templates/pdf_book.html:1130 prints totalAvailableCashOut (the home) "
        "for a DSCR client; portal and dashboard print the portfolio's"
    ),
    ("dscr", "short_book", "dscr_cash_available"): (
        "templates/partials/short_book/equity_tax_effective_pages.html:235, "
        "as the book"
    ),
    ("dscr", "dscr_book", "dscr_cash_available"): (
        "sales_app/dscr_book.py:1061 cash_in_hand is after payoffs and closing "
        "costs; the dashboard's cash available is before"
    ),
    ("dscr", "dscr_book", "dscr_cash_flow_now"): (
        "sales_app/dscr_book.py:773 subtracts PITIA and personal debt; the "
        "dashboard subtracts door payments and every debt, business included"
    ),
    ("dscr", "dscr_book", "dscr_cash_flow_goodloan"): (
        "sales_app/dscr_book.py:773-776, as cash flow today"
    ),
}

# The branch whose landing fixes each listed disagreement. Once it is in, the
# entry leaves KNOWN below, so the list shrinks by itself in whichever order
# they merge -- and a fix that did not hold fails as a new disagreement.
_SOFT_PULL_KEYS = (
    "current_total_payment",
    "current_total_balance",
    "non_mortgage_balance",
    "non_mortgage_payment",
)
RESOLVED_BY = {
    **{("ticked_unticked", "soft_pull", k): {"round_once"} for k in _SOFT_PULL_KEYS},
    ("irrrl", "soft_pull", "current_total_payment"): {"round_once"},
    ("irrrl", "book", "goodloan_term_years"): {"round_once"},
    # The soft pull's totals: #573 prints the engine's, #571 drops business
    # debts from them -- either fixes the DSCR fixture's.
    **{("dscr", "soft_pull", k): {"round_once", "dscr_plan"} for k in _SOFT_PULL_KEYS},
    ("dscr", "portal", "dscr_payments_goodloan"): {"dscr_plan"},
    ("dscr", "portal", "dscr_cash_flow_goodloan"): {"dscr_plan"},
    ("dscr", "book", "dscr_cash_available"): {"dscr_plan"},
    ("dscr", "short_book", "dscr_cash_available"): {"dscr_plan"},
    ("dscr", "dscr_book", "dscr_cash_available"): {"dscr_plan"},
    ("dscr", "dscr_book", "dscr_cash_flow_now"): {"dscr_plan"},
    ("dscr", "dscr_book", "dscr_cash_flow_goodloan"): {"dscr_plan"},
}
# Rounding-level disagreements that survive round-once (checked on a merge of
# #572 + #573 + #571): a second computation, not the display layer.
KNOWN_ROUNDING = {
    ("irrrl", "client_list", "monthly_savings"): (
        "the list prints cached_monthly_savings (views.py:1623, written by the "
        "save signal's ticked-only run): $812 beside the page's $813"
    ),
}
KNOWN = {
    key: why
    for key, why in KNOWN_REAL.items()
    if not RESOLVED_BY.get(key, set()) & LANDED
}


DUMP = os.environ.get("PARITY_DUMP")


def _describe(finding, fixture):
    return (
        f"{fixture} / {finding.surface} / {finding.figure}: printed "
        f"{finding.printed!r}, engine {finding.expected} ({finding.classification})"
        f"\n    ...{finding.context}..."
    )


@override_settings(SECURE_SSL_REDIRECT=False)
class EveryFigureOnEverySurfaceTests(TestCase):
    databases = ["default", "for_auth"]

    @classmethod
    def setUpTestData(cls):
        for client_type, rate in BASE_RATES.items():
            BaseRate.objects.update_or_create(
                client_type=client_type, defaults={"base_rate": D(rate)}
            )
        cls.ids = {name: build() for name, (build, _level) in FIXTURES.items()}
        # The client page's own path for a rep's rate (the "Base Rate" box).
        views._set_file_base_rate(cls.ids["rate_override"], 0.055, "parity-test")
        cls.results = {
            name: surface_parity.check_client(cls.ids[name])[1] for name in FIXTURES
        }

    def _findings(self, classification=None):
        for fixture, results in self.results.items():
            for surface, findings in results.items():
                if isinstance(findings, surface_parity.Refused):
                    continue
                for finding in findings:
                    if classification in (None, finding.classification):
                        yield fixture, finding

    def test_no_surface_disagrees_with_the_engine(self):
        new = [
            _describe(finding, fixture)
            for fixture, finding in self._findings("real")
            if (fixture, finding.surface, finding.figure) not in KNOWN
        ]
        self.assertEqual(new, [], "\n" + "\n".join(new))

    def test_known_disagreements_are_still_there(self):
        """A listed disagreement that no longer occurs was fixed: delete it."""
        seen = {
            (fixture, finding.surface, finding.figure)
            for fixture, finding in self._findings("real")
        }
        self.assertEqual(sorted(set(KNOWN) - seen), [])

    def test_rounding_once_leaves_nothing_to_round(self):
        rounding = [
            _describe(finding, fixture)
            for fixture, finding in self._findings("rounding-only")
            if (fixture, finding.surface, finding.figure) not in KNOWN_ROUNDING
        ]
        if not ROUND_ONCE_LANDED:
            self.skipTest(
                f"{len(rounding)} rounding-only mismatches; enforced once "
                "sales_app/figures.py lands"
            )
        self.assertEqual(rounding, [], "\n" + "\n".join(rounding))
        seen = {
            (fixture, finding.surface, finding.figure)
            for fixture, finding in self._findings("rounding-only")
        }
        self.assertEqual(sorted(set(KNOWN_ROUNDING) - seen), [])

    def test_every_surface_renders_for_every_fixture(self):
        refused = [
            f"{fixture} / {surface}: {result}"
            for fixture, results in self.results.items()
            for surface, result in results.items()
            if isinstance(result, surface_parity.Refused)
        ]
        self.assertEqual(refused, [])

    def test_the_checker_reads_every_figure_somewhere(self):
        """Copy changes can make a label stop matching, and a checker that
        reads nothing passes everything. Each figure is read at least once."""
        read = {finding.figure for _fixture, finding in self._findings()}
        self.assertEqual(sorted(set(surface_parity.FIGURES_BY_NAME) - read), [])

    def test_the_mailer_export_carries_numbers_not_formatted_text(self):
        """Round-once exports raw numbers only (rates as fractions); before it,
        the effective rate leaves as "1.93%"."""
        if not ROUND_ONCE_LANDED:
            self.skipTest("enforced once sales_app/figures.py lands")
        for fixture, user_id in self.ids.items():
            with self.subTest(fixture=fixture), surface_parity.read_only():
                row = surface_parity._mailer_row(user_id)
                self.assertEqual(surface_parity.formatted_strings(row), [])

    def test_the_main_surfaces_are_read(self):
        """The 365707-style file: each main surface yields figures."""
        results = self.results["ticked_unticked"]
        for surface, floor in MIN_FIGURES_READ.items():
            with self.subTest(surface=surface):
                self.assertGreaterEqual(len(results[surface]), floor)

    def test_the_command_writes_ids_and_figures_only(self):
        ids = [self.ids["ticked_unticked"], self.ids["rate_override"]]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "parity.csv")
            with self.assertRaisesMessage(CommandError, "disagree with the engine"):
                call_command(
                    "check_surface_parity",
                    "--user-ids",
                    *map(str, ids),
                    "--surfaces",
                    "portal",
                    "client_list",
                    "soft_pull",
                    "--output",
                    str(path),
                    # Every row, agreeing ones too: with the client list's
                    # column reading the engine (#575), the 365707-style file
                    # has no disagreement left on these surfaces.
                    "--all",
                    stdout=io.StringIO(),
                )
            text = path.read_text()
        rows = list(csv.DictReader(io.StringIO(text)))
        self.assertEqual({int(r["user_id"]) for r in rows}, set(ids))
        self.assertIn(
            (str(self.ids["rate_override"]), "client_list", "monthly_savings", "real"),
            {
                (r["user_id"], r["surface"], r["figure"], r["classification"])
                for r in rows
            },
        )
        # Ids and figures only: no client name (every fixture is "Parity ...").
        self.assertNotIn("Parity", text)

    def test_dump(self):
        """PARITY_DUMP=<dir>: every finding as TSV, plus the data-figure hook
        plan (the source of sales_app/data/surface_parity_hooks.json)."""
        if not DUMP:
            self.skipTest("set PARITY_DUMP to a directory")
        Path(DUMP).mkdir(parents=True, exist_ok=True)
        rows = [
            [
                fixture,
                f.surface,
                f.figure,
                f.printed,
                str(f.expected),
                f.classification,
                f.label,
                f.context,
            ]
            for fixture, f in self._findings()
        ]
        Path(DUMP, "findings.tsv").write_text(
            "".join("\t".join(row) + "\n" for row in rows)
        )
        plan = surface_parity.hook_plan(f for _fixture, f in self._findings())
        Path(DUMP, "hooks.json").write_text(json.dumps(plan, indent=1) + "\n")


def _page(text):
    return f"<html><body><div>{text}</div><script>var x = '$1';</script></body></html>"


class TheCheckerItselfTests(SimpleTestCase):
    """The reader and the comparison, on hand-written pages."""

    CALC = {
        "totalMonthlyPayment": 7007.0,
        "newTotalMonthlyPayment": 5052.159,
        "totalMonthlySavingsWithTaxes": 1954.84,
        "newRateGoodLoan": 0.0625,
        "estimatedAPR": 0.06641,
        "totalAvailableCashOut": 163000.0,
        "newMortgagePaymentGoodLoan": 2832.94,
    }

    def _check(self, text):
        return surface_parity.check_surface("page", _page(text), self.CALC)

    def test_a_drifted_figure_fails_loudly(self):
        (finding,) = self._check("Monthly payments Now $7,100.00")
        self.assertEqual(finding.figure, "current_total_payment")
        self.assertEqual(finding.classification, "real")
        self.assertEqual(finding.printed, "$7,100.00")
        self.assertEqual(finding.expected, D("7007.0"))

    def test_each_surface_is_compared_at_its_own_precision(self):
        for text in (
            "Monthly payments Now $7,007.00",
            "$7,007 TOTAL CURRENT MONTHLY PAYMENTS",
        ):
            with self.subTest(text=text):
                (finding,) = self._check(text)
                self.assertTrue(finding.ok, finding)

    def test_rounding_only_is_told_apart(self):
        (finding,) = self._check("$1,954 Saved Every Month")
        self.assertEqual(finding.classification, "rounding-only")

    def test_abbreviated_and_percent_figures(self):
        (cash,) = self._check("Cash Available $163K May access")
        self.assertTrue(cash.ok)
        rate, apr = self._check(
            "Interest Rate Estimated APR 7.78% 6.25 % 6.64 % -1.53%"
        )
        self.assertEqual((rate.figure, rate.ok), ("new_rate", True))
        self.assertEqual((apr.figure, apr.ok), ("apr", True))

    def test_an_equation_minus_is_not_a_negative_figure(self):
        (finding,) = self._check("- $2,833 GOODLOAN PAYMENT -")
        self.assertTrue(finding.ok, finding)
        self.assertEqual(surface_parity.parse_printed("$-1,203").value, D("-1203"))

    def test_scripts_and_comments_are_not_read(self):
        page = "<div>x</div><!-- Monthly payments Now $1.00 --><script>Monthly payments Now $1.00</script>"
        self.assertEqual(surface_parity.check_surface("page", page, self.CALC), [])

    def test_a_data_figure_hook_wins_over_the_label(self):
        page = (
            '<p>Monthly payments Now <span data-figure="current_total_payment">'
            "$7,007</span></p>"
        )
        (finding,) = surface_parity.check_surface("page", page, self.CALC)
        self.assertEqual(finding.label, "data-figure")
        self.assertTrue(finding.ok)

    def test_no_engine_value_is_a_real_mismatch(self):
        (finding,) = surface_parity.check_surface(
            "page", _page("Monthly payments Now $7,007.00"), {}
        )
        self.assertEqual(finding.classification, "real")


class TheCommandRefusesARemoteDatabaseTests(SimpleTestCase):
    def test_without_allow_prod(self):
        with patch.object(
            surface_parity_command.prod_guard, "remote_hosts", return_value=["db.rds"]
        ), patch.dict(os.environ, {"ALLOW_PROD": ""}):
            with self.assertRaisesMessage(CommandError, "ALLOW_PROD=1"):
                call_command("check_surface_parity", "--user-ids", "1")
