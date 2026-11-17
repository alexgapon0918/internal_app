"""Which FICO a client's quote is priced on, and copying the soft-pull one in.

Salvador, 2026-10-19: a soft pull's FICO (prefi_prequalifications.fico_score)
was recorded and never reached the client record. users.fico is what the
quote, the documents and the customer dashboard all read, so a client pulled
yesterday was still priced on the score their file arrived with, or on no
score at all.

PRECEDENCE (newest wins, ties go to the soft pull):

1. The newest SUCCESSFUL soft pull with a score in range (300-850), when it is
   at least as new as the FICO on the file. Copied into users.fico, and the
   copy is written to client_field_edits (screen ``soft_pull_fico``) so the
   source and the date are on record.
2. Otherwise users.fico as it stands: a rep's entry (client_field_edits, any
   other screen) or the score the credit file arrived with.
3. No score at all: the quote is priced at ASSUMED_FICO (620) and flagged as
   assumed everywhere it shows. 620 is never written to users.fico, so a real
   score replaces it the moment one exists.

"As new as the FICO on the file" is the newest of:
  * the last client_field_edits row for ``fico`` (a rep's entry or an earlier
    copy), compared to the pull's timestamp; and
  * financial_status.created_at, the file's import date. It is a DATE, so a
    pull on that same day counts as newer: a soft pull is only ever run on a
    client whose file already exists.

A rep who types a FICO after the pull wins until the next pull. A pull that
predates a rep's entry is never copied over it.

Live copies happen where the pull is recorded (the rep's soft pull and the
client-triggered refresh). ``manage.py sync_soft_pull_fico`` backfills
clients pulled before this shipped. An Edit-page FICO entry made before this
shipped left no timestamp; the backfill therefore only replaces a FICO the
pull disagrees with when the file's FICO is otherwise accounted for (see
sync_soft_pull_fico's ``conservative``).
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from typing import Optional

from django.utils import timezone

ASSUMED_FICO = 620
FICO_MIN, FICO_MAX = 300, 850
FICO_FIELD = "fico"
SOFT_PULL_SCREEN = "soft_pull_fico"

# Where the FICO on the record came from, as a rep reads it. Internal page
# only (never a client document); none of these names a vendor.
SOURCE_SOFT_PULL = "soft_pull"
SOURCE_REP = "rep"
SOURCE_FILE = "file"
SOURCE_ASSUMED = "assumed"
SOURCE_LABELS = {
    SOURCE_SOFT_PULL: "From soft pull",
    SOURCE_REP: "Entered by rep",
    SOURCE_FILE: "Credit file",
    SOURCE_ASSUMED: "Assumed",
}


def usable_fico(value) -> Optional[int]:
    """An int FICO in 300-850, else None (NULL, 0, -1, junk)."""
    try:
        score = int(value)
    except (TypeError, ValueError):
        return None
    return score if FICO_MIN <= score <= FICO_MAX else None


def newest_soft_pull(user_id):
    """The newest successful pull with a usable score, or None."""
    from sales_app.models import PreFiPrequalification

    for pull in PreFiPrequalification.objects.filter(
        user_id=user_id, status="Success", fico_score__isnull=False
    ).order_by("-created_at", "-id")[:5]:
        if usable_fico(pull.fico_score) is not None:
            return pull
    return None


def last_fico_edit(user_id):
    """The newest client_field_edits row for the FICO, or None."""
    from sales_app.models import ClientFieldEdit

    return (
        ClientFieldEdit.objects.filter(user_id=user_id, field_key=FICO_FIELD)
        .order_by("-edited_at", "-id")
        .first()
    )


def _as_date(value):
    if value is None:
        return None
    if isinstance(value, datetime.datetime):
        return (
            timezone.localtime(value).date()
            if timezone.is_aware(value)
            else value.date()
        )
    if isinstance(value, datetime.date):
        return value
    try:
        return datetime.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def pull_is_newer(pull, file_created_at, last_edit) -> bool:
    """True when ``pull`` is at least as new as the FICO on the file."""
    if last_edit is not None and last_edit.edited_at >= pull.created_at:
        return False
    file_day = _as_date(file_created_at)
    if file_day is not None and _as_date(pull.created_at) < file_day:
        return False
    return True


@dataclass
class FicoSource:
    """Where the FICO the quote uses came from, for the profile and checklist."""

    source: str
    value: Optional[int]
    as_of: Optional[datetime.date] = None
    by: str = ""

    @property
    def label(self) -> str:
        return SOURCE_LABELS[self.source]

    @property
    def assumed(self) -> bool:
        return self.source == SOURCE_ASSUMED


def fico_source(user, financial_status=None) -> FicoSource:
    """Read-only: where users.fico came from (or that 620 is assumed)."""
    score = usable_fico(getattr(user, "fico", None))
    if score is None:
        return FicoSource(SOURCE_ASSUMED, ASSUMED_FICO)
    edit = last_fico_edit(user.user_id)
    if edit is not None and str(edit.new_value).strip() == str(score):
        source = SOURCE_SOFT_PULL if edit.screen == SOFT_PULL_SCREEN else SOURCE_REP
        return FicoSource(source, score, _as_date(edit.edited_at), edit.edited_by)
    return FicoSource(
        SOURCE_FILE, score, _as_date(getattr(financial_status, "created_at", None))
    )


@dataclass
class FicoSyncResult:
    changed: bool
    reason: str
    old: Optional[int] = None
    new: Optional[int] = None


def sync_soft_pull_fico(
    user, financial_status=None, *, edited_by=None, dry_run=False, conservative=False
) -> FicoSyncResult:
    """Copy the newest soft-pull FICO into users.fico when it should win.

    ``conservative`` (the backfill): with no client_field_edits row for the
    FICO, an Edit-page entry made before this shipped cannot be told apart
    from the file's own score, so a pull that DISAGREES with a FICO already on
    file is only copied when the pull is newer than the file AND the file
    FICO is not a rep's (i.e. there is an edit history saying where it came
    from, or there is no FICO at all). A blank FICO is always filled.
    """
    from sales_app.models import ClientFieldEdit, Users

    pull = newest_soft_pull(user.user_id)
    current = usable_fico(user.fico)
    if pull is None:
        return FicoSyncResult(False, "no_soft_pull", current, current)
    score = usable_fico(pull.fico_score)
    if score == current:
        return FicoSyncResult(False, "same", current, current)
    last_edit = last_fico_edit(user.user_id)
    created_at = getattr(financial_status, "created_at", None)
    if current is not None and not pull_is_newer(pull, created_at, last_edit):
        return FicoSyncResult(False, "file_newer", current, current)
    if conservative and current is not None and last_edit is None:
        return FicoSyncResult(False, "unverified_file_fico", current, current)
    if dry_run:
        return FicoSyncResult(True, "would_copy", current, score)
    Users.objects.filter(user_id=user.user_id).update(fico=score)
    user.fico = score
    pulled_on = _as_date(pull.created_at)
    ClientFieldEdit.objects.create(
        user_id=user.user_id,
        financial_status_id=getattr(financial_status, "pk", None),
        field_key=FICO_FIELD,
        old_value="" if current is None else str(current),
        new_value=str(score),
        note=f"Copied from the soft pull of {pulled_on:%m/%d/%Y} (pull #{pull.pk}).",
        screen=SOFT_PULL_SCREEN,
        edited_by=(edited_by or pull.requested_by or "system")[:150],
    )
    return FicoSyncResult(True, "copied", current, score)


def sync_after_pull(user_id, financial_status=None, edited_by=None):
    """Called right after a pull is recorded. Never raises: the pull is billed."""
    import logging

    from sales_app.models import Users

    try:
        user = Users.objects.get(user_id=user_id)
        return sync_soft_pull_fico(user, financial_status, edited_by=edited_by)
    except Exception:  # noqa: BLE001 - a failed copy must not lose the report
        logging.getLogger(__name__).exception(
            "copying the soft-pull FICO failed for user %s", user_id
        )
        return None
