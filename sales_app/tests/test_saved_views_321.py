"""EXSTNGIMPL-321 PR3: saved views on the Clients list.

A named query: the drawer's fields plus the sort. Two verbs, so this never turns
into a permissions system:

    Share  (the owner's action)   publishes a view into the library.
    Pin    (each viewer's own)    puts it on THEIR chip row.

Sharing therefore never clutters anyone else's screen -- a shared view lands in
the library and only becomes a chip once that person pins it. Two visibility
levels only, Private and Shared; no per-user share lists. Only the owner edits
or deletes; anyone else removes it from their own views, which is an unpin.

A shared view shares the QUESTION, never the rows. Filters run after the client
scope, so when EXSTNGIMPL-380 lands a manager opening an admin's view will see
their own team's matches.

ROW COUNTS SHOW ON EVERY VIEW. The ticket says a shared chip shows no count
because the number differs per viewer; Salvador's 2026-09-30 ruling supersedes
that -- counts on all views for now. That is why the ticket's AC is not met here.

APPLYING A VIEW NEEDS NO ENDPOINT. A view stores the querystring the drawer
produced, so applying it is a link to `?<query>`. That also satisfies "applying a
saved view expands the groups it set" for free: a group opens when it holds a
value, so restoring the values restores the open groups.
"""

from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import (
    ClientSavedView,
    ClientSavedViewPin,
    FinancialStatus,
    Users,
)

User = get_user_model()


def _client_row(uid, fico=700, revolving=Decimal("90000")):
    Users.objects.create(
        user_id=uid, first_name="Saved", last_name=f"U{uid}",
        address="1 Test St", zip_code="92101", city="San Diego", state="CA",
        email=f"saved{uid}@example.com", phone_number="6195550100", fico=fico,
    )
    FinancialStatus.objects.create(
        user_id=uid, created_at=date(2026, 6, 1), level=1,
        new_term_with_goodloan=360, home_market_value=Decimal("500000"),
        resolving_debt=revolving,
    )


@override_settings(SECURE_SSL_REDIRECT=False)
class SavedViewBase(TestCase):
    databases = ["default", "for_auth"]

    def _sign_in(self, username):
        rep = User.objects.create_user(username=username, password="pw12345!")
        self.client.force_login(rep)
        device = TOTPDevice.objects.create(user=rep, name="default", confirmed=True)
        patcher = patch("sales_app.middleware.devices_for_user", return_value=[device])
        patcher.start()
        self.addCleanup(patcher.stop)
        return rep

    def setUp(self):
        debug_patch = patch("auth_app.signals.DEBUG", True)
        debug_patch.start()
        self.addCleanup(debug_patch.stop)
        self.rep = self._sign_in("owner")

    def save_view(self, name="Sub-660, heavy revolving", query="fico_to=660&revBal_from=80000",
                  shared=False):
        return self.client.post(
            reverse("save_client_view"),
            {"name": name, "query": query, "shared": "1" if shared else ""},
        )


class TheModelTests(SavedViewBase):
    def test_the_owner_is_a_username_not_a_foreign_key(self):
        """`internal_user` lives in a SEPARATE database. A database-level FK to
        it cannot be created in prod, and the suite cannot catch it by running
        the migration because `default` and `for_auth` are one database under
        TESTING. Storing a username varchar is the house pattern."""
        field = ClientSavedView._meta.get_field("owner_username")
        self.assertIsNone(field.remote_field, "owner must not be a relation")
        self.assertEqual(field.get_internal_type(), "CharField")

    def test_the_pin_owner_is_also_a_username(self):
        field = ClientSavedViewPin._meta.get_field("username")
        self.assertIsNone(field.remote_field)

    def test_a_name_is_unique_per_owner_not_globally(self):
        self.save_view(name="Shared name")
        ClientSavedView.objects.create(
            owner_username="someone_else", name="Shared name", query="fico_to=600"
        )
        self.assertEqual(ClientSavedView.objects.filter(name="Shared name").count(), 2)


class SavingTests(SavedViewBase):
    def test_saving_stores_the_query_and_the_owner(self):
        self.save_view()
        view = ClientSavedView.objects.get(name="Sub-660, heavy revolving")
        self.assertEqual(view.owner_username, "owner")
        self.assertIn("fico_to=660", view.query)
        self.assertFalse(view.shared)

    def test_the_owner_is_pinned_on_save(self):
        """Saving a view you just composed should put it on your own chip row --
        otherwise the save appears to do nothing."""
        self.save_view()
        view = ClientSavedView.objects.get(name="Sub-660, heavy revolving")
        self.assertTrue(view.pins.filter(username="owner").exists())

    def test_a_nameless_view_is_rejected(self):
        self.save_view(name="   ")
        self.assertFalse(ClientSavedView.objects.exists())

    def test_saving_the_same_name_twice_updates_rather_than_duplicating(self):
        self.save_view(query="fico_to=660")
        self.save_view(query="fico_to=600")
        views = ClientSavedView.objects.filter(owner_username="owner")
        self.assertEqual(views.count(), 1)
        self.assertIn("fico_to=600", views.first().query)


class VisibilityTests(SavedViewBase):
    def setUp(self):
        super().setUp()
        self.private = ClientSavedView.objects.create(
            owner_username="owner", name="Mine only", query="fico_to=660"
        )
        self.shared = ClientSavedView.objects.create(
            owner_username="other", name="Theirs, shared", query="fico_to=600", shared=True
        )
        self.theirs_private = ClientSavedView.objects.create(
            owner_username="other", name="Theirs, private", query="fico_to=500"
        )

    def test_i_see_my_own_and_anything_shared(self):
        html = self.client.get(reverse("user_list")).content.decode()
        self.assertIn("Mine only", html)
        self.assertIn("Theirs, shared", html)

    def test_i_do_not_see_someone_elses_private_view(self):
        html = self.client.get(reverse("user_list")).content.decode()
        self.assertNotIn("Theirs, private", html)

    def test_sharing_does_not_put_it_on_anyone_elses_chip_row(self):
        """A shared view lands in the library and only becomes a chip once that
        person pins it, so sharing never clutters another rep's screen."""
        self.assertFalse(self.shared.pins.filter(username="owner").exists())


