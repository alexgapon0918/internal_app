"""Cash-Out splits into VA Cash-Out (level 1) and a general Cash-Out (level 8).

EXSTNGIMPL-339. Everything filed under the old single Cash-Out option was
already a VA cash-out, so the ticket's migration -- "every client currently set
to Cash-Out moves to VA Cash-Out" -- is a rename, not a re-levelling. Level 1
keeps its meaning and its 116,283 clients; level 8 is new and starts empty.

That shape is the whole reason this is safe, and it is what the first group of
tests pins: if anyone later "migrates" by moving level 1 somewhere else, these
fail rather than 116,283 clients quietly changing product.

The rest follow the ticket's acceptance criteria, with one addition it implies
but does not spell out: the general cash-out must not inherit VA *behaviour*
either, not just VA wording. Up-to-100% LTV is the VA entitlement, so level 8
caps at 80% with Conventional.
"""

from django.test import SimpleTestCase, TestCase

from sales_app.client_types import (
    CONVENTIONAL_MAX_LTV,
    DEFAULT_MAX_LTV,
    LEVEL_CASHOUT,
    LEVEL_CASHOUT_GENERAL,
    LEVEL_CONVENTIONAL,
    LEVEL_DSCR,
    LEVEL_FHA,
    LEVEL_IRRRL,
    LEVEL_PURCHASE,
    LEVEL_TO_CURRENT_LOAN_TYPE,
    LEVEL_TO_DISPLAY,
    LEVEL_TO_TYPE_FIELD,
    LEVEL_VA_CASHOUT,
    PORTAL_TYPE_CHOICES,
    TYPE_FIELD_TO_LEVEL,
    max_ltv_cap_for_level,
    type_field_to_level,
)
from sales_app.models import FinancialStatus
from sales_app.print_copy import resolve_print_variant
from sales_app.services import LEVEL_MAPPING, new_loan_amount


class TheMigrationIsARenameTests(SimpleTestCase):
    """No stored level changes meaning. Nothing to migrate, and that is the point."""

    def test_va_cashout_is_still_level_one(self):
        self.assertEqual(LEVEL_VA_CASHOUT, 1)

    def test_the_general_cashout_is_a_new_number(self):
        # Not 1, and not colliding with anything that already means something.
        self.assertEqual(LEVEL_CASHOUT_GENERAL, 8)
        self.assertNotIn(
            LEVEL_CASHOUT_GENERAL,
            {
                LEVEL_VA_CASHOUT,
                LEVEL_IRRRL,
                LEVEL_FHA,
                4,
                LEVEL_DSCR,
                LEVEL_CONVENTIONAL,
                LEVEL_PURCHASE,
            },
        )

    def test_the_old_constant_name_still_points_at_level_one(self):
        # Branches in flight (EXSTNGIMPL-337) import LEVEL_CASHOUT. If the alias
        # ever drifts to the general level they would silently re-point.
        self.assertEqual(LEVEL_CASHOUT, LEVEL_VA_CASHOUT)

    def test_a_stale_form_posting_the_old_value_lands_on_va(self):
        """A form rendered before the deploy still posts "CASH-OUT".

        It meant the VA option -- it was the only cash-out there was. Mapping
        it to the general level would re-level a client on submit, which is the
        one way this change could move someone.
        """
        self.assertEqual(type_field_to_level("CASH-OUT"), LEVEL_VA_CASHOUT)

    def test_the_picker_no_longer_offers_the_ambiguous_value(self):
        offered = {value for value, _ in PORTAL_TYPE_CHOICES}
        self.assertNotIn("CASH-OUT", offered)


