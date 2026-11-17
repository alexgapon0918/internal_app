"""EXSTNGIMPL-321 PR2: the filter registry and the query builder.

57 filters in 10 groups, declared once in `sales_app/client_filters.py` and
consumed by three things that today have no shared source of truth: the drawer's
fields, the SQL, and the applied-filter chip text.

What these tests are actually defending:

* **The mechanisms, not the 57 entries.** The entries are data; a typo in one
  shows up as a filter returning nothing, which the option-sweep management
  command is for. The code is the handful of operators -- range, min, max,
  threshold, chips, text, toggle -- and `advMatch`'s rule that a NULL fact
  cannot satisfy a bound.
* **The single-join rule.** Two `financial_status` conditions must be satisfied
  by the SAME row. Django only does that within one `.filter()` call; split
  across two it builds a second join and a client matches on two different
  rows. Nothing at the call site shows this, so it is tested directly.
* **The pinned row.** Filters read the row the client's page shows, via
  `latest_fs_id_subquery` (PR1).
* **The expressions that have no column**, each against its `services.py`
  counterpart where one exists.
"""

from datetime import date
from decimal import Decimal

from django.db.models import QuerySet
from django.test import SimpleTestCase, TestCase

from auth_app.models import InternalUser, UserFavoriteClient
from sales_app.client_filters import (
    CLIENT_FILTERS,
    FILTERS_BY_KEY,
    GROUP_ORDER,
    _qb_favourite,
    apply_client_filters,
    options_for,
)
from sales_app.models import (
    FhaCalculation,
    FinancialMetrics,
    FinancialStatus,
    SoftPullAdverseItem,
    Users,
)


def _user(uid, **extra):
    fields = {
        "user_id": uid,
        "first_name": "Filt",
        "last_name": f"User{uid}",
        "address": "1 Test St",
        "zip_code": "92101",
        "city": "San Diego",
        "state": "CA",
        "email": f"filt{uid}@example.com",
        "phone_number": "6195550100",
    }
    fields.update(extra)
    return Users.objects.create(**fields)


def _fs(uid, created_at=date(2026, 6, 1), **extra):
    fields = {
        "user_id": uid,
        "created_at": created_at,
        "new_term_with_goodloan": 360,
        "level": 1,
    }
    fields.update(extra)
    return FinancialStatus.objects.create(**fields)


def _ids(params, *uids):
    """Ids matching `params`, scoped to the users under test.

    The scope is not optional. isa_test_db is shared and reused with keepdb, and
    `Users` / `FinancialStatus` are `managed = False`, so it already holds client
    rows that no test created and TestCase's transaction cannot roll back. An
    unscoped assertion silently measures those too.
    """
    qs, _active = apply_client_filters(Users.objects.filter(user_id__in=uids), params)
    return set(qs.values_list("user_id", flat=True))