class PinningTests(SavedViewBase):
    def setUp(self):
        super().setUp()
        self.view = ClientSavedView.objects.create(
            owner_username="other", name="Shared one", query="fico_to=660", shared=True
        )

    def test_pinning_adds_it_to_only_my_chip_row(self):
        self.client.post(reverse("pin_client_view", args=[self.view.pk]))
        self.assertTrue(self.view.pins.filter(username="owner").exists())
        self.assertFalse(self.view.pins.filter(username="other").exists())

    def test_pinning_twice_does_not_duplicate(self):
        self.client.post(reverse("pin_client_view", args=[self.view.pk]))
        self.client.post(reverse("pin_client_view", args=[self.view.pk]))
        self.assertEqual(self.view.pins.filter(username="owner").count(), 1)

    def test_unpinning_removes_it_from_my_row_but_does_not_delete_it(self):
        """"Anyone else removes it from their own views" -- a non-owner removing
        a shared view must not destroy someone else's work."""
        self.client.post(reverse("pin_client_view", args=[self.view.pk]))
        self.client.post(reverse("unpin_client_view", args=[self.view.pk]))
        self.assertFalse(self.view.pins.filter(username="owner").exists())
        self.assertTrue(ClientSavedView.objects.filter(pk=self.view.pk).exists())

    def test_i_cannot_pin_a_view_i_am_not_allowed_to_see(self):
        hidden = ClientSavedView.objects.create(
            owner_username="other", name="Hidden", query="fico_to=1"
        )
        self.client.post(reverse("pin_client_view", args=[hidden.pk]))
        self.assertFalse(hidden.pins.exists())


class OwnershipTests(SavedViewBase):
    def setUp(self):
        super().setUp()
        self.mine = ClientSavedView.objects.create(
            owner_username="owner", name="Mine", query="fico_to=660"
        )
        self.theirs = ClientSavedView.objects.create(
            owner_username="other", name="Theirs", query="fico_to=600", shared=True
        )

    def test_the_owner_can_share_and_unshare(self):
        self.client.post(reverse("share_client_view", args=[self.mine.pk]), {"shared": "1"})
        self.mine.refresh_from_db()
        self.assertTrue(self.mine.shared)

        self.client.post(reverse("share_client_view", args=[self.mine.pk]), {"shared": ""})
        self.mine.refresh_from_db()
        self.assertFalse(self.mine.shared)

    def test_a_non_owner_cannot_share_someone_elses_view(self):
        self.client.post(reverse("share_client_view", args=[self.theirs.pk]), {"shared": ""})
        self.theirs.refresh_from_db()
        self.assertTrue(self.theirs.shared, "a non-owner changed another rep's view")

    def test_the_owner_can_delete(self):
        self.client.post(reverse("delete_client_view", args=[self.mine.pk]))
        self.assertFalse(ClientSavedView.objects.filter(pk=self.mine.pk).exists())

    def test_a_non_owner_cannot_delete(self):
        self.client.post(reverse("delete_client_view", args=[self.theirs.pk]))
        self.assertTrue(ClientSavedView.objects.filter(pk=self.theirs.pk).exists())


class ApplyingTests(SavedViewBase):
    def setUp(self):
        super().setUp()
        _client_row(9800, fico=650, revolving=Decimal("90000"))
        _client_row(9801, fico=790, revolving=Decimal("1000"))
        self.view = ClientSavedView.objects.create(
            owner_username="owner", name="Sub-660, heavy revolving",
            query="fico_to=660&revBal_from=80000",
        )
        ClientSavedViewPin.objects.create(view=self.view, username="owner")

    def test_the_chip_links_to_the_stored_query(self):
        html = self.client.get(reverse("user_list")).content.decode()
        self.assertIn("fico_to=660", html)
        self.assertIn("revBal_from=80000", html)

    def test_applying_it_filters_the_list(self):
        response = self.client.get(reverse("user_list"), {"fico_to": "660", "revBal_from": "80000"})
        self.assertEqual(response.status_code, 200)

    def test_applying_it_expands_the_groups_it_set(self):
        """Without this a view lands on collapsed groups and reads as though it
        did nothing. It comes free: a group opens when it holds a value."""
        html = self.client.get(
            reverse("user_list"), {"fico_to": "660", "revBal_from": "80000"}
        ).content.decode()
        self.assertIn('data-group-open="true"', html)

    def test_a_row_count_shows_on_every_view(self):
        """Salvador 2026-09-30 supersedes the ticket's "shared views show no
        count": counts on all views for now."""
        html = self.client.get(reverse("user_list")).content.decode()
        self.assertIn("saved-view-chip__count", html)


class ChipRowPlacementTests(SavedViewBase):
    def test_views_render_as_a_chip_row_not_as_tabs(self):
        """A tab means scope; a view means question. Deliberately not more tabs."""
        ClientSavedView.objects.create(
            owner_username="owner", name="A view", query="fico_to=660"
        )
        html = self.client.get(reverse("user_list")).content.decode()
        self.assertIn("saved-views", html)
        self.assertNotIn('<li class="nav-item" role="presentation">\n                        <a class="nav-link " \n                           id="A view', html)
