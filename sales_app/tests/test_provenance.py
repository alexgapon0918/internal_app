"""How much to trust each figure, and what a viewer is told about it.

EXSTNGIMPL-315. Pure dict-in/Provenance-out, so SimpleTestCase.
"""

from datetime import date
from decimal import Decimal as D

from django.test import SimpleTestCase, TestCase

from sales_app.models import FieldProvenance, FinancialStatus, Users

from sales_app import provenance
from sales_app.provenance import (
    ALL,
    ESTIMATED,
    FILE,
    RECORD,
    UNAVAILABLE,
    resolve,
    weakest,
)


class LabelsProtectTheSourceTests(SimpleTestCase):
    """George Kartozia, comment 17035: do not reveal where data came from.

    The colour carries the meaning internally; the words must not. This is
    the test that stops someone "helpfully" making a label more informative.
    """

    FORBIDDEN = (
        "credit",
        "bureau",
        "county",
        "deed",
        "public record",
        "property record",
        "experian",
        "realestate",
        "api",
        "vendor",
        "equifax",
        "transunion",
    )

    def test_no_label_names_a_source(self):
        for item in ALL:
            lowered = item.label.lower()
            for word in self.FORBIDDEN:
                self.assertNotIn(word, lowered, f"{item.key} label leaks a source")

    def test_the_two_received_sources_are_indistinguishable_in_words(self):
        """Different colours, same word. That is the whole IP compromise."""
        self.assertEqual(RECORD.label, FILE.label)
        self.assertNotEqual(RECORD.colour, FILE.colour)

    def test_meaning_is_internal_and_never_a_label(self):
        for item in ALL:
            self.assertNotEqual(item.meaning, item.label)

    def test_colours_match_the_supplied_design(self):
        """Sampled from colour change.png, 2026-08-18."""
        self.assertEqual(RECORD.colour, "#70C0A1")
        self.assertEqual(FILE.colour, "#4294F7")
        self.assertEqual(ESTIMATED.colour, "#E6B24C")

    def test_every_colour_is_distinct(self):
        colours = [item.colour for item in ALL]
        self.assertEqual(len(colours), len(set(colours)))


class WeakestTests(SimpleTestCase):
    def test_an_estimate_drags_a_computed_figure_down(self):
        self.assertIs(weakest(FILE, ESTIMATED), ESTIMATED)

    def test_all_sourced_stays_sourced(self):
        self.assertIs(weakest(RECORD, FILE), FILE)

    def test_nothing_known_is_not_treated_as_sourced(self):
        self.assertIs(weakest(), UNAVAILABLE)
        self.assertIs(weakest(None, None), UNAVAILABLE)

    def test_none_entries_are_ignored(self):
        self.assertIs(weakest(None, FILE), FILE)


class ResolveTests(SimpleTestCase):
    def data(self, **overrides):
        base = {
            "mortgageCurrentRate": 6.25,
            "mortgageOverallBalance": 300000,
            "propertyTaxes": 4200,
            "lender": "EXAMPLE BANK",
            "totalMonthlySavings": 412.50,
        }
        base.update(overrides)
        return base

    def test_a_credit_file_figure_is_sourced(self):
        self.assertIs(resolve("mortgageOverallBalance", self.data()), FILE)

    def test_a_field_we_say_nothing_about_gets_no_dot(self):
        self.assertIsNone(resolve("campaign", self.data()))

    def test_a_blank_value_is_not_available(self):
        self.assertIs(resolve("lender", self.data(lender="")), UNAVAILABLE)
        self.assertIs(resolve("lender", self.data(lender=None)), UNAVAILABLE)

    def test_zero_is_a_fact_not_a_blank(self):
        """A real zero balance is data. Only this ticket's own bugs made 0 mean
        'missing', and the fix was to stop doing that."""
        self.assertIs(resolve("revolvingDebt", self.data(revolvingDebt=0)), FILE)

    def test_a_deed_filled_lender_is_the_other_sourced_colour(self):
        got = resolve("lender", self.data(lender="X BANK", lenderSource="deed"))
        self.assertIs(got, RECORD)

    def test_property_taxes_are_ours_not_theirs(self):
        """The model calls them 'Estimated ... based on the region/state'."""
        self.assertIs(resolve("propertyTaxes", self.data()), ESTIMATED)

    def test_the_modelled_installment_payment_is_an_estimate(self):
        self.assertIs(
            resolve(
                "installmentEstimatedMonthlyPayment",
                self.data(installmentEstimatedMonthlyPayment=250),
            ),
            ESTIMATED,
        )


