"""EXSTNGIMPL-356 review finding: the Household view has no way back.

Salvador, 2026-09-25: "Once a household is linked, there's no back button on
the Household view -- the only actions available are 'Unlink household' and
'View Client File'. A rep who lands here (e.g. after linking) has no way to
navigate back to where they came from without unlinking or jumping into a
client file."

A rep reaches this page from exactly three places: the soft-pull page's
"Spouse already linked" link, the client file's "View household" button, and
the redirect the Add spouse dialog performs after a link or a create. Each one
names itself in a `from` query parameter, and this page turns that back into a
link.

THE RULE THE TESTS BELOW PIN: `from` is never treated as a URL. It names a
route from a two-entry whitelist plus a user_id, and that user_id has to be a
member of the household being viewed. Anything else falls back to the clients
list. A back control that took a caller-supplied URL would be an open redirect
on a page reached from a link a rep can be sent.

Run this module on its own -- the full sales_app suite never finishes, because
test_database hangs on an unguarded amortization loop.
"""

from django.test import SimpleTestCase
from django.urls import reverse

from sales_app.models import Household, HouseholdMember
from sales_app.tests.test_add_spouse_356 import AddSpouseBase, make_fin, make_user
from sales_app.utils import household as household_utils


class TestResolveBackTarget(SimpleTestCase):
    """The pure rule. No database and no Django URL machinery, so it stays in
    utils/household.py, which is deliberately free of both."""

    MEMBERS = (41, 77)

    def resolve(self, raw):
        return household_utils.resolve_back_target(raw, self.MEMBERS)

    def test_no_parameter_has_no_back_target(self):
        self.assertIsNone(self.resolve(None))
        self.assertIsNone(self.resolve(""))

    def test_the_soft_pull_page_resolves_to_the_soft_pull_route(self):
        self.assertEqual(self.resolve("softpull:41"), ("soft_pull_view", 41))

    def test_the_client_file_resolves_to_the_client_route(self):
        self.assertEqual(self.resolve("client:77"), ("user_detail", 77))

    def test_a_user_outside_this_household_is_refused(self):
        # The load-bearing check. Without it, ?from=client:<anyone> turns this
        # page into a link generator pointing at an arbitrary client file.
        self.assertIsNone(self.resolve("client:999999"))

    def test_an_unknown_route_key_is_refused(self):
        self.assertIsNone(self.resolve("admin:41"))
        self.assertIsNone(self.resolve("logout:41"))

    def test_a_url_is_refused_rather_than_followed(self):
        # `from` is not a URL and is never used as one. If this ever returned
        # something truthy, the back control would be an open redirect.
        self.assertIsNone(self.resolve("https://evil.example/steal"))
        self.assertIsNone(self.resolve("//evil.example"))
        self.assertIsNone(self.resolve("/household/1/unlink/"))

    def test_a_non_numeric_user_id_is_refused(self):
        self.assertIsNone(self.resolve("softpull:abc"))
        self.assertIsNone(self.resolve("softpull:"))
        self.assertIsNone(self.resolve("softpull"))

    def test_a_malformed_value_is_refused_rather_than_raising(self):
        # A rep can paste anything into the address bar; this must not 500.
        for raw in ("softpull:41:extra", ":", "::", "softpull: 41", " ", "0"):
            self.assertIsNone(self.resolve(raw), raw)


class HouseholdBackNavBase(AddSpouseBase):
    """A linked household, which is the only state this page renders."""

    def setUp(self):
        super().setUp()
        self.spouse = make_user(
            "REBECCA", "JOHNSON", phone_number="+19195550199"
        )
        make_fin(self.spouse)
        self.household = Household.objects.create()
        for user_id, role in (
            (self.primary.user_id, HouseholdMember.Role.PRIMARY),
            (self.spouse.user_id, HouseholdMember.Role.SPOUSE),
        ):
            HouseholdMember.objects.create(
                household=self.household,
                user_id=user_id,
                role=role,
                link_source=HouseholdMember.LinkSource.MANUAL,
            )

    def get_household(self, query=""):
        return self.client.get(
            reverse("household_view", args=[self.household.id]) + query
        )


class TestTheBackControlExists(HouseholdBackNavBase):
    def test_the_household_page_renders_a_back_control(self):
        response = self.get_household()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="householdBackLink"')

    def test_with_no_referring_page_it_goes_to_the_clients_list(self):
        response = self.get_household()
        self.assertEqual(response.context["back_url"], reverse("user_list"))
        self.assertContains(response, "Back to clients")

    def test_the_back_control_is_not_a_form_and_writes_nothing(self):
        # The complaint was that the only controls here mutate or leave. A
        # back link must be a plain GET anchor.
        body = response_body(self.get_household())
        anchor = body[body.index('id="householdBackLink"') :]
        anchor = anchor[: anchor.index("</a>")]
        self.assertNotIn("<form", anchor)
        self.assertNotIn("method=", anchor)


