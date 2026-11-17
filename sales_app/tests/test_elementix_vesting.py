"""Vesting verdicts. Pure function, no database, no vendor call.

Operates on entities already through mapping.normalize_entity, so the input
is the provenance chip list -- not raw vendor keys. SimpleTestCase because
nothing here touches a database.
"""

from django.test import SimpleTestCase

from sales_app.utils.elementix import vesting


def entity(name="ACME LLC", mortgages=0, signatures=None, sos=False):
    """Build a normalized entity the way mapping.normalize_entity emits one."""
    provenance = []
    if signatures is not None:
        provenance.append(
            {
                "kind": "signature",
                "label": f"Signature x{signatures}",
                "count": signatures,
                "strength": 3,
            }
        )
    if sos:
        provenance.append(
            {"kind": "sos", "label": "SOS Officer", "count": None, "strength": 2}
        )
    return {
        "id": name.lower().replace(" ", "-"),
        "name": name,
        "state": "MD",
        "entity_type": "LLC",
        "region": None,
        "latest_transaction": "2026-02-01",
        "mortgage_count": mortgages,
        "is_principal": False,
        "provenance": provenance,
    }


class VestingVerdictTests(SimpleTestCase):
    def test_signatures_and_sos_can_evidence(self):
        self.assertEqual(
            vesting.vesting_verdict(entity(signatures=140, sos=True)),
            vesting.CAN_EVIDENCE,
        )

    def test_signatures_without_sos_is_signature_only(self):
        self.assertEqual(
            vesting.vesting_verdict(entity(signatures=140)),
            vesting.SIGNATURE_ONLY,
        )

    def test_exactly_at_the_floor_still_counts(self):
        # Boundary: the rule is >= 100, not > 100.
        self.assertEqual(
            vesting.vesting_verdict(entity(signatures=100)),
            vesting.SIGNATURE_ONLY,
        )

    def test_one_below_the_floor_is_too_weak(self):
        self.assertEqual(
            vesting.vesting_verdict(entity(signatures=99, sos=True)),
            vesting.TOO_WEAK,
        )

    def test_sos_alone_is_not_enough(self):
        # An SOS officer record without recorded signatures does not evidence
        # signing authority over the instruments themselves.
        self.assertEqual(
            vesting.vesting_verdict(entity(sos=True)), vesting.TOO_WEAK
        )

    def test_no_provenance_at_all_is_too_weak(self):
        self.assertEqual(vesting.vesting_verdict(entity()), vesting.TOO_WEAK)


class VestingCandidateTests(SimpleTestCase):
    def test_ranked_by_mortgage_count_descending(self):
        entities = [
            entity("SMALL LLC", mortgages=2),
            entity("BIG LLC", mortgages=19),
            entity("MID LLC", mortgages=7),
        ]
        candidates, _ = vesting.vesting_candidates(entities)
        self.assertEqual(
            [c["name"] for c in candidates], ["BIG LLC", "MID LLC", "SMALL LLC"]
        )

    def test_each_candidate_carries_its_verdict(self):
        candidates, _ = vesting.vesting_candidates(
            [entity("ACME LLC", mortgages=3, signatures=120, sos=True)]
        )
        self.assertEqual(candidates[0]["vesting_verdict"], vesting.CAN_EVIDENCE)

    def test_the_remainder_is_reported_not_dropped(self):
        # "Top 6 of 13" -- a silently truncated list reads as the whole list.
        entities = [entity(f"E{i} LLC", mortgages=i) for i in range(13)]
        candidates, remainder = vesting.vesting_candidates(entities, limit=6)
        self.assertEqual(len(candidates), 6)
        self.assertEqual(remainder, 7)

    def test_no_entities_yields_nothing_and_no_remainder(self):
        self.assertEqual(vesting.vesting_candidates([]), ([], 0))
        self.assertEqual(vesting.vesting_candidates(None), ([], 0))

    def test_the_input_list_is_not_mutated(self):
        entities = [entity("ACME LLC", mortgages=3, signatures=120)]
        vesting.vesting_candidates(entities)
        self.assertNotIn("vesting_verdict", entities[0])
