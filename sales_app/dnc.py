"""The internal Do-Not-Call blacklist (EXSTNGIMPL-265).

A person asks us not to contact them, a rep deletes their client row, and the
next purchased data batch imports them again. Nothing in the system remembers
the request once the row is gone. This module owns the record that survives it,
and the three keys we match a future batch against.

KEEP `normalize_phone` IN SYNC with `pipeline/common/phone.py` in the
`calculations` repo. The pipeline filters the incoming batch with its copy and
the portal writes the list with this one; if they disagree about what a phone
number is, a blacklisted person walks straight through the filter. This is the
same two-repo contract `pipeline/common/names.py` documents against
`sales_app/completeness/deed.name_matches`.
"""

import logging
import re

_NON_DIGIT = re.compile(r"\D")
_NON_ALNUM = re.compile(r"[^A-Z0-9]")

log = logging.getLogger(__name__)


def normalize_phone(phone):
    """A 10-digit comparison key, or None when the value cannot be one.

    None means "unusable as a key", never "no match". A caller must fall through
    to the other keys rather than treating None as a clean bill of health --
    4,273 production clients have no phone at all.
    """
    if not phone:
        return None
    digits = _NON_DIGIT.sub("", str(phone))
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) == 10:
        return digits
    return None


def normalize_email(email):
    """A lowercased, stripped email, or None.

    The `@` test is deliberately the only validation: this is a comparison key,
    not an address we will ever send to, and rejecting an odd-but-real address
    would drop a genuine DNC request on the floor.
    """
    if not email:
        return None
    text = str(email).strip().lower()
    if "@" not in text:
        return None
    return text


def name_zip_key(first_name, last_name, zip_code):
    """`FIRST|LAST|ZIP5`, or None when any part is missing.

    The zip is zero-padded to five. Production stores `7762` for a real
    Wall Township NJ client whose zip is 07762 -- comparing raw zips would miss
    every client in a leading-zero state (NJ, MA, CT, NH, ME, RI, VT, PR).

    Punctuation is stripped so O'Neill and ONeill are one person. Nothing looser
    than that: this key already carries the only real false-positive risk on the
    list, and production shows why -- jane asked us to blacklist a Joshua
    Barrington, and there is a SCOTT Barrington in the book who is a different
    human being. Surname alone would have suppressed him.
    """
    first = _NON_ALNUM.sub("", str(first_name or "").upper())
    last = _NON_ALNUM.sub("", str(last_name or "").upper())
    digits = _NON_DIGIT.sub("", str(zip_code or ""))
    if not first or not last or not digits:
        return None
    zip5 = digits[:5].zfill(5) if len(digits) < 5 else digits[:5]
    return f"{first}|{last}|{zip5}"


def find_blacklist_row(*, phone=None, email=None, first_name="", last_name="",
                       zip_code=""):
    """The existing blacklist row for this person, or None.

    Priority phone -> email -> name+zip, which is the SAME order the pipeline
    filter matches in (`report.py` in the calculations repo) and the same order
    `seed_dnc_blacklist` de-duplicates in. Keeping one implementation is the
    point: if "already on the list" meant something different in the importer,
    the admin screen and the pipeline, a person could be suppressed in one
    place and called from another.

    Takes already-normalized phone/email. Callers normalize on the way in, per
    the note on add_to_blacklist.
    """
    from sales_app.models import DncBlacklist

    if phone:
        row = DncBlacklist.objects.filter(phone_normalized=phone).first()
        if row is not None:
            return row
    if email:
        row = DncBlacklist.objects.filter(email=email).first()
        if row is not None:
            return row
    if first_name and last_name and zip_code:
        return DncBlacklist.objects.filter(
            first_name__iexact=first_name,
            last_name__iexact=last_name,
            zip_code=zip_code,
        ).first()
    return None