class ThePickerOffersBothTests(SimpleTestCase):
    def test_both_options_are_offered(self):
        labels = [label for _, label in PORTAL_TYPE_CHOICES]
        self.assertIn("VA CASH-OUT", labels)
        self.assertIn("CASH-OUT", labels)

    def test_each_option_resolves_to_its_own_level(self):
        self.assertEqual(type_field_to_level("VA-CASH-OUT"), LEVEL_VA_CASHOUT)
        self.assertEqual(type_field_to_level("CASH-OUT-GENERAL"), LEVEL_CASHOUT_GENERAL)

    def test_every_offered_option_round_trips(self):
        """Picker value -> level -> picker value, for all of them.

        LEVEL_TO_TYPE_FIELD is written out rather than inverted precisely
        because two keys point at level 1; an inversion would hand back the
        legacy alias and the edit form would pre-select a value the picker no
        longer offers.
        """
        for value, _ in PORTAL_TYPE_CHOICES:
            with self.subTest(value=value):
                level = type_field_to_level(value)
                self.assertEqual(LEVEL_TO_TYPE_FIELD[level], value)

    def test_both_have_a_display_name(self):
        self.assertEqual(LEVEL_TO_DISPLAY[LEVEL_VA_CASHOUT], "VA Cash-Out")
        self.assertEqual(LEVEL_TO_DISPLAY[LEVEL_CASHOUT_GENERAL], "Cash-Out")

    def test_the_list_filter_offers_the_new_type(self):
        # user_list builds its Type dropdown from LEVEL_TO_DISPLAY, so a level
        # missing there is a level no one can filter for.
        self.assertIn(LEVEL_CASHOUT_GENERAL, LEVEL_TO_DISPLAY)


class NoVAInheritanceTests(SimpleTestCase):
    """Acceptance criterion 5, and the arithmetic the ticket does not mention."""

    def test_it_does_not_get_va_copy(self):
        self.assertEqual(resolve_print_variant(LEVEL_CASHOUT_GENERAL), "conventional")

    def test_it_does_not_get_va_copy_in_the_book_either(self):
        self.assertEqual(
            resolve_print_variant(LEVEL_CASHOUT_GENERAL, for_pdf_book=True),
            "conventional",
        )

    def test_va_cashout_still_gets_va_copy(self):
        self.assertEqual(resolve_print_variant(LEVEL_VA_CASHOUT), "va")

    def test_it_claims_no_existing_loan_type(self):
        # Guessing here is what put the literal "VA Loan" on non-VA clients.
        self.assertNotIn(LEVEL_CASHOUT_GENERAL, LEVEL_TO_CURRENT_LOAN_TYPE)
        self.assertEqual(LEVEL_TO_CURRENT_LOAN_TYPE[LEVEL_VA_CASHOUT], "VA Loan")

    def test_it_does_not_get_the_va_hundred_percent_ltv(self):
        self.assertEqual(
            max_ltv_cap_for_level(LEVEL_CASHOUT_GENERAL), CONVENTIONAL_MAX_LTV
        )
        self.assertEqual(max_ltv_cap_for_level(LEVEL_VA_CASHOUT), DEFAULT_MAX_LTV)

    def test_it_prices_off_its_own_row_not_the_va_cashout_one(self):
        self.assertEqual(LEVEL_MAPPING[LEVEL_CASHOUT_GENERAL], "cashout_general")
        self.assertEqual(LEVEL_MAPPING[LEVEL_VA_CASHOUT], "cashout")

    def test_no_two_levels_share_a_base_rate_row(self):
        """base_rates.client_type is what the profile's rate FORM binds to.

        Two levels on one row means a rep repricing one product silently
        reprices the other, and neither can be moved alone again. Read-only
        sharing would have been harmless; this table is written from the UI.

        The first pass at EXSTNGIMPL-339 pointed level 8 at "conventional"
        because both read 6.75% and it needed no migration. That is the
        coupling this test exists to prevent.
        """
        keys = list(LEVEL_MAPPING.values())
        duplicated = sorted({k for k in keys if keys.count(k) > 1})
        self.assertEqual(duplicated, [], f"levels sharing a rate row: {duplicated}")

    def test_it_has_a_base_rate_row_of_its_own(self):
        """heloc has no base_rates row: get_base_rate logs an error and falls
        back to the default, and the profile's rate form has no instance to
        bind, so a rep can see the rate but not change it. The new level must
        not join it -- migration 0036 seeds the row."""
        from sales_app.models import BaseRate

        self.assertIn(
            LEVEL_MAPPING[LEVEL_CASHOUT_GENERAL],
            {choice for choice, _ in BaseRate.LEVEL_CHOICES},
        )