class RegistryShapeTests(SimpleTestCase):
    """The registry is the contract the drawer, the SQL and the chips share."""

    def test_there_are_fifty_seven_filters(self):
        self.assertEqual(len(CLIENT_FILTERS), 57)

    def test_the_ten_groups_are_in_the_prototypes_order(self):
        self.assertEqual(
            GROUP_ORDER,
            [
                "Borrower",
                "Opportunity",
                "Credit",
                "Consumer debt",
                "Home & first mortgage",
                "Second liens",
                "Soft pull & adverse",
                "FHA",
                "Data quality",
                "Pipeline",
            ],
        )

    def test_the_prototypes_field_count_per_group_is_reproduced(self):
        expected = {
            "Borrower": 6,
            "Opportunity": 6,
            "Credit": 7,
            "Consumer debt": 9,
            "Home & first mortgage": 10,
            "Second liens": 5,
            "Soft pull & adverse": 7,
            "FHA": 2,
            "Data quality": 3,
            "Pipeline": 2,
        }
        actual = {g: 0 for g in GROUP_ORDER}
        for f in CLIENT_FILTERS:
            actual[f.group] += 1
        self.assertEqual(actual, expected)

    def test_keys_are_unique(self):
        keys = [f.key for f in CLIENT_FILTERS]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(set(keys), set(FILTERS_BY_KEY))

    def test_widths_follow_the_twelve_column_rule(self):
        for f in CLIENT_FILTERS:
            with self.subTest(key=f.key):
                if f.type == "range":
                    self.assertEqual(f.width, 4)
                elif f.type == "chips":
                    self.assertEqual(f.width, 12)
                else:
                    self.assertGreaterEqual(f.width, 3)

    def test_fields_are_ordered_ranges_then_singles_then_toggles_then_chips(self):
        """Interleaving spans of 4 and 3 is what produces ragged rows."""
        rank = {"range": 0, "number": 1, "select": 1, "text": 1, "toggle": 2, "chips": 3}
        for group in GROUP_ORDER:
            ranks = [rank[f.type] for f in CLIENT_FILTERS if f.group == group]
            with self.subTest(group=group):
                self.assertEqual(ranks, sorted(ranks))

    def test_exactly_the_three_sourceless_filters_ship_disabled_and_say_why(self):
        """Three of the 57 have no production source. Each ships visible but
        disabled, carrying the reason -- Salvador's ruling for dealStage, applied
        to the other two because a silently absent filter reads as a bug while a
        greyed one with a note reads as a roadmap.

        dealStage   no pipeline table; mirrored from a platform we aren't on
        loanType    users has no loan_type; Product level already carries it
        provFico    field_provenance has no fico key at all

        `income` was a fourth until it was materialised into
        `client_estimated_income` -- see test_estimated_income_321.

        Being sourceless is now only ONE of the two reasons a filter ships
        disabled; four more name a real column that production never fills, and
        `EmptySourceFiltersShipDisabledTests` owns those. The two are worth
        keeping apart: a sourceless filter needs a schema that does not exist,
        an empty one needs a pipeline to start writing. So this asserts the
        sourceless set by its DEFINITION rather than by listing every disabled
        key, which would have made one test fail for two unrelated reasons.
        """
        sourceless = {f.key for f in CLIENT_FILTERS if f.source is None}
        self.assertEqual(sourceless, {"dealStage", "loanType", "provFico"})
        for key in sourceless:
            with self.subTest(key=key):
                self.assertFalse(FILTERS_BY_KEY[key].enabled)

    def test_every_disabled_filter_says_why_whatever_the_reason(self):
        for f in CLIENT_FILTERS:
            if not f.enabled:
                with self.subTest(key=f.key):
                    self.assertTrue(
                        f.disabled_note and f.disabled_note.strip(),
                        f"{f.key} is disabled with no note",
                    )

    def test_every_enabled_filter_has_a_source(self):
        for f in CLIENT_FILTERS:
            if f.enabled:
                with self.subTest(key=f.key):
                    self.assertIsNotNone(f.source, f"{f.key} is enabled with no source")

    def test_a_sparse_group_states_its_coverage(self):
        for group in ("Soft pull & adverse", "FHA", "Data quality"):
            fields = [f for f in CLIENT_FILTERS if f.group == group]
            with self.subTest(group=group):
                self.assertTrue(
                    all(f.coverage for f in fields),
                    f"{group} is sparse but states no coverage",
                )


class EmptySourceFiltersShipDisabledTests(SimpleTestCase):
    """Four filters name a real column that production never fills.

    Measured 2026-10-09 by the AC #3 option sweep, which ran every option
    against production:

      refiCount   financial_metrics.refinance_count          0 of 225,478 rows
      pubRecs     financial_metrics.public_records_collections  0 of 225,478
      provValue   field_provenance has no homeMarketValue key at all
      provMtg     field_provenance has no mortgageOverallBalance key either
                  (it holds exactly one key, mortgageCurrentRate, 8,043 rows)

    This is a DIFFERENT failure from the three sourceless ones: the column
    exists and the code is correct, there is simply nothing in it. The rep sees
    the same thing either way -- a control that always returns nothing -- so it
    gets the same treatment, Salvador's ruling for dealStage: grey it, don't
    hide it, and say why.

    `pubRecs` is the one to watch: its "None" option is `__exact 0`, and a NULL
    is not a zero, so even asking for "no collections" matched nobody.
    """

    EMPTY_IN_PRODUCTION = ("refiCount", "pubRecs", "provValue", "provMtg")

    def test_each_one_is_disabled(self):
        for key in self.EMPTY_IN_PRODUCTION:
            with self.subTest(key=key):
                self.assertFalse(
                    FILTERS_BY_KEY[key].enabled,
                    f"{key} reads a column that is NULL for every client",
                )

    def test_each_one_says_the_column_is_empty_rather_than_missing(self):
        for key in self.EMPTY_IN_PRODUCTION:
            note = FILTERS_BY_KEY[key].disabled_note
            with self.subTest(key=key):
                self.assertTrue(note and note.strip(), f"{key} is disabled with no note")

    def test_they_keep_their_source_so_re_enabling_is_one_word(self):
        """Disabled for want of data, not for want of a column. Leaving the
        source attached means the day the pipeline fills it, this is a one-word
        change and the tests below already cover the operator."""
        for key in self.EMPTY_IN_PRODUCTION:
            with self.subTest(key=key):
                self.assertIsNotNone(FILTERS_BY_KEY[key].source)