class InheritedProvenanceTests(SimpleTestCase):
    """George, comment 17036: "modeled figures should take the color".

    Computed figures live in calculatedData while their inputs live in
    financialData, so both dicts go in. Getting that wrong is not academic:
    with the inputs alone, every computed figure resolves to Not available
    and the inheritance rule never fires at all.
    """

    def data(self, **overrides):
        base = {
            "mortgageCurrentRate": 6.25,
            "mortgageOverallBalance": 300000,
            "mortgageMonthlyPayment": 1800,
            "propertyTaxes": 4200,
        }
        base.update(overrides)
        return base

    def calc(self, **overrides):
        base = {
            "paymentReduction": 412.50,
            "currentBlendedRate": 6.9,
            "totalMonthlySavingsWithTaxes": 500.00,
            "estimatedAnnualSalary": 96000,
        }
        base.update(overrides)
        return base

    def test_a_computed_figure_on_sound_inputs_is_sourced(self):
        got = resolve("paymentReduction", self.data(), calculated=self.calc())
        self.assertIs(got, FILE)

    def test_a_computed_figure_built_on_an_estimated_rate_is_an_estimate(self):
        """The 8,043 clients whose rate we invented. Every number derived
        from it is ours too, and must not look like reported data."""
        got = resolve(
            "paymentReduction",
            self.data(),
            exceptions={"mortgageCurrentRate": ESTIMATED},
            calculated=self.calc(),
        )
        self.assertIs(got, ESTIMATED)

    def test_the_tax_variant_is_an_estimate_for_everyone(self):
        """It is built on property taxes, which we model for every client."""
        got = resolve(
            "totalMonthlySavingsWithTaxes", self.data(), calculated=self.calc()
        )
        self.assertIs(got, ESTIMATED)

    def test_a_missing_input_does_not_promote_the_result(self):
        got = resolve(
            "paymentReduction",
            self.data(mortgageCurrentRate=None),
            calculated=self.calc(),
        )
        self.assertIs(got, UNAVAILABLE)

    def test_a_computed_figure_the_engine_did_not_produce_is_unavailable(self):
        got = resolve("paymentReduction", self.data(), calculated={})
        self.assertIs(got, UNAVAILABLE)

    def test_a_figure_named_estimated_is_one_whatever_fed_it(self):
        got = resolve("estimatedAnnualSalary", self.data(), calculated=self.calc())
        self.assertIs(got, ESTIMATED)


class PerClientExceptionTests(SimpleTestCase):
    def test_an_exception_beats_the_default(self):
        data = {"mortgageCurrentRate": 5.75}
        self.assertIs(resolve("mortgageCurrentRate", data), FILE)
        self.assertIs(
            resolve(
                "mortgageCurrentRate",
                data,
                exceptions={"mortgageCurrentRate": ESTIMATED},
            ),
            ESTIMATED,
        )

    def test_an_exception_cannot_resurrect_a_blank(self):
        """If we hold nothing, saying where it came from is meaningless."""
        got = resolve(
            "mortgageCurrentRate",
            {"mortgageCurrentRate": None},
            exceptions={"mortgageCurrentRate": ESTIMATED},
        )
        self.assertIs(got, UNAVAILABLE)

    def test_no_financial_data_yields_no_dot(self):
        self.assertIsNone(resolve("lender", None))