class TheCapBindsWhereTheLoanIsSizedTests(SimpleTestCase):
    """Review catch: max_ltv_cap_for_level was read, but not where it counts.

    It was honoured by the "cash available" headline and the savings-scenario
    calculator, and ignored by new_loan_amount -- the function that sizes the
    client's actual loan and so drives the new payment, the monthly saving, the
    interest breakdown and the amortisation. A cap in the wording and not in
    the arithmetic, which is the precise failure EXSTNGIMPL-339 exists to
    avoid.

    new_loan_amount branched on is_dscr_level, so DSCR got 80% and every other
    level got max(home_value, mortgage_balance). Conventional carried the same
    latent bug -- its CONVENTIONAL_MAX_LTV has never bound here either.
    """

    # 200k of debt against a 300k home. Uncapped this sizes at 200k x 1.04;
    # capped it stops at 240k, which is above that, so a second scenario below
    # uses debt big enough to make the cap bite.
    HOME = 300_000.0
    MORTGAGE = 150_000.0

    def _loan(self, level, debt):
        return new_loan_amount(debt, self.MORTGAGE, level, self.HOME)[0]

    def test_the_general_cashout_stops_at_eighty_percent(self):
        # 280k x 1.04 = 291,200, well past 80% of 300k.
        self.assertEqual(self._loan(LEVEL_CASHOUT_GENERAL, 280_000.0), 240_000.0)

    def test_va_cashout_is_not_capped_at_eighty(self):
        """Levels 1 and 2 keep the old rule -- this must not change what
        202,039 VA clients are quoted."""
        self.assertEqual(self._loan(LEVEL_VA_CASHOUT, 280_000.0), 291_200.0)

    def test_the_shortfall_becomes_leftover_debt_not_a_smaller_total(self):
        """A capped loan does not make the debt vanish; the remainder has to
        show up where the client can see it."""
        _, _, leftover = new_loan_amount(
            280_000.0, self.MORTGAGE, LEVEL_CASHOUT_GENERAL, self.HOME
        )
        # The capped loan pays its own 4%; no uplift on unfunded debt.
        self.assertAlmostEqual(leftover, 280_000.0 - 240_000.0 / 1.04, places=2)

    def test_every_capped_level_binds_here(self):
        """DSCR and Conventional too. Conventional's 80% was declared and never
        enforced in loan sizing before this."""
        for level in (LEVEL_DSCR, LEVEL_CONVENTIONAL, LEVEL_CASHOUT_GENERAL, LEVEL_FHA):
            with self.subTest(level=level):
                self.assertEqual(self._loan(level, 280_000.0), 240_000.0)

    def test_no_uncapped_level_changed(self):
        # Level 4 left this list on 2026-10-15 (#496): it is now the fixed
        # home-equity loan, capped at 80% combined LTV on purpose. Its sizing
        # is pinned in test_home_equity_loan, and the cap/sizing agreement
        # for every level, 4 included, in the test below. Level 3 (FHA) left
        # it with ISA-08: HUD caps an FHA cash-out at 80%, asserted above.
        for level in (LEVEL_VA_CASHOUT, LEVEL_PURCHASE, None):
            with self.subTest(level=level):
                self.assertEqual(self._loan(level, 280_000.0), 291_200.0)

    def test_the_function_and_the_sizing_agree_for_every_level(self):
        """The invariant the review was really about: whatever
        max_ltv_cap_for_level says, the loan is sized to it. Asserted across
        every level so a future one cannot be added to the map and quietly
        skipped here.

        LEVEL_IRRRL is the one exclusion, and not an oversight: level 2 sizes
        on the mortgage rather than total debt and skips the cap comparison
        outright (`and level != 2`). test_irrrl_is_untouched pins that
        separately."""
        for level in (
            LEVEL_VA_CASHOUT,
            LEVEL_FHA,
            4,
            LEVEL_DSCR,
            LEVEL_CONVENTIONAL,
            LEVEL_PURCHASE,
            LEVEL_CASHOUT_GENERAL,
        ):
            with self.subTest(level=level):
                cap = max_ltv_cap_for_level(level)
                loan = self._loan(level, 1_000_000.0)  # far past any cap
                if cap < DEFAULT_MAX_LTV:
                    self.assertEqual(loan, cap * self.HOME)
                else:
                    self.assertEqual(loan, max(self.HOME, self.MORTGAGE))

    def test_an_underwater_capped_client_is_not_floored_at_their_mortgage(self):
        """Deliberate. The uncapped rule floors at mortgage_balance so an
        underwater VA borrower can still refinance what they hold; a capped
        product gets no such floor, because 80% means 80%."""
        loan = new_loan_amount(400_000.0, 350_000.0, LEVEL_CASHOUT_GENERAL, self.HOME)[
            0
        ]
        self.assertEqual(loan, 240_000.0)
        # The VA equivalent keeps its floor.
        va = new_loan_amount(400_000.0, 350_000.0, LEVEL_VA_CASHOUT, self.HOME)[0]
        self.assertEqual(va, 350_000.0)

    def test_irrrl_is_untouched(self):
        """Level 2 has its own branch entirely -- it sizes on the mortgage, not
        total debt, and skips the cap test. Pinned so this change cannot leak
        into it."""
        loan = self._loan(LEVEL_IRRRL, 280_000.0)
        self.assertAlmostEqual(loan, self.MORTGAGE * 1.025, places=2)


