"""Parse GoHighLevel (GHL) webhook payloads. EXSTNGIMPL-265 item 1.

Deliberately free of Django imports: this module knows GHL's payload shapes and
nothing about our database, so it can be read and tested on its own.

WHY TWO SHAPES. GHL can call us two different ways and we do not yet know which
one Salvador will configure, because setting it up is his side of the work:

  * a *workflow* webhook sends snake_case keys and `tags` as a comma-separated
    STRING ("hot-lead, DND, refi-2026")
  * a *marketplace-app* webhook sends camelCase keys and `tags` as a LIST

Accepting only one shape would mean the sync silently does nothing after he
finishes -- the receiver would return 200 and write nothing, which is the worst
possible failure for a compliance control. So both are accepted.
"""

from dataclasses import dataclass, field
from typing import Iterable, List, Optional, Sequence


@dataclass(frozen=True)
class GhlContact:
    """One GHL contact, flattened out of whichever payload shape arrived."""

    first_name: str = ""
    last_name: str = ""
    phone: str = ""
    email: str = ""
    address: str = ""
    city: str = ""
    state: str = ""
    # `postal_code`, not `zip_code`, and deliberately so. It is GHL's own term
    # for the field, and it keeps this value -- which arrives from a vendor and
    # has never been near our integer `users.zip_code` column -- distinct from
    # the one test_zip_code_readers polices. Padding happens where it belongs,
    # in dnc.name_zip_key at match time.
    postal_code: str = ""
    contact_id: str = ""
    location_id: str = ""
    tags: Sequence[str] = field(default_factory=tuple)


def _pick(body: dict, *keys: str) -> str:
    """First non-empty value among `keys`, as a stripped string.

    This is what makes the two payload shapes interchangeable: pass both
    spellings and take whichever arrived.
    """
    for key in keys:
        value = body.get(key)
        if value is None:
            continue
        text = str(value).strip()
        if text:
            return text
    return ""


def normalize_tag(tag) -> str:
    """Casefold and trim a tag for comparison.

    Comparison is on the WHOLE tag, never a substring: `dnd-pending` and
    `do-not-dnd` are not a DND request, and treating them as one would suppress
    people who never asked.
    """
    return str(tag or "").strip().casefold()


def extract_tags(raw) -> List[str]:
    """Normalized tags from either a list or a comma-separated string."""
    if raw is None:
        return []
    if isinstance(raw, str):
        parts: Iterable = raw.split(",")
    elif isinstance(raw, (list, tuple, set)):
        parts = raw
    else:
        return []
    return [t for t in (normalize_tag(p) for p in parts) if t]


def _location_id(body: dict) -> str:
    """`locationId` (app shape) or the nested `location.id` (workflow shape).

    Worth capturing even though nothing reads it yet: a Private Integration
    Token will not name its own sub-account, so the first real payload is how
    we learn the locationId that the blocked backfill and polling work need.
    """
    direct = _pick(body, "locationId", "location_id")
    if direct:
        return direct
    location = body.get("location")
    if isinstance(location, dict):
        return _pick(location, "id", "_id")
    return ""


def parse_dnd_webhook(body: dict, *, dnd_tags: Sequence[str]) -> Optional[GhlContact]:
    """Return the contact if the payload carries a DND tag, else None.

    `None` is a normal outcome, not an error: GHL will call us for tag changes
    we do not care about, and the caller answers those 200 so GHL stops
    retrying an event that can never qualify.
    """
    if not isinstance(body, dict):
        return None

    wanted = {normalize_tag(t) for t in (dnd_tags or ()) if normalize_tag(t)}
    if not wanted:
        return None

    tags = extract_tags(body.get("tags"))
    if not wanted.intersection(tags):
        return None

    return contact_from_payload(body)


def contact_from_payload(body: dict) -> GhlContact:
    """Flatten one contact from a webhook payload or a v2 API contact object.

    The API's contact objects use the marketplace-app (camelCase) spelling,
    so the same field picks serve the webhook and the backfill.
    """
    tags = extract_tags(body.get("tags"))
    return GhlContact(
        first_name=_pick(body, "first_name", "firstName"),
        last_name=_pick(body, "last_name", "lastName"),
        phone=_pick(body, "phone", "phone_number", "phoneNumber"),
        email=_pick(body, "email"),
        address=_pick(body, "address1", "address", "street_address"),
        city=_pick(body, "city"),
        state=_pick(body, "state"),
        postal_code=_pick(body, "postal_code", "postalCode", "zip", "zip_code"),
        contact_id=_pick(body, "contact_id", "contactId", "id", "_id"),
        location_id=_location_id(body),
        tags=tuple(tags),
    )


# Per-channel DND in GHL's own `dndSettings`. A status of "active" or
# "permanent" means the channel is off (GHL sets SMS to active on a STOP reply).
_DND_ON = {"active", "permanent"}

# What puts a person on OUR list. ISA-12 (2026-10-16) made the internal list
# suppress every channel, so only a DND that speaks for calls or texts may
# write a row: a DND tag (the rule the webhook already follows), GHL's global
# `dnd` switch, or a Call / SMS channel DND. An email-only unsubscribe is
# counted but not written -- turning it into a do-not-call would stop calls
# the person never objected to.
WRITE_SOURCES = frozenset({"tag", "dnd_all", "dnd_call", "dnd_sms"})


def dnd_sources(body: dict, *, dnd_tags: Sequence[str]) -> set:
    """Why this API contact counts as DND, as a set of source names.

    Empty set = not DND. Possible members: "tag", "dnd_all", and
    "dnd_<channel>" for each channel in `dndSettings` whose status is on
    (dnd_call, dnd_sms, dnd_email, dnd_whatsapp, dnd_gmb, dnd_fb).
    """
    if not isinstance(body, dict):
        return set()
    sources = set()
    wanted = {normalize_tag(t) for t in (dnd_tags or ()) if normalize_tag(t)}
    if wanted.intersection(extract_tags(body.get("tags"))):
        sources.add("tag")
    if body.get("dnd") is True:
        sources.add("dnd_all")
    settings = body.get("dndSettings")
    if isinstance(settings, dict):
        for channel, value in settings.items():
            status = value.get("status") if isinstance(value, dict) else None
            if normalize_tag(status) in _DND_ON:
                sources.add(f"dnd_{normalize_tag(channel)}")
    return sources