def find_client_for_contact(*, phone=None, email=None, first_name="",
                            last_name="", zip_code=""):
    """The client this blacklisted person is, or None.

    Same phone -> email -> name+zip precedence as everything else here, so
    "who gets suppressed" and "who the pipeline drops" cannot disagree.

    None is an ordinary answer, not a failure: the ticket explicitly covers
    people we never imported ("someone calls in cold and says take me off your
    list"). They go on the list with no client to flag.

    The name+zip fallback is last and requires all three parts for the reason
    name_zip_key documents -- a looser rule would take a different human being
    with the same surname.
    """
    from sales_app.models import Users

    if phone:
        # `endswith` on the normalized 10 digits, NOT a scan-and-normalize loop
        # over every client: there are ~225k of them and this runs on every
        # webhook delivery. It catches both shapes that occur in production --
        # E.164 (`+14075927660`, which is what prod actually stores, copied
        # from user.phone_number) and a bare `4075927660`.
        #
        # A client whose number is stored pre-formatted as `(407) 592-7660`
        # will NOT match here and falls through to email and name+zip. That is
        # the same trade the DNC admin search makes, and under-matching on this
        # path only costs a flag, never a wrong suppression.
        client = Users.objects.filter(phone_number__endswith=phone).first()
        if client is not None:
            return client
    if email:
        client = Users.objects.filter(email__iexact=email).first()
        if client is not None:
            return client
    if first_name and last_name and zip_code:
        wanted = name_zip_key(first_name, last_name, zip_code)
        if wanted:
            for candidate in Users.objects.filter(
                first_name__iexact=first_name, last_name__iexact=last_name
            ):
                if name_zip_key(
                    candidate.first_name, candidate.last_name, candidate.zip_code
                ) == wanted:
                    return candidate
    return None


def add_contact_to_blacklist(*, first_name="", last_name="", phone=None,
                             email=None, address="", city="", state="",
                             zip_code="", reason, added_by, notes=""):
    """Put a person on the blacklist who may not be a client at all.

    `add_to_blacklist` below needs a client object and keys on
    `source_user_id`. This path is for the people that cannot cover: a GHL
    contact or a cold caller who was never imported. The ticket names the case
    directly -- "A row going onto the DNC list does NOT depend on a user
    existing in the users table".

    Returns (row, created). Idempotent on the person, not on the request: a
    repeat delivery updates the row it already found rather than making a
    second one, and it CLEARS a previous removal, because someone asking again
    after being taken off in error is asking again.

    Returns (None, False) when there is no usable key. A name on its own is not
    safe to match on -- it would suppress strangers who share it -- and the
    table's own CHECK constraint refuses such a row anyway.
    """
    from sales_app.models import DncBlacklist

    raw_phone = str(phone or "").strip()
    phone = normalize_phone(raw_phone)
    email = normalize_email(email)
    first_name = (first_name or "").strip()
    last_name = (last_name or "").strip()
    zip_code = str(zip_code or "").strip()

    if not (phone or email or name_zip_key(first_name, last_name, zip_code)):
        return None, False

    existing = find_blacklist_row(
        phone=phone,
        email=email,
        first_name=first_name,
        last_name=last_name,
        zip_code=zip_code,
    )

    values = {
        "first_name": first_name,
        "last_name": last_name,
        "phone_normalized": phone,
        "email": email,
        "zip_code": zip_code,
        "reason": reason,
        "added_by": added_by,
        # A re-request reinstates -- same rule as add_to_blacklist.
        "removed_at": None,
        "removed_by": "",
        "removal_reason": "",
    }
    # Only overwrite the optional detail when this delivery actually carried
    # it. A sparse webhook payload must not blank an address we already hold.
    for key, value in (
        ("phone_raw", raw_phone[:32]),
        ("address", address),
        ("city", city),
        ("state", (state or "")[:2]),
        ("notes", notes),
    ):
        if value:
            values[key] = value

    if existing is not None:
        for key, value in values.items():
            setattr(existing, key, value)
        existing.save()
        return existing, False

    return DncBlacklist.objects.create(**values), True