class TheModelAcceptsTheLevelTests(SimpleTestCase):
    """FinancialStatus.LEVEL_CHOICES stopped at 7.

    financial_status is managed=False, so the database never checks and a
    plain .save() would have stored an 8 happily. But a ModelForm or any
    full_clean() path validates against choices and would have rejected it --
    surfacing late, on whichever validated path first tried to save the new
    level, rather than here.
    """

    def test_level_eight_is_a_valid_choice(self):
        self.assertIn(
            LEVEL_CASHOUT_GENERAL,
            [value for value, _ in FinancialStatus.LEVEL_CHOICES],
        )

    def test_every_level_the_app_can_resolve_is_a_valid_choice(self):
        """The list and the app must not drift again."""
        allowed = {value for value, _ in FinancialStatus.LEVEL_CHOICES}
        for level in LEVEL_TO_DISPLAY:
            with self.subTest(level=level):
                self.assertIn(level, allowed)

    def test_validation_accepts_a_general_cashout_row(self):
        row = FinancialStatus(level=LEVEL_CASHOUT_GENERAL)
        # Only the level field: the rest of this managed=False model has its
        # own NOT NULL columns that are not what this test is about.
        row.clean_fields(
            exclude=[f.name for f in FinancialStatus._meta.fields if f.name != "level"]
        )

    def test_the_help_text_names_the_new_level(self):
        help_text = FinancialStatus._meta.get_field("level").help_text
        self.assertIn("8", help_text)
        self.assertIn("1 VA cash-out", help_text)


class EveryLevelStaysWholeTests(SimpleTestCase):
    """Acceptance criterion 4: nothing drops out of a view."""

    ALL = (
        LEVEL_VA_CASHOUT,
        LEVEL_IRRRL,
        LEVEL_FHA,
        4,
        LEVEL_DSCR,
        LEVEL_CONVENTIONAL,
        LEVEL_PURCHASE,
        LEVEL_CASHOUT_GENERAL,
    )

    def test_every_level_has_a_display_name(self):
        for level in self.ALL:
            with self.subTest(level=level):
                self.assertTrue(LEVEL_TO_DISPLAY.get(level))

    def test_every_level_has_a_picker_value(self):
        for level in self.ALL:
            with self.subTest(level=level):
                self.assertIn(level, LEVEL_TO_TYPE_FIELD)

    def test_every_level_maps_to_a_base_rate_key(self):
        for level in self.ALL:
            with self.subTest(level=level):
                self.assertIn(level, LEVEL_MAPPING)

    def test_every_picker_value_maps_to_a_level(self):
        for value, _ in PORTAL_TYPE_CHOICES:
            with self.subTest(value=value):
                self.assertIn(value, TYPE_FIELD_TO_LEVEL)


def _seeding_migration():
    """The migration that seeds the cashout_general base rate, whatever its
    number is today.

    Found by SUFFIX, never by full name. The number is not part of this
    migration's identity -- it records where the file sat in the graph when it
    was written, and it has already moved twice: 0036 collided with
    0036_financial_status_review_flags, then 0037 collided with
    0037_dscr_debt_and_property_fields, so it is 0038 now. Each rename broke a
    hardcoded import and took four tests down with it, for a reason that had
    nothing to do with what they assert.

    importlib because a module whose name starts with a digit cannot be
    reached by the import statement at all.
    """
    import importlib
    import pkgutil

    from sales_app import migrations

    names = [
        name
        for _, name, _ in pkgutil.iter_modules(migrations.__path__)
        if name.endswith("_cashout_general_client_type")
    ]
    assert (
        len(names) == 1
    ), f"expected exactly one cashout_general migration, found {names}"
    return importlib.import_module(f"sales_app.migrations.{names[0]}")


