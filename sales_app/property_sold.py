"""Has the client already sold the house we are about to quote them on?

EXSTNGIMPL-325 A2, Zaur's Bucket A test:

    CRM name in lastSale.sellerNames AND not in ownerInfo.owner1/2 -> sold

User 178465 sold 7218 S UKRAINE ST on 2026-06-16 for $772,000, and the portal
still quotes $336,203 at 2.75% with $1,678.15/mo of savings. The parcel is now
owned by Heba Bandar; the lien the page reads is the Gallaghers' own $378,375
Freedom VA loan, still attached to the record under David Gallagher's name.
Rendering it puts a live mortgage on a house he does not own, and there is no
offer to make.

This runs on whatever parcel the lookup returned, so it is only meaningful
after A7: against the subdivision tract the sellers are "D R Horton Inc" and
this test returns a confident negative for a sale that certainly happened.

No network, no Django -- the rule is the whole of it.

On matching. Every owner and party name observed from this vendor is
"First [Middle] Last", and commas separate PEOPLE, not name parts:

    'Tammy N Gallagher, David E Gallagher'
    'QUINN A SAMPLE'
    'D R Horton Inc'

So a name is matched per comma-separated person, requiring the client's first
AND last name among that person's tokens. Matching against the whole string
instead would let "David Smith, Jane Gallagher" -- two strangers -- read as our
David Gallagher. A "Last, First" spelling would not match and would read as
"not sold", which is the pre-existing behaviour rather than a new wrong claim;
none has been seen from this vendor.
"""

import re
from typing import Any, Dict, List, Optional

_TOKEN = re.compile(r"[^A-Z0-9]+")
# Dropped rather than split on: the vendor spells O'Brien both "O'BRIEN" and
# "OBRIEN", and splitting would leave "BRIEN", which matches neither. Every
# other separator still splits, so "Smith-Jones" yields SMITH and JONES.
_ELIDED = re.compile(r"['\u2019`]")

# Dropped before matching: they are not distinguishing, and a client recorded
# without the suffix should still match a deed that carries one.
IGNORED_TOKENS = {"JR", "SR", "II", "III", "IV", "MR", "MRS", "MS", "DR"}


def name_tokens(name: Optional[str]) -> List[str]:
    """Upper-case alphanumeric tokens, suffixes and honorifics removed."""
    if not name:
        return []
    return [
        token
        for token in _TOKEN.split(_ELIDED.sub("", str(name).upper()))
        if token and token not in IGNORED_TOKENS
    ]


def split_people(blob: Optional[str]) -> List[str]:
    """One entry per person named in a vendor name field."""
    if not blob:
        return []
    return [part.strip() for part in str(blob).split(",") if part.strip()]


def person_is_named_in(first_name, last_name, blob) -> bool:
    """Is this specific person one of the people named in `blob`?

    Requires both names, so a client we only half know is never matched: a
    lone surname would make every Gallagher on the deed our client.
    """
    first = name_tokens(first_name)
    last = name_tokens(last_name)
    if not first or not last:
        return False

    wanted_first, wanted_last = first[0], last[-1]
    wanted_compound = "".join(last)
    for person in split_people(blob):
        tokens = name_tokens(person)
        if wanted_first not in tokens:
            continue
        if wanted_last in tokens or _spells(tokens, wanted_compound):
            return True
    return False


def _spells(tokens, wanted):
    """Do consecutive whole tokens join to exactly `wanted`?

    A compound surname is split differently by different sources: the CRM's
    "JUSTBOURGEOIS" is the deed's "Just Bourgeois", and the reverse. Whole
    tokens only, so "SMITH" never matches inside "GOLDSMITH".
    """
    for start in range(len(tokens)):
        joined = ""
        for token in tokens[start:]:
            joined += token
            if joined == wanted:
                return True
            if not wanted.startswith(joined):
                break
    return False


def sale_summary(data: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The sale facts the page reports in place of the mortgage panel."""
    last_sale = (data or {}).get("lastSale") or {}
    return {
        "sale_date": last_sale.get("saleDate"),
        "sale_amount": last_sale.get("saleAmount"),
        "buyers": last_sale.get("buyerNames"),
        "sellers": last_sale.get("sellerNames"),
    }


def client_has_sold(data: Optional[Dict[str, Any]], first_name, last_name) -> bool:
    """Zaur's Bucket A test, and nothing beyond it.

    Both halves are required. Appearing among the sellers is not enough on its
    own -- a refinance or a transfer between spouses can leave an owner named
    on the last sale -- and being absent from the owners is not enough either,
    because the vendor's owner fields are routinely thin and silence is not
    evidence of a sale.

    False whenever the data cannot answer. The cost of a wrong "sold" is a
    suppressed panel and a lost lead on a client who still owns their home;
    the cost of a missed sale is the status quo this fixes. Neither is free,
    so the claim is only made when the record actually supports it.
    """
    owner_info = (data or {}).get("ownerInfo") or {}
    last_sale = (data or {}).get("lastSale") or {}

    if not person_is_named_in(first_name, last_name, last_sale.get("sellerNames")):
        return False

    for field in ("owner1FullName", "owner2FullName"):
        if person_is_named_in(first_name, last_name, owner_info.get(field)):
            return False

    return True
