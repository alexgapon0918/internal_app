"""Choosing the right parcel when one address returns more than one.

EXSTNGIMPL-325 A7. PropertyDetail looked up *by address* returns a single
parcel, and when two APNs share a situs address the one it returns is not
necessarily the house. On user 178465 (7218 S UKRAINE ST, AURORA CO 80016) it
returns the subdivision tract:

    id 226913595  propertyType OTHER  estimatedValue $135  livingArea 0
    owner1 "Saddle Rock"   lastSale 2005 D R Horton builder transfer

while the client's actual house is a second parcel at the same address:

    id 3689327    propertyType SFR    estimatedValue $766,000  livingArea 2502
    owner1 "Heba Bandar"   lastSale 2026-06-16 $772,000
    sellerNames "Tammy N Gallagher, David E Gallagher"

Everything downstream reads the wrong parcel. It is why A2's sold test must
not ship first: run against 226913595 the test asks whether our client is in
`lastSale.sellerNames`, finds "D R Horton Inc", and returns a confident
negative for a house the client demonstrably sold.

AutoComplete ranks the house first for this query and returns both parcels, so
the repair is to stop trusting detail-by-address on its own: when the parcel it
hands back does not look like somewhere a person lives, search the address and
fetch the best candidate *by id*.

This module is the decision half only -- no network, no Django -- so the
heuristic can be tested against recorded vendor payloads.
"""

from typing import Any, Dict, Iterable, List, Optional

# A parcel carrying one of these is not a dwelling. The vendor uses OTHER for
# tracts, common areas and unclassified parcels; a blank type is the same
# absence of evidence.
NON_DWELLING_TYPES = {"OTHER"}

# $135 is the tract's "value" on 178465. The threshold only has to separate a
# placeholder from a house -- anything a lender would lend against clears it by
# two orders of magnitude, so it is set low deliberately. A legitimately cheap
# parcel that trips this costs one AutoComplete lookup and is then kept, since
# a better candidate has to beat it on the same test.
MIN_PLAUSIBLE_ESTIMATED_VALUE = 10_000

# Each candidate costs a PropertyDetail call against the shared monthly
# allowance (see completeness/budget.py). Two is enough for every duplicate
# seen so far -- 178465 returns exactly two parcels -- and bounds the spend a
# single page view can cause.
MAX_CANDIDATES_TO_TRY = 2


def _living_square_feet(data: Dict[str, Any]) -> Optional[int]:
    info = data.get("propertyInfo") or {}
    return info.get("livingSquareFeet")


def parcel_is_a_dwelling(data: Optional[Dict[str, Any]]) -> bool:
    """Does this parcel look like somewhere a person lives?

    Deliberately about the PARCEL, not about our client: ownership is A2's
    question and cannot be asked usefully until this one is answered on the
    right record.

    The ticket phrases the test as "propertyType OTHER, OR value implausibly
    small, OR living area 0". Taken as a plain OR that also rejects any record
    with a gap in it -- a dwelling the vendor simply has no estimate for --
    and each false reject spends two more calls against a shared monthly
    allowance on every page view. So the type is treated as decisive when it
    is present and residential, and the other two as corroboration for a
    parcel typed OTHER or not typed at all. The tract this exists for carries
    all three, so it is still rejected.
    """
    if not data:
        return False

    property_type = (data.get("propertyType") or "").strip().upper()
    if property_type and property_type not in NON_DWELLING_TYPES:
        # The vendor has classified it as a dwelling. Gaps elsewhere in the
        # record are vendor gaps, not evidence of the wrong parcel, and
        # treating them as such would spend two extra calls on every view of
        # any client whose record happens to be thin.
        return True

    # Type is OTHER or absent, which is what the tract looks like -- but on its
    # own it is weak. Require one corroborating absurdity before rejecting a
    # parcel, so the repair fires on records that are actually implausible
    # rather than merely incomplete.
    living_area = _living_square_feet(data)
    if not living_area:
        return False

    estimated_value = data.get("estimatedValue")
    if not estimated_value or estimated_value < MIN_PLAUSIBLE_ESTIMATED_VALUE:
        return False

    return True


def autocomplete_property_ids(
    payload: Optional[Dict[str, Any]],
    exclude_id: Optional[str] = None,
    limit: int = MAX_CANDIDATES_TO_TRY,
) -> List[str]:
    """Candidate parcel ids from an AutoComplete response, in vendor rank order.

    `searchType == "A"` is a street address; the endpoint also returns cities,
    counties and zips for the same query string, and those carry no parcel to
    fetch. The vendor's own ranking is kept rather than re-sorted: it put the
    house first on the case this exists for, and we have no better signal
    before spending a call to look.

    `exclude_id` drops the parcel we already hold, so a re-fetch is never spent
    on the record that just failed the test.
    """
    if not payload:
        return []

    rows: Iterable[Dict[str, Any]] = payload.get("data") or []
    if not isinstance(rows, list):
        # AutoComplete returns a list; PropertyDetail returns an object under
        # the same key. Anything else here means we are reading a payload this
        # function was not handed -- say nothing rather than raise, because the
        # caller's fallback is the parcel it already has.
        return []
    ids: List[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if (row.get("searchType") or "").strip().upper() != "A":
            continue
        candidate = row.get("id")
        if not candidate:
            continue
        candidate = str(candidate)
        if exclude_id is not None and candidate == str(exclude_id):
            continue
        if candidate in ids:
            continue
        ids.append(candidate)
        if len(ids) >= limit:
            break
    return ids
