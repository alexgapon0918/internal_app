"""EXSTNGIMPL-395: keep the client's Spouse Name in step with the title.

Runs every time a title record is stored (completeness/store.py) and from the
sync_title_spouses backfill. The rules live in sales_app/title_spouse.py; this
module only reads the file, records who set the value, and writes it.

Who set the value is a FieldProvenance row on the `spouseName` field, told
apart by its note:

* SYNC_NOTE, source RECORD -- the sync wrote it. The profile's dot turns green
  ("Sourced", county record) for exactly these clients.
* REP_NOTE, source FILE    -- a rep changed it on the Edit page. FILE is the
  field's default provenance, so the dot looks the same as before; the row
  exists only so the next title fetch knows to leave the rep's value alone.

A row written against an older financial_status row describes a value that is
no longer on screen, so it counts as nobody's -- the same row scoping
provenance.exceptions_for applies.

Only a NAME is written, and only onto the client's own file. No figure is
read from or written to the spouse (EXSTNGIMPL-356 / -324 rule 2).
"""

from django.db import transaction
from django.utils import timezone

from sales_app import provenance, title_spouse
from sales_app.completeness.selection import latest_financial_status
from sales_app.models import FieldProvenance, FinancialStatus, PropertyRecord
from sales_app.property_sold import name_tokens

FIELD_KEY = "spouseName"
SYNC_NOTE = "Synced from the title's co-owner (EXSTNGIMPL-395)"
REP_NOTE = "Typed by a rep on the Edit page (EXSTNGIMPL-395)"

# A not_found or failed call carries no owner block to read; leave the file be.
USABLE_OUTCOMES = (PropertyRecord.Outcome.HIT, PropertyRecord.Outcome.NO_MORTGAGE)


def household_from_payload(payload, user):
    """read_title_household() for a stored PropertyRecord payload."""
    data = payload.get("data") if isinstance(payload, dict) else None
    return title_spouse.read_title_household(data, user.first_name, user.last_name)


def _owner(row, financial_status):
    if row is None:
        return title_spouse.OWNER_NONE
    ours = {SYNC_NOTE: title_spouse.OWNER_SYNC, REP_NOTE: title_spouse.OWNER_REP}
    if row.note not in ours:
        return title_spouse.OWNER_OTHER
    if row.financial_status_id != financial_status.pk:
        return title_spouse.OWNER_NONE
    return ours[row.note]


def sync_spouse_from_title(user, outcome, payload, previous_payload=None, *, dry_run=False):
    """Apply one title record to the client's Spouse Name. Returns the SyncDecision.

    ``previous_payload`` is the payload this record replaced, or None. It is
    what tells a re-fetch of the same deed (a rep's edit stands) from a new
    deed (the title wins again).
    """
    if outcome not in USABLE_OUTCOMES:
        return title_spouse.SyncDecision(title_spouse.KEEP, reason="no usable title")

    financial_status = latest_financial_status(user)
    if financial_status is None:
        return title_spouse.SyncDecision(title_spouse.KEEP, reason="no file")

    row = FieldProvenance.objects.filter(
        user_id=user.user_id, field_key=FIELD_KEY
    ).first()
    decision = title_spouse.decide_sync(
        household=household_from_payload(payload, user),
        previous=(
            household_from_payload(previous_payload, user)
            if previous_payload is not None
            else None
        ),
        stored=financial_status.wife_husband_names,
        client_first_name=user.first_name,
        owner=_owner(row, financial_status),
    )
    if dry_run or decision.action == title_spouse.KEEP:
        return decision

    new_value = decision.value if decision.action == title_spouse.WRITE else None
    # The same name in another spelling ('Jon' / 'JON') keeps the stored text:
    # rewriting it would change nothing a rep can see. Only the provenance row
    # below records that the title agrees.
    if new_value is not None and name_tokens(new_value) == name_tokens(
        financial_status.wife_husband_names
    ):
        new_value = financial_status.wife_husband_names
    with transaction.atomic():
        # .update(), not .save(): one text column, and save() would fire the
        # cached-savings receiver to recompute figures a name cannot move.
        if financial_status.wife_husband_names != new_value:
            FinancialStatus.objects.filter(pk=financial_status.pk).update(
                wife_husband_names=new_value
            )
            financial_status.wife_husband_names = new_value
        if decision.action == title_spouse.WRITE:
            FieldProvenance.objects.update_or_create(
                user_id=user.user_id,
                field_key=FIELD_KEY,
                defaults={
                    "financial_status_id": financial_status.pk,
                    "source": provenance.RECORD.key,
                    "note": SYNC_NOTE,
                    "recorded_at": timezone.now(),
                },
            )
        elif row is not None:
            row.delete()
    return decision


def mark_spouse_rep_edited(user, financial_status):
    """A rep just changed Spouse Name by hand; the next title fetch must keep it.

    A row recorded for some other reason is left alone, the same courtesy
    _record_title_fill_provenance extends.
    """
    row = FieldProvenance.objects.filter(
        user_id=user.user_id, field_key=FIELD_KEY
    ).first()
    if row is not None and row.note not in (SYNC_NOTE, REP_NOTE):
        return
    FieldProvenance.objects.update_or_create(
        user_id=user.user_id,
        field_key=FIELD_KEY,
        defaults={
            "financial_status_id": financial_status.pk,
            "source": provenance.FILE.key,
            "note": REP_NOTE,
            "recorded_at": timezone.now(),
        },
    )
