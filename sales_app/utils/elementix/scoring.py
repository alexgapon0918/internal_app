"""Score an Elementix trial response set against our own ground truth.

Three headline numbers, chosen so a trial produces a go/no-go figure rather
than a demo impression:

* match_rate      -- of the users we submitted, how many did they resolve at all
* entity_recall   -- of the entities we ALREADY know a user controls, how many
                     did they return (macro-average over gradable users)
* contact_accuracy-- of the contacts they handed back, how many agree with a
                     contact we have already verified ourselves. This is
                     precision, deliberately: it is the same shape as the "80%
                     verified contact accuracy" claim on their site, so the
                     trial number is directly comparable to the marketing one.

Users we cannot grade (no known entities / no verified contacts) are excluded
from the relevant denominator rather than scored as 0 or 1 -- otherwise the
headline mostly measures gaps in our own data.
"""

from __future__ import annotations

import re

from sales_app.utils.phone_utils import extract_phone_digits

_PUNCTUATION = re.compile(r"[^A-Z0-9\s]")
_WHITESPACE = re.compile(r"\s+")

# Trailing corporate forms. We hold "Nationstar Mortgage" while a recorded deed
# says "NATIONSTAR MORTGAGE, LLC" -- without folding these, real lender recall
# reads as ~0% and we would reject a vendor over a punctuation artifact.
_CORPORATE_SUFFIXES = frozenset(
    {
        "LLC", "LLP", "LP", "PLLC", "LC", "PC",
        "INC", "INCORPORATED", "CORP", "CORPORATION",
        "CO", "COMPANY", "LTD", "NA",
    }
)


def normalize_entity_name(name: str) -> str:
    """Fold entity spelling so "Onyx Equities, L.L.C." == "ONYX EQUITIES LLC".

    Periods are dropped before other punctuation so the dotted form of a suffix
    collapses onto the undotted one instead of splitting into tokens.

    KNOWN LIMIT: this folds spelling, not identity. A rebrand or DBA
    ("Nationstar Mortgage" -> "Mr. Cooper") still reads as a miss, so a low
    recall number deserves a manual look at the near-misses before it is
    treated as a vendor failure.
    """
    if not name:
        return ""
    folded = name.upper().replace(".", "")
    folded = _PUNCTUATION.sub(" ", folded)
    tokens = _WHITESPACE.sub(" ", folded).strip().split()

    # Never strip to nothing: a company named "LLC" must not normalize to the
    # empty string and then compare equal to every other stripped-empty name.
    while len(tokens) > 1 and tokens[-1] in _CORPORATE_SUFFIXES:
        tokens.pop()

    return " ".join(tokens)


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def _entity_set(names) -> set[str]:
    return {n for n in (normalize_entity_name(x) for x in (names or [])) if n}


def _contact_set(response: dict) -> list[str]:
    """Contacts the vendor returned, normalized and tagged so an email can
    never accidentally compare equal to a phone."""
    contacts = [f"e:{normalize_email(e)}" for e in (response.get("emails") or [])]
    contacts += [f"p:{extract_phone_digits(p)}" for p in (response.get("phones") or [])]
    return [c for c in contacts if c not in ("e:", "p:")]


def _verified_contact_set(row: dict) -> set[str]:
    verified = {f"e:{normalize_email(e)}" for e in (row.get("verified_emails") or [])}
    verified |= {f"p:{extract_phone_digits(p)}" for p in (row.get("verified_phones") or [])}
    return {c for c in verified if c not in ("e:", "p:")}


def score_cohort(ground_truth: list[dict], responses: dict[int, dict]) -> dict:
    """Compare vendor responses to what we already know about the same users.

    ``ground_truth`` is the cohort we submitted, one dict per user.
    ``responses`` maps user_id -> normalized vendor match (see mapping.py).
    """
    submitted = len(ground_truth)
    matched = 0
    recalls: list[float] = []
    contacts_returned = 0
    contacts_correct = 0

    for row in ground_truth:
        response = responses.get(row["user_id"]) or {}
        if response.get("matched"):
            matched += 1

        known = _entity_set(row.get("known_entities"))
        if known:
            found = _entity_set(response.get("entities"))
            recalls.append(len(known & found) / len(known))

        verified = _verified_contact_set(row)
        if verified:
            returned = _contact_set(response)
            contacts_returned += len(returned)
            contacts_correct += sum(1 for c in returned if c in verified)

    return {
        "submitted": submitted,
        "matched": matched,
        "match_rate": matched / submitted if submitted else 0.0,
        "entity_recall": sum(recalls) / len(recalls) if recalls else 0.0,
        "entity_recall_users": len(recalls),
        "contact_accuracy": (
            contacts_correct / contacts_returned if contacts_returned else 0.0
        ),
        "contacts_returned": contacts_returned,
        "contacts_correct": contacts_correct,
    }