class RegistryDisagreementTests(SimpleTestCase):
    def test_three_fields_deliberately_contradict_the_registry(self):
        """registry.py calls these 'bureau'; the model's help_text calls them
        estimates. This module follows the help_text. If someone reconciles
        the two, this test says which way to go."""
        from sales_app.completeness.registry import FIELDS

        registry_source = {f.key: f.source for f in FIELDS}
        self.assertEqual(registry_source["property.taxes"], "bureau")
        self.assertEqual(registry_source["property.insurance"], "bureau")
        self.assertIs(provenance.FIELD_PROVENANCE["propertyTaxes"], ESTIMATED)
        self.assertIs(
            provenance.FIELD_PROVENANCE["homeownersInsuranceAnnual"], ESTIMATED
        )


class RowScopedExceptionTests(TestCase):
    """An exception describes ONE financial_status row, not a whole client.

    EXSTNGIMPL-315 follow-up. The rate lives per row, but the exception was
    stored per user_id, so a client whose OLDER row held the "-1" had their
    whole profile marked -- and the profile renders the NEWEST row, which
    carries a genuinely reported rate. 168 of 8,043 clients showed a yellow
    dot on a real number because of it.
    """

    databases = ["default", "for_auth"]

    def setUp(self):
        self.user = Users.objects.create(first_name="Row", last_name="Scoped")
        self.repaired = FinancialStatus.objects.create(
            user=self.user, created_at=date(2026, 1, 1), mortgage_current_rate=D("5.75"),
            new_term_with_goodloan=360
        )
        self.reported = FinancialStatus.objects.create(
            user=self.user, created_at=date(2026, 5, 20), mortgage_current_rate=D("4.15"),
            new_term_with_goodloan=360
        )

    def test_the_exception_applies_to_the_row_it_names(self):
        FieldProvenance.objects.create(
            user_id=self.user.user_id,
            field_key="mortgageCurrentRate",
            source="estimated",
            financial_status_id=self.repaired.financial_status_id,
        )
        got = provenance.exceptions_for(
            self.user.user_id, self.repaired.financial_status_id
        )
        self.assertIs(got.get("mortgageCurrentRate"), ESTIMATED)

    def test_the_exception_does_not_leak_onto_another_row(self):
        """The whole bug: the newest row's rate was really reported."""
        FieldProvenance.objects.create(
            user_id=self.user.user_id,
            field_key="mortgageCurrentRate",
            source="estimated",
            financial_status_id=self.repaired.financial_status_id,
        )
        got = provenance.exceptions_for(
            self.user.user_id, self.reported.financial_status_id
        )
        self.assertEqual(got, {})

    def test_a_legacy_row_with_no_financial_status_id_still_applies(self):
        """Back-compat: the 8,043 rows already in prod name no row. Until they
        are backfilled they must behave exactly as they do today, so shipping
        the code before the data is a no-op rather than a silent downgrade."""
        FieldProvenance.objects.create(
            user_id=self.user.user_id,
            field_key="mortgageCurrentRate",
            source="estimated",
            financial_status_id=None,
        )
        for row in (self.repaired, self.reported):
            got = provenance.exceptions_for(
                self.user.user_id, row.financial_status_id
            )
            self.assertIs(got.get("mortgageCurrentRate"), ESTIMATED)

    def test_map_for_scopes_the_whole_map_to_the_rendered_row(self):
        """The view knows which row it rendered; map_for must carry that down,
        or the scoping in exceptions_for is unreachable from the page."""
        FieldProvenance.objects.create(
            user_id=self.user.user_id,
            field_key="mortgageCurrentRate",
            source="estimated",
            financial_status_id=self.repaired.financial_status_id,
        )
        financial = {"mortgageCurrentRate": 4.15, "mortgageOverallBalance": 200000}
        computed = {"currentBlendedRate": 4.15}

        on_repaired = provenance.map_for(
            financial,
            computed,
            user_id=self.user.user_id,
            financial_status_id=self.repaired.financial_status_id,
        )
        self.assertIs(on_repaired["mortgageCurrentRate"], ESTIMATED)
        self.assertIs(on_repaired["currentBlendedRate"], ESTIMATED)

        on_reported = provenance.map_for(
            financial,
            computed,
            user_id=self.user.user_id,
            financial_status_id=self.reported.financial_status_id,
        )
        self.assertIs(on_reported["mortgageCurrentRate"], FILE)
        self.assertIs(on_reported["currentBlendedRate"], FILE)