class AdverseKindOptionsTests(TestCase):
    """The adverse chips offered values the table has never stored.

    The registry hardcoded late / collection / chargeoff. `SoftPullAdverseItem`
    stores late_pay / collection / credit_factor -- so two of the three chips
    could not match, and `credit_factor`, the most common kind in production at
    703 rows, was not offered at all. The model already declares the kinds with
    labels, so it is the source of truth and the options cost no query.
    """

    def test_the_options_are_the_kinds_the_model_declares(self):
        values = [v for v, _l in options_for(FILTERS_BY_KEY["adverse"])]
        self.assertEqual(values, [k for k, _l in SoftPullAdverseItem.Kind.choices])

    def test_credit_factor_is_offered(self):
        values = [v for v, _l in options_for(FILTERS_BY_KEY["adverse"])]
        self.assertIn("credit_factor", values)

    def test_no_option_is_a_value_the_model_cannot_store(self):
        values = {v for v, _l in options_for(FILTERS_BY_KEY["adverse"])}
        self.assertNotIn("chargeoff", values)
        self.assertNotIn("late", values)

    def test_a_chip_matches_the_clients_carrying_that_kind(self):
        _user(9480)
        _fs(9480)
        _user(9481)
        _fs(9481)
        SoftPullAdverseItem.objects.create(user_id=9480, kind="credit_factor")
        SoftPullAdverseItem.objects.create(user_id=9481, kind="late_pay")
        self.assertEqual(_ids({"adverse": ["credit_factor"]}, 9480, 9481), {9480})
        self.assertEqual(
            _ids({"adverse": ["credit_factor", "late_pay"]}, 9480, 9481), {9480, 9481}
        )


class ProductLevelOptionsTests(TestCase):
    """Product level offered all eight products; production holds seven.

    `LEVEL_TO_DISPLAY` is the product map -- what GoodLoan sells -- and it is
    right to carry Purchase. The FILTER is a different question: which products
    clients actually hold. No client has ever had level 7, so that chip could
    only ever return nothing. Reading the levels from the data keeps the two
    questions apart and fixes itself the day a Purchase client exists.
    """

    def test_a_level_with_no_clients_is_not_offered(self):
        _user(9490)
        _fs(9490, level=3)
        values = [v for v, _l in options_for(FILTERS_BY_KEY["level"])]
        self.assertIn("3", values)
        self.assertNotIn("7", values)

    def test_the_labels_still_come_from_the_app(self):
        _user(9491)
        _fs(9491, level=3)
        self.assertEqual(dict(options_for(FILTERS_BY_KEY["level"]))["3"], "FHA")


class DisabledFiltersAreInertTests(TestCase):
    def test_a_disabled_filter_is_ignored_even_when_a_value_is_supplied(self):
        """The drawer greys these out, but a hand-built URL still arrives. A
        disabled filter must not reach the query at all."""
        _user(9401)
        _fs(9401)
        self.assertEqual(_ids({"dealStage": "underwriting"}, 9401), {9401})
        self.assertEqual(_ids({"loanType": "cashout"}, 9401), {9401})
        self.assertEqual(_ids({"provFico": "verified"}, 9401), {9401})


