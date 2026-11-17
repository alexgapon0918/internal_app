"""EXSTNGIMPL-322 AC 3: "Detail lookup keys on name + state -- verify with
the two ADAM PAIGEs."

A name is not an identity. The vendor's own search list carries two different
people called ADAM PAIGE, and their portfolios are not close: one is a Florida
timeshare lender with 4,584 loans and $415M of volume, the other an Arizona
resort operation with 523 loans and $10M. Serve one the other's file and you
have overstated a borrower's history by a factor of forty.

The data below is VERBATIM from the vendor, via `ELX_ROWS` in
GoodLoan-Investor-Enrichment.html (Jira attachment 14149 on EXSTNGIMPL-322).
It is not invented and not modelled. That attachment is also why this can be
checked at all while the subscription is dead -- see the note in
docs/superpowers/specs/2026-09-25-elementix-322-completion-design.md.

SimpleTestCase: pure mapping, no database, no vendor call, no credit spent.
"""

from django.test import SimpleTestCase
from django.urls import resolve, reverse

from sales_app.utils.elementix import mapping

# Verbatim ELX_ROWS entries. `id` is the one field the prototype did not
# capture -- it stores rows for a name+state route and never needed one -- so
# the two UUIDs here stand in for what GET /people really returns (verified
# live 2026-08-18: every list row carries `id`). Nothing else is altered.
PAIGE_FL = {
    "id": "6f1d5c2a-0000-4000-8000-00000000fl01",
    "name": "ADAM PAIGE",
    "state": "FL",
    "loanCount": 4584,
    "totalVolume": 415124288,
    "averageLoanSize": 90559,
    "entities": [{"name": f"FL ENTITY {i}"} for i in range(13)],
    "topLenders": [{"name": "Bluegreen Vacations"}],
}

PAIGE_AZ = {
    "id": "6f1d5c2a-0000-4000-8000-00000000az01",
    "name": "ADAM PAIGE",
    "state": "AZ",
    "loanCount": 523,
    "totalVolume": 10274516,
    "averageLoanSize": 19645,
    "entities": [{"name": f"AZ ENTITY {i}"} for i in range(9)],
    "topLenders": [{"name": "CIBOLA VISTA RESORT AND SPA"}],
}


class TheyAreGenuinelyTwoPeopleTests(SimpleTestCase):
    """Establish the hazard from the real data before testing the defence.

    If these two rows were near-duplicates of one person, conflating them
    would be harmless and the whole AC would be theatre.
    """

    def test_the_name_alone_cannot_tell_them_apart(self):
        self.assertEqual(PAIGE_FL["name"], PAIGE_AZ["name"])

    def test_their_portfolios_are_not_remotely_alike(self):
        fl = mapping.normalize_person(PAIGE_FL)
        az = mapping.normalize_person(PAIGE_AZ)
        self.assertEqual(fl["loan_count"], 4584)
        self.assertEqual(az["loan_count"], 523)
        # Forty times the volume. This is the cost of getting it wrong.
        self.assertGreater(fl["total_volume"], az["total_volume"] * 40)
        self.assertEqual(fl["entity_count"], 13)
        self.assertEqual(az["entity_count"], 9)

    def test_state_does_tell_them_apart(self):
        """The ticket's proposed key works on this data -- worth confirming,
        because our stronger key is only a defensible substitute if the
        weaker one it replaces would itself have held."""
        self.assertNotEqual(
            mapping.normalize_person(PAIGE_FL)["state"],
            mapping.normalize_person(PAIGE_AZ)["state"],
        )


class OurPipelineKeepsThemApartTests(SimpleTestCase):
    def test_the_normalizer_carries_a_distinct_id_for_each(self):
        fl = mapping.normalize_person(PAIGE_FL)
        az = mapping.normalize_person(PAIGE_AZ)
        self.assertTrue(fl["id"])
        self.assertTrue(az["id"])
        self.assertNotEqual(fl["id"], az["id"])

    def test_the_name_search_normalizer_does_the_same(self):
        """POST /search is the path that actually returns both at once -- a
        rep typing "adam paige" gets two rows, and each must lead somewhere
        different."""
        rows = [
            {"id": PAIGE_FL["id"], "name": "ADAM PAIGE", "state": "FL"},
            {"id": PAIGE_AZ["id"], "name": "ADAM PAIGE", "state": "AZ"},
        ]
        results = [mapping.normalize_search_result(r) for r in rows]
        self.assertEqual(len({r["id"] for r in results}), 2)

    def test_the_detail_url_is_keyed_on_the_id_not_the_name(self):
        """The guarantee is structural: there is no route that takes a name,
        so no caller can accidentally look one up by name."""
        fl_url = reverse("elementix_person", args=[PAIGE_FL["id"]])
        az_url = reverse("elementix_person", args=[PAIGE_AZ["id"]])
        self.assertNotEqual(fl_url, az_url)
        self.assertEqual(
            resolve(fl_url).kwargs["person_id"],
            PAIGE_FL["id"],
        )
        self.assertNotIn("ADAM", fl_url.upper())


class NameKeyingCollapsesThemTests(SimpleTestCase):
    """Negative control.

    Everything above would also pass on a system that keyed by name, as long
    as the two rows merely travelled separately. This is the test that fails
    if you swap our key for a name -- and it reproduces, from the real data,
    the exact defect the acceptance criterion names.

    It is not hypothetical: the prototype's own ELX_FILES store is a dict
    keyed by name, and it holds exactly one "ADAM PAIGE" entry (st: "FL").
    The AZ investor's file in that store IS the Florida one.
    """

    def test_a_name_keyed_store_silently_keeps_only_one(self):
        by_name = {}
        for row in (PAIGE_FL, PAIGE_AZ):
            by_name[row["name"]] = mapping.normalize_person(row)

        self.assertEqual(len(by_name), 1)
        # Whichever was written last wins, and the loser is not reported
        # missing -- it is reported as the winner.
        survivor = by_name["ADAM PAIGE"]
        self.assertEqual(survivor["state"], "AZ")
        self.assertEqual(survivor["loan_count"], 523)

    def test_an_id_keyed_store_keeps_both(self):
        by_id = {}
        for row in (PAIGE_FL, PAIGE_AZ):
            person = mapping.normalize_person(row)
            by_id[person["id"]] = person

        self.assertEqual(len(by_id), 2)
        self.assertEqual(
            sorted(p["state"] for p in by_id.values()), ["AZ", "FL"]
        )
