"""Shape translation for DataMoon's Enrichment API.

Transport lives in client.py; this module decides what a response MEANS and,
more importantly, what of it we are willing to keep.

Two guards live here because this is the only door into our database:

1. IDENTITY. A phone lookup matches a household, not a person. On 2026-09-28,
   uid 371797 (Victoria Lawson in our records) returned *Ronald* Lawson -- same
   surname, same street, same zip, different human. 1 of 5 real matches. Taking
   the first identity on trust would attribute a spouse's credit, income and
   veteran status to the client.

2. ALLOWLIST. ECOA/Reg B prohibits sex, marital status and age as a basis for
   a credit decision, and DataMoon returns all three plus close proxies
   (education, generation, children in household). Same reasoning as
   elementix.client._BLOCKED_PARAMS: a policy document can be ignored, a
   frozenset in the ingest path cannot. It is an allowlist rather than a
   blocklist so a field the vendor adds next month is dropped by default
   instead of being stored because nobody thought to ban it.
"""

from __future__ import annotations

# Everything we are willing to keep out of identity["data"].
#
# Deliberately absent, and NOT to be added without a compliance conversation:
# gender, maritalStatus, age, birthYear, birthDate, education, generation,
# numChildrenHh, childrenHh, occupationDetail, urbanicity.
ALLOWED_DATA_FIELDS = frozenset(
    {
        # Property -- the refi-relevant half.
        "homeValue",
        "homePrice",
        "homeOwnership",
        "dwellingType",
        "lengthOfResidence",
        # Capacity. Ranges and midpoints are marketing estimates, not bureau
        # or verified figures; see the naming note below.
        "creditRange",
        "creditMidpoints",
        "householdIncome",
        "householdIncomeMidpoint",
        "householdNetWorth",
        "householdNetWorthMidpoint",
        # Targeting signals we have no other source for.
        "veteranHh",
    }
)


def _identities(payload: dict) -> list[dict]:
    """The identity records in a vendor response.

    Non-dict entries are dropped rather than trusted. This module exists to
    be the hard boundary against a malformed vendor payload, so a stray null
    or string in the array must not reach a ``.get()`` and take the whole
    enrichment path down with an AttributeError.
    """
    raw = ((payload or {}).get("data") or {}).get("identities") or []
    return [identity for identity in raw if isinstance(identity, dict)]


def match_identity(payload: dict, first_name: str | None) -> dict | None:
    """The identity in ``payload`` that is actually our client, or None.

    A client with no first name on file is never matched: treating a missing
    name as "matches anything" would attribute a stranger's data to them.
    """
    if not first_name or not str(first_name).strip():
        return None

    wanted = str(first_name).strip().casefold()
    for identity in _identities(payload):
        if str(identity.get("firstName") or "").strip().casefold() == wanted:
            return identity
    return None


#: The three things a lookup can turn out to be. Stored verbatim on
#: DataMoonEnrichment.outcome.
MATCHED = "matched"
NO_MATCH = "no_match"
IDENTITY_REJECTED = "identity_rejected"


def classify(payload: dict, first_name: str | None) -> tuple[str, dict | None, str]:
    """What this lookup was: ``(outcome, identity, vendor_first_name)``.

    ``match_identity`` returns None for two different events and a snapshot
    must not conflate them. NO_MATCH means the vendor has no record of this
    household. IDENTITY_REJECTED means it returned one and the guard refused
    it -- the Lawson case, 1 of 5 real matches on 2026-09-28. Collapsing the
    second into the first would destroy the only evidence that the guard fired.

    ``vendor_first_name`` is what the vendor called the person. It is recorded
    for auditing the guard and is never sent to the rep: which other human
    lives at that address is a third-party disclosure.
    """
    identities = _identities(payload)
    if not identities:
        return NO_MATCH, None, ""

    identity = match_identity(payload, first_name)
    if identity is None:
        return IDENTITY_REJECTED, None, str(identities[0].get("firstName") or "")

    return MATCHED, identity, str(identity.get("firstName") or "")


def enrichment_fields(identity: dict) -> dict:
    """The allowlisted subset of an identity's ``data`` block.

    Field names are kept as the vendor spells them. In particular the credit
    estimate stays ``creditMidpoints`` and is never called ``fico``: measured
    against our stored FICO on 2026-09-28 it was right twice, borderline once
    and wrong by 88 points once out of five. It must not reach users.fico.
    """
    data = (identity or {}).get("data") or {}
    return {k: v for k, v in data.items() if k in ALLOWED_DATA_FIELDS}


# Display labels, kept here rather than in the template.
#
# templates/ is policed by test_print_copy for hardcoded program words, and
# "Veteran in household" is one. That guard is aimed at client-facing copy and
# this is a rep-facing data label, but it is right that a template is the wrong
# home for it: the server already decides which fields may be shown, so it
# should say what they are called too. Ordered -- the page renders them in this
# sequence.
FIELD_LABELS = (
    ("homeValue", "Est. home value"),
    ("homePrice", "Est. purchase price"),
    ("homeOwnership", "Ownership"),
    ("dwellingType", "Dwelling"),
    ("lengthOfResidence", "Years at address"),
    ("creditRange", "Credit range (estimate)"),
    ("creditMidpoints", "Credit midpoint (estimate)"),
    ("householdIncome", "Household income"),
    ("householdIncomeMidpoint", "Household income (midpoint)"),
    ("householdNetWorth", "Household net worth"),
    ("householdNetWorthMidpoint", "Net worth (midpoint)"),
    ("veteranHh", "Veteran in household"),
)

# Vendor 0/1 flags. Rendered server-side so the page needs no branch on a
# field name -- which is what put the word in a template in the first place.
_BOOLEAN_FIELDS = frozenset({"veteranHh"})


def display_rows(fields: dict) -> list[dict]:
    """``fields`` as ordered, display-ready {label, value} pairs.

    Anything without a label still appears, under its raw key, so a field
    added to the allowlist is visible rather than silently dropped.
    """
    labels = dict(FIELD_LABELS)
    order = {k: i for i, (k, _) in enumerate(FIELD_LABELS)}
    rows = []
    for key in sorted(fields, key=lambda k: (order.get(k, len(order)), k)):
        value = fields[key]
        if key in _BOOLEAN_FIELDS:
            value = "Yes" if value else "No"
        rows.append({"key": key, "label": labels.get(key, key), "value": value})
    return rows


def dnc_numbers(identity: dict) -> list[str]:
    """Numbers on this identity the vendor flags Do-Not-Call.

    Non-dict entries are dropped for the same reason ``_identities`` drops
    them, and it matters more here: this runs BEFORE the snapshot is written,
    so an AttributeError on a stray null aborts the request and throws away a
    vendor answer we have already paid for, without ever reaching the write's
    try/except.
    """
    return [
        str(p.get("phone"))
        for p in ((identity or {}).get("phones") or [])
        if isinstance(p, dict) and p.get("dnc")
    ]