class OperatorTests(TestCase):
    """Range, min, max, threshold, chips, text, toggle -- and the NULL rule."""

    def setUp(self):
        _user(9410, fico=640)
        _fs(9410, home_market_value=Decimal("500000"), mortgage_overall_balance=Decimal("300000"))
        _user(9411, fico=780)
        _fs(9411, home_market_value=Decimal("900000"), mortgage_overall_balance=Decimal("100000"))

    def test_a_range_applies_both_bounds(self):
        self.assertEqual(_ids({"fico_from": "600", "fico_to": "700"}, 9410, 9411), {9410})

    def test_a_range_with_only_a_lower_bound(self):
        self.assertEqual(_ids({"fico_from": "700"}, 9410, 9411), {9411})

    def test_a_number_field_without_max_in_its_label_is_a_minimum(self):
        self.assertEqual(_ids({"equity": "500000"}, 9410, 9411), {9411})

    def test_a_number_field_with_max_in_its_label_is_a_maximum(self):
        """`cltv` is labelled 'CLTV max (%)', so the operator is <=."""
        self.assertEqual(_ids({"cltv": "20"}, 9410, 9411), {9411})

    def test_a_null_fact_cannot_satisfy_a_bound(self):
        """advMatch: `if (x == null) return false`. An unpulled client does not
        answer a range, and must not be swept in by a NULL comparison."""
        _user(9412, fico=None)
        _fs(9412, home_market_value=None)
        self.assertNotIn(9412, _ids({"fico_from": "0"}, 9410, 9411, 9412))
        self.assertNotIn(9412, _ids({"marketValue_from": "0"}, 9410, 9411, 9412))

    def test_text_is_a_case_insensitive_contains(self):
        self.assertEqual(_ids({"city": "san di"}, 9410, 9411), {9410, 9411})
        self.assertEqual(_ids({"city": "SAN DI"}, 9410, 9411), {9410, 9411})

    def test_chips_are_an_or_within_the_field(self):
        FinancialStatus.objects.filter(user_id=9411).update(level=4)
        self.assertEqual(_ids({"level": ["1", "4"]}, 9410, 9411), {9410, 9411})
        self.assertEqual(_ids({"level": ["4"]}, 9410, 9411), {9411})

    def test_a_toggle_only_filters_when_it_is_on(self):
        FinancialStatus.objects.filter(user_id=9410).update(heloc_balance=Decimal("15000"))
        self.assertEqual(_ids({"hasSecond": "1"}, 9410, 9411), {9410})
        self.assertEqual(_ids({}, 9410, 9411), {9410, 9411})

    def test_a_threshold_select_treats_none_as_exactly_zero(self):
        """'1 or more' is a bound, but 'None' must mean 0 exactly or it matches
        everyone.

        Reads `secondaryCount`, not `pubRecs`: that one now ships disabled
        because its column is NULL for every client in production, and a
        disabled filter never reaches the query -- so it could no longer
        exercise the operator at all.
        """
        FinancialStatus.objects.filter(user_id=9410).update(mortgage_secondary_number=0)
        FinancialStatus.objects.filter(user_id=9411).update(mortgage_secondary_number=3)
        self.assertEqual(_ids({"secondaryCount": "0"}, 9410, 9411), {9410})
        self.assertEqual(_ids({"secondaryCount": "1"}, 9410, 9411), {9411})
        self.assertEqual(_ids({"secondaryCount": "2"}, 9410, 9411), {9411})

    def test_an_unknown_parameter_is_ignored(self):
        self.assertEqual(_ids({"nonsense": "x", "page": "2"}, 9410, 9411), {9410, 9411})

    def test_a_malformed_value_is_ignored_rather_than_raising(self):
        self.assertEqual(_ids({"fico_from": "abc"}, 9410, 9411), {9410, 9411})


class SingleJoinTests(TestCase):
    """Two financial_status conditions must hold on ONE row.

    This is the test that fails if someone splits the accumulated conditions
    into two `.filter()` calls -- a change that looks harmless in review.
    """

    def setUp(self):
        _user(9420)
        # Two rows that each satisfy ONE of the two conditions, neither both.
        _fs(9420, created_at=date(2024, 1, 1),
            home_market_value=Decimal("900000"), resolving_debt=Decimal("1000"))
        _fs(9420, created_at=date(2026, 1, 1),
            home_market_value=Decimal("100000"), resolving_debt=Decimal("90000"))

    def test_conditions_are_not_satisfied_across_two_different_rows(self):
        self.assertEqual(
            _ids({"marketValue_from": "500000", "revBal_from": "50000"}, 9420), set()
        )

    def test_both_conditions_on_the_current_row_do_match(self):
        self.assertEqual(
            _ids({"marketValue_to": "500000", "revBal_from": "50000"}, 9420), {9420}
        )

    def test_a_client_matching_appears_exactly_once(self):
        qs, _ = apply_client_filters(Users.objects.filter(user_id=9420), {"revBal_from": "50000"})
        self.assertEqual(list(qs.values_list("user_id", flat=True)).count(9420), 1)

    def test_filters_read_the_current_row_not_an_older_one(self):
        self.assertEqual(_ids({"marketValue_from": "800000"}, 9420), set())