class TestItMatchesEveryOtherScreensHeader(HouseholdBackNavBase):
    """Salvador, 2026-09-29 (comment 17396), on the shipped version: "Can we
    please have it be the same as the other screens where the back button is
    TOP RIGHT with the logout."

    Every other page in this app -- soft_pull, user_detail, property_detail,
    user_list and eleven more -- puts Back then Logout in a
    `ul.navbar-nav.ml-auto` inside the navbar. `ml-auto` is what pushes the
    pair to the right, so these assert the structure that produces the
    placement rather than the placement itself.
    """

    def nav(self):
        body = response_body(self.get_household())
        start = body.index("<nav")
        return body[start : body.index("</nav>", start)]

    def test_the_back_control_lives_in_the_navbar(self):
        self.assertIn('id="householdBackLink"', self.nav())

    def test_the_back_control_is_in_the_right_aligned_nav_list(self):
        nav = self.nav()
        listing = nav[nav.index('class="navbar-nav ml-auto"') :]
        self.assertIn('id="householdBackLink"', listing)

    def test_the_page_offers_logout_like_every_other_screen(self):
        # household.html was the ONLY template in the app with no Logout at
        # all. Salvador's "with the logout" assumes one is there to sit beside.
        nav = self.nav()
        self.assertIn(reverse("logout"), nav)
        self.assertIn("Logout", nav)

    def test_back_comes_before_logout(self):
        nav = self.nav()
        self.assertLess(
            nav.index('id="householdBackLink"'),
            nav.index("Logout"),
            "every other screen orders them Back then Logout",
        )

    def test_the_old_above_the_title_link_is_gone(self):
        # Moved, not duplicated -- two back controls would be worse than none.
        body = response_body(self.get_household())
        self.assertEqual(body.count('id="householdBackLink"'), 1)
        self.assertNotIn("household-back-link", body)

    def test_the_label_still_names_where_it_goes(self):
        response = self.get_household(
            f"?from=softpull:{self.primary.user_id}"
        )
        self.assertContains(response, "Back to JAMES&#x27;s soft pull")


class TestTheBackControlReturnsWhereTheRepCameFrom(HouseholdBackNavBase):
    def test_it_returns_to_the_soft_pull_page(self):
        response = self.get_household(
            f"?from=softpull:{self.primary.user_id}"
        )
        self.assertEqual(
            response.context["back_url"],
            reverse("soft_pull_view", args=[self.primary.user_id]),
        )
        self.assertContains(response, "Back to JAMES&#x27;s soft pull")

    def test_it_returns_to_the_client_file(self):
        response = self.get_household(f"?from=client:{self.spouse.user_id}")
        self.assertEqual(
            response.context["back_url"],
            reverse("user_detail", args=[self.spouse.user_id]),
        )
        self.assertContains(response, "Back to REBECCA&#x27;s client file")

    def test_a_from_naming_someone_outside_the_household_is_ignored(self):
        outsider = make_user("ADAM", "PAIGE")
        response = self.get_household(f"?from=client:{outsider.user_id}")
        self.assertEqual(response.context["back_url"], reverse("user_list"))
        self.assertNotContains(response, f"/user/{outsider.user_id}/")

    def test_a_junk_from_falls_back_instead_of_erroring(self):
        response = self.get_household("?from=https://evil.example/steal")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["back_url"], reverse("user_list"))
        self.assertNotContains(response, "evil.example")


class TestEveryEntryPointNamesItself(HouseholdBackNavBase):
    """A back control only works if the page that sent the rep here says so."""

    def test_the_soft_pull_page_link_names_the_soft_pull_page(self):
        response = self.client.get(
            reverse("soft_pull_view", args=[self.primary.user_id])
        )
        self.assertContains(
            response,
            f"/household/{self.household.id}/?from=softpull:"
            f"{self.primary.user_id}",
        )

    def test_the_client_file_link_names_the_client_file(self):
        response = self.client.get(
            reverse("user_detail", args=[self.primary.user_id])
        )
        self.assertContains(
            response,
            f"/household/{self.household.id}/?from=client:"
            f"{self.primary.user_id}",
        )


class TestAddSpouseRedirectNamesTheSoftPullPage(AddSpouseBase):
    """After Create and link, the dialog sends the rep straight here -- the
    exact case Salvador described as "e.g. after linking"."""

    def test_a_link_returns_a_household_url_carrying_the_soft_pull_page(self):
        spouse = make_user("REBECCA", "JOHNSON", phone_number="+19195550199")
        make_fin(spouse)
        search = self.post(action="search")
        self.assertEqual(search.status_code, 200)
        response = self.client.post(
            self.url(),
            {
                "first_name": "REBECCA",
                "last_name": "JOHNSON",
                "phone": "+1 (919) 555-0199",
                "email": "rebecca.johnson@example.com",
                "action": "link",
                "link_user_id": spouse.user_id,
            },
        )
        payload = response.json()
        self.assertTrue(payload["linked"], payload)
        self.assertIn(
            f"?from=softpull:{self.primary.user_id}",
            payload["household_url"],
        )

    def test_a_create_returns_a_household_url_carrying_the_soft_pull_page(self):
        self.post(action="search")
        response = self.client.post(
            self.url(),
            {
                "first_name": "REBECCA",
                "last_name": "JOHNSON",
                "phone": "+1 (919) 555-0199",
                "email": "rebecca.johnson@example.com",
                "action": "create",
            },
        )
        payload = response.json()
        self.assertTrue(payload["created"], payload)
        self.assertIn(
            f"?from=softpull:{self.primary.user_id}",
            payload["household_url"],
        )


def response_body(response):
    return response.content.decode()
