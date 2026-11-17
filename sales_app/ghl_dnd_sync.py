"""Catch up GHL DND contacts the webhook never saw (EXSTNGIMPL-265 item 1).

The webhook (views.ghl_dnd_webhook) went live on 2026-10-07 and only sees tag
events from then on. Anyone tagged DND in GHL before that -- and anyone whose
event was lost (a GHL workflow paused, a delivery that failed past GHL's
retries) -- is still callable here. This module sweeps GHL and writes the
missing rows; `ghl_dnd_backfill` runs it.

WRITES ONLY WHAT IS MISSING. Unlike the webhook it never touches a row that is
already on file:

* an ACTIVE row is left exactly as it is;
* a REMOVED row is NOT reinstated. Someone here took that person off the list
  on purpose, with a reason on record; since the sync is one direction only,
  the DND tag stays on in GHL, and a sweep that reinstated every such row would
  make removal impossible (it would undo it every run). Those are counted as
  `removed_here_still_dnd_in_ghl` so a DNC manager can review them.

Matching, keys and the client flag are the webhook's own (`dnc.py`), so the
sweep and the webhook cannot disagree about who a person is.

Output is counts and DNC row ids only. Never a phone number, email or name.
"""

import logging
from collections import Counter
from dataclasses import dataclass, field

from django.db import connection, transaction

from sales_app.dnc import (
    add_contact_to_blacklist,
    find_blacklist_row,
    find_client_for_contact,
    name_zip_key,
    normalize_email,
    normalize_phone,
)
from sales_app.ghl import WRITE_SOURCES, contact_from_payload, dnd_sources

log = logging.getLogger(__name__)

# pg_try_advisory_lock key: two overlapping sweeps would both see "missing"
# and both create the row.
_LOCK_KEY = 265_000_001


@dataclass
class SyncReport:
    apply: bool
    scanned: int = 0
    dnd: int = 0
    by_source: Counter = field(default_factory=Counter)
    email_or_other_channel_only: int = 0
    no_usable_key: int = 0
    already_on_list: int = 0
    removed_here_still_dnd_in_ghl: int = 0
    removed_row_ids: list = field(default_factory=list)
    rows_created: int = 0
    clients_flagged: int = 0
    api_requests: int = 0

    def lines(self):
        verb = "created" if self.apply else "would create"
        flag = "flagged" if self.apply else "would flag"
        out = [
            f"mode: {'APPLY' if self.apply else 'DRY RUN (nothing written)'}",
            f"GHL contacts scanned: {self.scanned}",
            f"GHL API requests: {self.api_requests}",
            f"DND in GHL (any source): {self.dnd}",
        ]
        for source in sorted(self.by_source):
            out.append(f"  source {source}: {self.by_source[source]}")
        out += [
            f"DND on email/other channels only (not written): {self.email_or_other_channel_only}",
            f"no phone, email or name+ZIP (cannot be matched, not written): {self.no_usable_key}",
            f"already on the DNC list: {self.already_on_list}",
            f"removed from our list here, still DND in GHL (left removed): "
            f"{self.removed_here_still_dnd_in_ghl}",
            f"DNC rows {verb}: {self.rows_created}",
            f"clients {flag} do_not_call: {self.clients_flagged}",
        ]
        if self.removed_row_ids:
            ids = ", ".join(str(i) for i in sorted(self.removed_row_ids)[:50])
            more = len(self.removed_row_ids) - 50
            out.append(
                f"removed DNC row ids to review: {ids}"
                + (f" (+{more} more)" if more > 0 else "")
            )
        return out


class SweepAlreadyRunning(RuntimeError):
    pass


def _try_lock():
    if connection.vendor != "postgresql":
        return True
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [_LOCK_KEY])
        return bool(cursor.fetchone()[0])


def _unlock():
    if connection.vendor != "postgresql":
        return
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_unlock(%s)", [_LOCK_KEY])


def sync_dnd_contacts(contacts, *, dnd_tags, apply, added_by):
    """Sweep an iterable of GHL API contact objects. Returns a SyncReport.

    `apply=False` reads the database but writes nothing.
    """
    from sales_app.models import DncBlacklist

    if not _try_lock():
        raise SweepAlreadyRunning("another GHL DND sweep holds the lock")
    report = SyncReport(apply=apply)
    # Keys and clients this run already counted, so a person GHL holds as two
    # contacts is one row in a dry run too -- the same answer apply gives.
    seen_keys, seen_clients = set(), set()
    try:
        for body in contacts:
            report.scanned += 1
            sources = dnd_sources(body, dnd_tags=dnd_tags)
            if not sources:
                continue
            report.dnd += 1
            report.by_source.update(sources)
            if not sources & WRITE_SOURCES:
                report.email_or_other_channel_only += 1
                continue

            contact = contact_from_payload(body)
            phone = normalize_phone(contact.phone)
            email = normalize_email(contact.email)
            first = (contact.first_name or "").strip()
            last = (contact.last_name or "").strip()
            zip_code = (contact.postal_code or "").strip()
            if not (phone or email or name_zip_key(first, last, zip_code)):
                report.no_usable_key += 1
                continue

            existing = find_blacklist_row(
                phone=phone,
                email=email,
                first_name=first,
                last_name=last,
                zip_code=zip_code,
            )
            keys = {
                k
                for k in (
                    ("p", phone),
                    ("e", email),
                    ("n", name_zip_key(first, last, zip_code)),
                )
                if k[1]
            }
            if existing is None and keys & seen_keys:
                report.already_on_list += 1
                seen_keys |= keys
                continue
            seen_keys |= keys
            if existing is not None and existing.removed_at is not None:
                report.removed_here_still_dnd_in_ghl += 1
                report.removed_row_ids.append(existing.id)
                continue

            client = find_client_for_contact(
                phone=phone,
                email=email,
                first_name=first,
                last_name=last,
                zip_code=zip_code,
            )
            needs_flag = (
                client is not None
                and not client.do_not_call
                and client.user_id not in seen_clients
            )
            if client is not None:
                seen_clients.add(client.user_id)

            if existing is not None:
                report.already_on_list += 1
            else:
                report.rows_created += 1
            if needs_flag:
                report.clients_flagged += 1

            if not apply:
                continue
            with transaction.atomic():
                if existing is None:
                    row, _created = add_contact_to_blacklist(
                        first_name=first,
                        last_name=last,
                        phone=contact.phone,
                        email=contact.email,
                        address=contact.address,
                        city=contact.city,
                        state=contact.state,
                        zip_code=zip_code,
                        reason=DncBlacklist.Reason.GHL_TAG,
                        added_by=added_by,
                        notes=(
                            f"GHL contact {contact.contact_id} "
                            f"({', '.join(sorted(sources))})"
                        ).strip(),
                    )
                    if row is None:  # unreachable: a key was checked above
                        report.rows_created -= 1
                        report.no_usable_key += 1
                        continue
                if needs_flag:
                    client.do_not_call = True
                    client.save(update_fields=["do_not_call"])
    finally:
        _unlock()
    return report
