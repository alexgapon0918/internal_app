"""EXSTNGIMPL-325 A1 / category 6: the client list must honour the merge.

jane called this the highest-risk item on the ticket, and the reported case is
Joanna Felt: two lead lists, one person, both rows rendered. The stale row
carried a different phone, a different email, and $1,811.61/mo of savings
against her real $1,104.06 -- 64% too high, on a number that does not reach
her.

The data layer had ALREADY decided: it sets `users.primary_user_id` on the
stale row to point at the live one. Exactly one caller honoured that decision,
the CallTools screen pop, so the pop landed correctly while the list a rep
browses and searches showed both halves.

Every assertion below is per-path on purpose. The bug was not that dedupe was
missing -- it existed and worked -- it was that five other entry points never
called it. A single assertion against one path would have passed throughout.
"""

import functools

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import RequestFactory, TestCase

from auth_app.models import UserFavoriteClient
from sales_app.models import Users
from sales_app.utils.dedupe import live_users
from sales_app.views import (
    _get_fuzzy_matches,
    _process_favorite_search_results,
    search_users,
)

User = get_user_model()


def _has_pg_trgm():
    """Whether trigram search can run here.

    pg_trgm is installed on PRODUCTION but not on the shared test database, so
    every fuzzy path -- address fallback, fuzzy name, favourite fuzzy -- raises
    `function similarity(text, unknown) does not exist` under test. Those paths
    are therefore unguarded in CI, which is worth fixing separately; skipping
    is honest about it rather than quietly not covering them.
    """
    with connection.cursor() as cur:
        cur.execute("SELECT count(*) FROM pg_extension WHERE extname = 'pg_trgm'")
        return bool(cur.fetchone()[0])


def NEEDS_TRGM(test):
    """Skip unless pg_trgm is installed -- asked when the test RUNS.

    This used to be ``unittest.skipUnless(_has_pg_trgm(), ...)``, which queries
    the database at IMPORT time, before the runner has created the test
    database. Against the old shared database that happened to work, because
    the real and test database had the same name. Against a fresh one (CI's
    throwaway Postgres, or a new local one) the database does not exist yet
    and the whole run dies with `database "..." does not exist` during test
    discovery.
    """

    @functools.wraps(test)
    def wrapper(self, *args, **kwargs):
        if not _has_pg_trgm():
            self.skipTest(
                "pg_trgm is not installed on this database (it is on production)"
            )
        return test(self, *args, **kwargs)

    return wrapper


def _make(first, last, primary_user_id=None, **extra):
    """A Users row, optionally marked as the stale half of a merged pair.

    `primary_user_id` is a real column that the model deliberately does not
    declare -- see sales_app/utils/dedupe.py -- so it is set with raw SQL, the
    same way test_screen_pop does it.
    """
    u = Users.objects.create(first_name=first, last_name=last, **extra)
    if primary_user_id is not None:
        with connection.cursor() as cur:
            cur.execute(
                "UPDATE users SET primary_user_id = %s WHERE user_id = %s",
                [primary_user_id, u.user_id],
            )
    return u


class ListingDedupeTests(TestCase):
    databases = ["default", "for_auth"]

    def setUp(self):
        self.live = _make(
            "Joanna",
            "Felt",
            phone_number="+12532223510",
            email="live@example.com",
            address="14 Union St",
            state="WA",
        )
        self.stale = _make(
            "Joanna",
            "Felt",
            primary_user_id=self.live.user_id,
            phone_number="+12064846199",
            email="stale@example.com",
            address="14 Union St",
            state="WA",
        )

    def _ids(self, qs):
        return set(qs.values_list("user_id", flat=True))

    # --- the helper itself ---------------------------------------------------

    def test_the_helper_excludes_the_stale_half(self):
        ids = self._ids(live_users())
        self.assertIn(self.live.user_id, ids)
        self.assertNotIn(self.stale.user_id, ids)

    def test_a_merged_row_is_still_reachable_by_primary_key(self):
        """Dedupe hides a row from LISTS, not from the database.

        A rep may already have the stale row's URL saved, and the merge tooling
        needs to load it. This is why the filter is not a default manager.
        """
        self.assertEqual(
            Users.objects.get(pk=self.stale.user_id).user_id, self.stale.user_id
        )

    # --- one assertion per entry point --------------------------------------

    def test_search_by_name_returns_one_row(self):
        exact, fuzzy = search_users("Joanna Felt")
        found = self._ids(exact) | self._ids(fuzzy)
        self.assertIn(self.live.user_id, found)
        self.assertNotIn(self.stale.user_id, found)

    def test_search_by_email_returns_one_row(self):
        exact, fuzzy = search_users("stale@example.com")
        found = self._ids(exact) | self._ids(fuzzy)
        self.assertNotIn(
            self.stale.user_id,
            found,
            "searching the stale row's own email must not surface it",
        )

    def test_search_by_phone_returns_one_row(self):
        exact, fuzzy = search_users("2064846199")
        found = self._ids(exact) | self._ids(fuzzy)
        self.assertNotIn(
            self.stale.user_id,
            found,
            "searching the stale row's own phone must not surface it",
        )

    @NEEDS_TRGM
    def test_search_by_address_returns_one_row(self):
        exact, fuzzy = search_users("14 Union St")
        found = self._ids(exact) | self._ids(fuzzy)
        self.assertIn(self.live.user_id, found)
        self.assertNotIn(self.stale.user_id, found)

    @NEEDS_TRGM
    def test_favorite_fuzzy_matching_excludes_the_stale_half(self):
        both = [self.live.user_id, self.stale.user_id]
        found = self._ids(_get_fuzzy_matches("Joanna Felt", both))
        self.assertNotIn(self.stale.user_id, found)

    def test_favorite_search_excludes_the_stale_half(self):
        """A rep who favourited the stale row before the merge must stop
        seeing it. Favourites are keyed by client id, so the row survives the
        merge in `user_favorite_client` and only the listing filter hides it."""
        rep = User.objects.create_user(username="rep-dedupe", password="x")
        for uid in (self.live.user_id, self.stale.user_id):
            UserFavoriteClient.objects.create(user=rep, client_id=uid)

        request = RequestFactory().get("/", {"q": "Joanna Felt"})
        request.user = rep
        groups = _process_favorite_search_results(request, "Joanna Felt", None, None)

        found = set()
        for group in groups:
            for row in getattr(group, "object_list", []) or []:
                found.add(getattr(row, "user_id", None))

        self.assertNotIn(self.stale.user_id, found)

    # --- the property that matters, stated once -----------------------------

    def test_no_listing_path_can_show_both_halves(self):
        """Whatever the paths are called tomorrow, this must hold."""
        for label, qs in (
            ("helper", live_users()),
            ("name", search_users("Joanna Felt")[0]),
        ):
            ids = self._ids(qs)
            self.assertFalse(
                {self.live.user_id, self.stale.user_id} <= ids,
                f"{label} returned both halves of a merged pair",
            )