class TheBaseRateRowIsSeededTests(TestCase):
    """Migration 0036 must actually leave a row behind.

    Worth asserting rather than assuming: 0010 seeded "purchase" and was
    applied to production on 2026-06-22, yet base_rates has no purchase row
    today -- it was removed afterwards. A migration running is not the same as
    the row existing, and a client type without one cannot be repriced.

    Calls the migration's own seeder rather than reading whatever the test
    database happens to hold. That database is shared and preserved between
    runs, and the TransactionTestCase in test_database truncates base_rates,
    so migration-seeded rows come and go -- an ambient assertion here would
    pass or fail depending on what ran before it. The first version of this
    test did exactly that, and this one does not.
    """

    databases = ["default"]

    def test_the_seeder_writes_the_row_at_the_expected_rate(self):
        from decimal import Decimal

        from django.apps import apps

        from sales_app.models import BaseRate

        BaseRate.objects.filter(client_type="cashout_general").delete()
        _seeding_migration().seed_cashout_general_base_rate(apps, None)

        row = BaseRate.objects.get(client_type="cashout_general")
        self.assertEqual(row.base_rate, Decimal("0.06750"))

    def test_the_seeder_is_idempotent(self):
        """get_or_create, so a re-run must not collide on the primary key."""
        from django.apps import apps

        from sales_app.models import BaseRate

        seed = _seeding_migration().seed_cashout_general_base_rate
        seed(apps, None)
        seed(apps, None)
        self.assertEqual(
            BaseRate.objects.filter(client_type="cashout_general").count(), 1
        )

    def test_a_re_run_does_not_reset_a_rate_someone_changed(self):
        """The row exists on production already -- this migration ran there on
        2026-09-15 under its old number. If it ever runs a second time it must
        leave the rate alone: seeding a MISSING row is the job, setting the
        rate is not. update_or_create would silently revert a reprice."""
        from decimal import Decimal

        from django.apps import apps

        from sales_app.models import BaseRate

        seed = _seeding_migration().seed_cashout_general_base_rate
        seed(apps, None)
        BaseRate.objects.filter(client_type="cashout_general").update(
            base_rate=Decimal("0.05500")
        )

        seed(apps, None)

        row = BaseRate.objects.get(client_type="cashout_general")
        self.assertEqual(row.base_rate, Decimal("0.05500"))

    def test_it_replaces_the_number_production_applied(self):
        """Production recorded this migration as
        0036_cashout_general_client_type on 2026-09-15. Renaming the file
        leaves Django seeing an unapplied 0038 and running it again; replaces=
        is what tells the loader the recorded row IS this migration. Drop it
        and the deploy re-runs a migration production already has."""
        migration = _seeding_migration().Migration
        self.assertIn(
            ("sales_app", "0036_cashout_general_client_type"),
            list(getattr(migration, "replaces", [])),
        )

    def test_the_reverse_removes_only_its_own_row(self):
        from django.apps import apps

        from sales_app.models import BaseRate

        module = _seeding_migration()
        module.seed_cashout_general_base_rate(apps, None)
        BaseRate.objects.update_or_create(
            client_type="cashout", defaults={"base_rate": "0.06750"}
        )
        module.remove_cashout_general_base_rate(apps, None)

        self.assertFalse(
            BaseRate.objects.filter(client_type="cashout_general").exists()
        )
        self.assertTrue(BaseRate.objects.filter(client_type="cashout").exists())

    def test_the_level_resolves_to_that_row_and_logs_nothing(self):
        """get_base_rate falls back to DEFAULT_BASE_RATE for a level with no
        row, and logs an error doing it. Both rates read 0.0675, so assert on
        the log being clean -- the number alone would pass either way."""
        from django.apps import apps

        from sales_app.services import get_base_rate

        _seeding_migration().seed_cashout_general_base_rate(apps, None)
        with self.assertNoLogs(level="ERROR"):
            rate = get_base_rate(LEVEL_CASHOUT_GENERAL)
        self.assertEqual(rate, 0.0675)
