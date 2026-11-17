"""Which linked entity can a DSCR note actually be written to?

A business-purpose note is written to an entity, so the first underwriting
question is not which company is biggest but which one this person can
evidence authority over. The vendor's own signal is the recorded signature
count -- how many instruments carry this person's signature for that entity
-- and Secretary-of-State officer status is the corroborating record.

Input is an entity already through mapping.normalize_entity, so the
provenance chips are the contract rather than raw vendor keys. Pure: no I/O,
no vendor call, no credit spent.

Deliberately produces NO DSCR ratio, no max-loan figure and no eligibility
verdict. The feed carries no interest rate, therefore no payment, therefore
no ratio -- see the design note in
docs/superpowers/specs/2026-09-25-elementix-322-completion-design.md.
"""

# 100 recorded signatures. Below this the link is an unexplained edge rather
# than evidence of signing authority. CALIBRATION: confirm with George before
# this drives anything other than display.
SIGNATURE_FLOOR = 100

CAN_EVIDENCE = "Can evidence"
SIGNATURE_ONLY = "Signature only"
TOO_WEAK = "Too weak to vest"

DEFAULT_LIMIT = 6


def _signature_count(entity: dict) -> int:
    for chip in entity.get("provenance") or []:
        if chip.get("kind") == "signature":
            return chip.get("count") or 0
    return 0


def _has_sos_officer(entity: dict) -> bool:
    return any(chip.get("kind") == "sos" for chip in entity.get("provenance") or [])


def vesting_verdict(entity: dict) -> str:
    """One entity's verdict.

    SOS officer status alone does not qualify: being listed as an officer is
    not evidence of having signed the instruments the note would sit beside.
    """
    if _signature_count(entity) >= SIGNATURE_FLOOR:
        return CAN_EVIDENCE if _has_sos_officer(entity) else SIGNATURE_ONLY
    return TOO_WEAK


def vesting_candidates(entities, limit: int = DEFAULT_LIMIT) -> tuple[list[dict], int]:
    """Top `limit` entities by mortgage count, each with its verdict.

    Returns ``(candidates, remainder)``. The remainder is returned rather than
    discarded so the page can say "Top 6 of 13" -- a silently truncated list
    reads as the whole list, which is the class of failure this feature exists
    to avoid.

    Copies each entity rather than mutating it: the same normalized list is
    also rendered by the person page, and a verdict appearing there depending
    on whether this ran first is exactly the kind of order-dependent bug that
    is invisible in a test.
    """
    ranked = sorted(
        entities or [], key=lambda e: (e.get("mortgage_count") or 0), reverse=True
    )
    chosen = ranked[:limit]
    candidates = [{**e, "vesting_verdict": vesting_verdict(e)} for e in chosen]
    return candidates, max(0, len(ranked) - len(chosen))