def add_to_blacklist(user, *, reason, added_by, notes=""):
    """Copy a client onto the blacklist and return the row.

    Idempotent on the client: called twice for the same person it updates the
    existing row rather than making a second one, and it CLEARS a previous
    removal. Someone who asks again after being taken off in error is asking
    again, and the second request must win.

    Every key is normalized on the way in, not on the way out. The pipeline
    reads this table through a plain SQL export and joins on the stored value,
    so a raw `+1 (732) 801-4045` sitting in `phone_normalized` would match
    nothing and suppress nobody.
    """
    from sales_app.models import DncBlacklist

    defaults = {
        "first_name": user.first_name or "",
        "last_name": user.last_name or "",
        "phone_normalized": normalize_phone(getattr(user, "phone_number", None)),
        "phone_raw": (getattr(user, "phone_number", None) or "")[:32],
        "email": normalize_email(user.email),
        "address": user.address or "",
        "city": user.city or "",
        "state": (user.state or "")[:2],
        "zip_code": str(user.zip_code or ""),
        "reason": reason,
        "added_by": added_by,
        # Clearing these is the point: a re-request reinstates.
        "removed_at": None,
        "removed_by": "",
        "removal_reason": "",
    }
    if notes:
        defaults["notes"] = notes

    row, _created = DncBlacklist.objects.update_or_create(
        source_user_id=user.user_id, defaults=defaults
    )
    return row


def remove_from_blacklist(row_id, *, removed_by, removal_reason):
    """Deactivate one row. Returns True when this call is what did it.

    A soft delete, not a DELETE: the ticket asks for manual removal "with
    audit", and a DELETE leaves no audit.

    Conditional on `removed_at IS NULL`, and that condition is the whole
    design. `removed_by` and `removal_reason` ARE the audit trail this feature
    exists to produce, so a double submit must not overwrite the first
    remover's name and reason with the second's. A fetch-modify-save would,
    silently.

    False means "nothing to do" -- either no such row, or already removed. The
    two are indistinguishable from here by construction; the caller resolves
    the row first when it needs to tell them apart.
    """
    from django.utils import timezone

    from sales_app.models import DncBlacklist

    updated = DncBlacklist.objects.filter(
        id=row_id, removed_at__isnull=True
    ).update(
        removed_at=timezone.now(),
        removed_by=removed_by,
        removal_reason=removal_reason,
    )
    if updated:
        log.info(
            "DNC row %s taken off the list by %s: %s",
            row_id,
            removed_by,
            removal_reason,
        )
    return bool(updated)


def restore_to_blacklist(row_id, *, restored_by):
    """Reactivate a row removed in error. Returns True when this call did it.

    Clears ONLY `removed_at`. `removed_by` and `removal_reason` are kept on
    purpose: they record a removal that really happened, and undoing the
    suppression is not a reason to forget it. Until 2026-10-01 this cleared
    all three, which left the row byte-for-byte identical to one that had
    never been removed -- so a removal could be erased from the audit by a
    single click, with no reason required and no confirmation dialog.
    EXSTNGIMPL-265 exists to stop records of this kind being lost.

    Suppression is unaffected. `DncBlacklistQuerySet.active()` and the
    pipeline's `b1_export_list.py` both key on `removed_at IS NULL` alone, so
    a row whose `removal_reason` survived is exported and suppresses again.

    No reason is required, and that asymmetry is deliberate: putting somebody
    back on a do-not-call list is the safe direction, and demanding paperwork
    for it would discourage fixing a mistake.

    `restored_by` is logged rather than stored -- there is no `restored_by`
    column, and adding one to a table the pipeline reads deserves its own
    decision.
    """
    from sales_app.models import DncBlacklist

    updated = DncBlacklist.objects.filter(
        id=row_id, removed_at__isnull=False
    ).update(removed_at=None)

    if updated:
        log.info("DNC row %s put back on the list by %s", row_id, restored_by)
    return bool(updated)