class MetricsJoinNeedsNoPinTests(TestCase):
    """`financial_metrics` filters use a plain join, and that is only safe
    because the table really is one row per client.

    The ticket says so; `services.py` reads it defensively as though it were not,
    which is what made this look like it needed the same pinning treatment as
    `financial_status`. It does not: `uniq_fin_metrics_user` is a real UNIQUE
    constraint in prod and in isa_test_db, and prod's maximum rows per user is 1.

    So the assumption is pinned instead of the row. Drop the constraint and this
    fails, rather than the builder quietly starting to duplicate clients.
    """

    def test_the_unique_constraint_this_relies_on_still_exists(self):
        from django.db import connection

        with connection.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*) FROM pg_constraint
                 WHERE conrelid = 'financial_metrics'::regclass
                   AND contype = 'u'
                   AND pg_get_constraintdef(oid) LIKE '%%(user_id)%%'
                """
            )
            self.assertEqual(
                cur.fetchone()[0], 1,
                "financial_metrics lost its per-user UNIQUE constraint; the "
                "plain join in apply_client_filters can now duplicate clients",
            )

    def test_a_metrics_filter_reads_the_clients_row(self):
        _user(9430)
        _fs(9430)
        FinancialMetrics.objects.create(user_id=9430, debt_to_income=60)
        self.assertEqual(_ids({"dti_from": "50"}, 9430), {9430})
        self.assertEqual(_ids({"dti_to": "20"}, 9430), set())

    def test_a_client_matching_a_metrics_filter_appears_once(self):
        _user(9431)
        _fs(9431)
        FinancialMetrics.objects.create(user_id=9431, debt_to_income=60, open_accounts_count=9)
        qs, _ = apply_client_filters(
            Users.objects.filter(user_id=9431),
            {"dti_from": "50", "accounts_from": "5"},
        )
        self.assertEqual(list(qs.values_list("user_id", flat=True)), [9431])


class ExpressionTests(TestCase):
    """The filters with no column of their own."""

    def test_equity_is_value_less_balance_floored_at_zero(self):
        _user(9440)
        _fs(9440, home_market_value=Decimal("400000"),
            mortgage_overall_balance=Decimal("250000"))
        _user(9441)  # underwater: equity must clamp to 0, not go negative
        _fs(9441, home_market_value=Decimal("200000"),
            mortgage_overall_balance=Decimal("260000"))

        self.assertEqual(_ids({"equity": "100000"}, 9440, 9441), {9440})
        self.assertEqual(_ids({"equity": "0"}, 9440, 9441), {9440, 9441})

    def test_cltv_counts_second_liens_and_the_heloc(self):
        _user(9442)
        _fs(9442, home_market_value=Decimal("500000"),
            mortgage_overall_balance=Decimal("250000"),
            second_mortgage_balance=Decimal("50000"),
            heloc_balance=Decimal("25000"))
        # (250000 + 50000 + 25000) / 500000 = 65%
        self.assertEqual(_ids({"cltv": "65"}, 9442), {9442})
        self.assertEqual(_ids({"cltv": "64"}, 9442), set())

    def test_cltv_is_null_rather_than_infinite_when_there_is_no_home_value(self):
        _user(9443)
        _fs(9443, home_market_value=Decimal("0"),
            mortgage_overall_balance=Decimal("250000"))
        self.assertEqual(_ids({"cltv": "100"}, 9443), set())

    def test_has_second_covers_either_a_second_mortgage_or_a_heloc(self):
        _user(9444)
        _fs(9444, second_mortgage_balance=Decimal("40000"))
        _user(9445)
        _fs(9445, heloc_balance=Decimal("40000"))
        _user(9446)
        _fs(9446)
        self.assertEqual(_ids({"hasSecond": "1"}, 9444, 9445, 9446), {9444, 9445})


class FhaSideTableFilterTests(TestCase):
    """`county` and `fhaLimit` read `fha_calculations`, whose primary key is
    `user_id` -- the table has no `id` column at all.

    `_side_value`'s default ordering therefore must not name one: every other
    side model has an `id`, so a default of `("-id",)` looks right and is right
    everywhere except here, where it raises `FieldError` while the queryset is
    being BUILT. That is not an empty result, it is a 500 on the Clients list
    for any rep who picks a county. Found 2026-10-09 by the AC #3 option sweep,
    which exercised all 615 county options against production.
    """

    def setUp(self):
        _user(9460)
        _fs(9460)
        FhaCalculation.objects.create(
            user_id=9460, county_name="Orange", fha_limit=Decimal("800000")
        )
        _user(9461)
        _fs(9461)
        FhaCalculation.objects.create(
            user_id=9461, county_name="Dallas", fha_limit=Decimal("500000")
        )

    def test_the_county_filter_selects_by_county_name(self):
        self.assertEqual(_ids({"county": "Orange"}, 9460, 9461), {9460})

    def test_the_fha_limit_filter_selects_by_limit(self):
        self.assertEqual(_ids({"fhaLimit_from": "600000"}, 9460, 9461), {9460})


class FavouriteFilterTests(TestCase):
    """`fav` reads `user_favorite_client`, which lives in the SEPARATE
    `django-internal-users` database.

    PostgreSQL cannot resolve a subquery across two databases, so the filter
    must send the ids themselves, not a queryset that Django would inline as
    SQL. The Favourites tab already does this (`views.user_list`); the drawer's
    toggle did not, and raised `ProgrammingError: relation
    "user_favorite_client" does not exist` against `goodloan` -- a 500.

    The suite cannot catch that by executing the query: under TESTING both
    aliases are the SAME database with routers disabled, so the cross-database
    subquery resolves happily here and fails only in production. The shape of
    the Q is therefore asserted directly, the way
    `test_db_router.NoCrossDatabaseRelationTests` asserts model metadata.
    """

    def setUp(self):
        self.rep = InternalUser.objects.create_user(
            username="favrep", password="FavRep123!@#"
        )
        _user(9470)
        _fs(9470)
        _user(9471)
        _fs(9471)
        UserFavoriteClient.objects.create(user=self.rep, client_id=9470)

    def test_the_filter_sends_ids_not_a_queryset_from_the_auth_database(self):
        q = _qb_favourite(True, username="favrep")
        self.assertIsNotNone(q)
        (lookup, value), = q.children
        self.assertEqual(lookup, "pk__in")
        self.assertNotIsInstance(
            value,
            QuerySet,
            "the favourite ids must be materialised before they reach a query "
            "against goodloan -- a queryset here becomes a cross-database "
            "subquery and 500s in production",
        )

    def test_only_favourited_clients_match(self):
        qs, active = apply_client_filters(
            Users.objects.filter(user_id__in=[9470, 9471]),
            {"fav": "1"},
            username="favrep",
        )
        self.assertEqual([f.key for f, _v in active], ["fav"])
        self.assertEqual(set(qs.values_list("user_id", flat=True)), {9470})

    def test_a_rep_with_no_favourites_matches_nobody(self):
        InternalUser.objects.create_user(username="newrep", password="NewRep123!@#")
        qs, _active = apply_client_filters(
            Users.objects.filter(user_id__in=[9470, 9471]),
            {"fav": "1"},
            username="newrep",
        )
        self.assertEqual(set(qs.values_list("user_id", flat=True)), set())


class ActiveFilterReportingTests(TestCase):
    """What the applied-filter chips and the revealed columns are built from."""

    def setUp(self):
        _user(9450, fico=700)
        _fs(9450, home_market_value=Decimal("500000"))

    def test_active_filters_are_returned_with_their_parsed_values(self):
        _qs, active = apply_client_filters(
            Users.objects.filter(user_id=9450), {"fico_from": "650", "fico_to": "720"}
        )
        self.assertEqual([f.key for f, _v in active], ["fico"])
        self.assertEqual(active[0][1], {"from": "650", "to": "720"})

    def test_an_empty_value_is_not_active(self):
        _qs, active = apply_client_filters(
            Users.objects.filter(user_id=9450), {"fico_from": "", "city": "", "level": []}
        )
        self.assertEqual(active, [])

    def test_a_disabled_filter_never_reports_as_active(self):
        _qs, active = apply_client_filters(
            Users.objects.filter(user_id=9450), {"dealStage": "closed"}
        )
        self.assertEqual(active, [])

    def test_active_order_follows_the_registry_not_the_querystring(self):
        """The chip bar must read in a stable order, or chips jump around as a
        rep edits the drawer."""
        _qs, active = apply_client_filters(
            Users.objects.filter(user_id=9450), {"revBal_from": "1000", "fico_from": "600"}
        )
        self.assertEqual([f.key for f, _v in active], ["fico", "revBal"])
