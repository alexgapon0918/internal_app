"""Build a blind Elementix submission and the local key back to our users.

Blind means the vendor gets identity only -- who the person is and where they
live -- and nothing about the answers we are grading them against. They never
see the entities we already know about, and they never see a contact we have
already verified. Anything else turns the trial into an echo test.

The correlation key is an opaque ref rather than our user_id, so a vendor
cannot join submissions together across trials or infer the size/shape of our
book from the identifiers.
"""

from __future__ import annotations

import hashlib

# Salt is fixed, not secret: it only has to keep refs from being a plain hash
# of a small integer, which would be trivially reversible by brute force.
_REF_SALT = "elementix-trial-v1"

# The exact field set that leaves our system. Locked by test so a future edit
# cannot quietly widen it.
SUBMISSION_FIELDS = (
    "ref",
    "first_name",
    "last_name",
    "address",
    "city",
    "state",
    "zip_code",
)


def ref_for_user(user_id: int) -> str:
    """Stable opaque token for a user. Deterministic so re-runs line up."""
    digest = hashlib.sha256(f"{_REF_SALT}:{user_id}".encode()).hexdigest()
    return f"ELX-{digest[:12].upper()}"


def build_submission(cohort: list[dict]) -> tuple[list[dict], dict[str, int]]:
    """Return (rows to send, ref -> user_id map to keep locally).

    Built by allow-list, never by deleting sensitive keys from the source row:
    a new ground-truth field added upstream must not silently start shipping.
    """
    rows: list[dict] = []
    ref_map: dict[str, int] = {}

    for row in cohort:
        ref = ref_for_user(row["user_id"])
        ref_map[ref] = row["user_id"]
        submission = {"ref": ref}
        for field in SUBMISSION_FIELDS:
            if field != "ref":
                submission[field] = row.get(field) or ""
        rows.append(submission)

    return rows, ref_map
