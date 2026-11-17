"""Stage events from the borrower's own touchpoints (GV-04, GV-05, GV-06).

One function per source. Each is idempotent on its event_id and writes only
through record_stage_event(). None of them ever creates an opportunity: no
open opportunity means no event, and the result says so.

* dashboard_opened -- a borrower opened their dashboard (the Lambda's
  dashboard_access_log row). One event per open, so first open, last open and
  open count come straight from the stage log.
* cam_opened -- the borrower opened the CAM through their signed link.
* application_submitted -- the MISMO send to Arive succeeded.

docs/runbooks/god-view-stage-capture.md has the wiring.
"""

import hashlib
import hmac
import re
import uuid
from dataclasses import dataclass

from decouple import config
from django.db import connection
from django.utils import timezone

from pipeline_core.models import Opportunity, StageEvent
from pipeline_core.services import record_stage_event
from pipeline_core.stages import TERMINAL, Source, Stage

RECORDED = "recorded"
ALREADY_RECORDED = "already_recorded"
NOT_BORROWER_OPEN = "staff_or_failed"
NO_OPEN_OPPORTUNITY = "no_open_opportunity"
NOT_FOUND = "not_found"
BAD_TOKEN = "bad_token"

DASHBOARD_EVENT_PREFIX = "dashboard_log:"

# The columns this reads from the Lambda's table
# (lambdas/getgoodloanaiuser/migrations/001_dashboard_access_log.sql).
DASHBOARD_LOG_COLUMNS = "id, user_id, staff_phone, outcome, accessed_at"

# An Arive loan reference: letters, digits and . _ : - only, so a name or an
# email address can never end up in raw_ref.
_ARIVE_REFERENCE = re.compile(r"^[A-Za-z0-9._:-]{1,100}$")


@dataclass(frozen=True)
class Capture:
    outcome: str
    opportunity: Opportunity | None = None

    @property
    def created(self):
        return self.outcome == RECORDED


def open_opportunity_for(legacy_user_id):
    """users.user_id -> Person -> active membership -> the household's open
    opportunity, or None. The two unique constraints make it at most one."""
    if legacy_user_id is None:
        return None
    return (
        Opportunity.objects.filter(
            household__memberships__person__legacy_user_id=legacy_user_id,
            household__memberships__left_at__isnull=True,
        )
        .exclude(current_stage__in=TERMINAL)
        .first()
    )


def _record(opportunity, stage, source, occurred_at, event_id, raw_ref):
    result = record_stage_event(
        opportunity=opportunity,
        stage=stage,
        source=source,
        occurred_at=occurred_at,
        event_id=event_id,
        raw_ref=raw_ref,
    )
    return Capture(RECORDED if result.created else ALREADY_RECORDED, opportunity)


# ------------------------------------------------------------ GV-04 dashboard


def record_dashboard_row(row, dry_run=False):
    """One dashboard_access_log row, as (id, user_id, staff_phone, outcome,
    accessed_at). Only a borrower's own successful open counts: staff_phone
    NULL and outcome "ok". A staff preview or a refused load never advances
    the stage."""
    row_id, user_id, staff_phone, outcome, accessed_at = row
    if staff_phone is not None or outcome != "ok":
        return Capture(NOT_BORROWER_OPEN)
    opp = open_opportunity_for(user_id)
    # An open from before this opportunity existed belongs to an earlier deal.
    if opp is None or accessed_at < opp.created_at:
        return Capture(NO_OPEN_OPPORTUNITY)
    event_id = f"{DASHBOARD_EVENT_PREFIX}{row_id}"
    if dry_run:
        exists = StageEvent.objects.filter(event_id=event_id).exists()
        return Capture(ALREADY_RECORDED if exists else RECORDED, opp)
    return _record(
        opp,
        Stage.DASHBOARD_OPENED,
        Source.DASHBOARD_LOG,
        accessed_at,
        event_id,
        f"dashboard_access_log:{row_id}",
    )


def dashboard_opened(log_row_id):
    """Record the open in dashboard_access_log row `log_row_id`. The row is
    re-read here, so a caller cannot pass off a staff preview as a borrower
    open."""
    with connection.cursor() as cur:
        cur.execute(
            f"SELECT {DASHBOARD_LOG_COLUMNS} FROM dashboard_access_log WHERE id = %s",
            [log_row_id],
        )
        row = cur.fetchone()
    return record_dashboard_row(row) if row else Capture(NOT_FOUND)


# ------------------------------------------------------------------ GV-05 CAM


def _cam_signature(public_id, secret):
    message = f"cam_opened:{public_id}".encode()
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def make_cam_link_token(opportunity):
    """The borrower's CAM link token: "<opportunity public_id>.<HMAC>". Holds
    no name, email or username. Refuses when CAM_LINK_SECRET is unset."""
    secret = config("CAM_LINK_SECRET", default="")
    if not secret:
        raise ValueError("CAM_LINK_SECRET is not set")
    return f"{opportunity.public_id}.{_cam_signature(opportunity.public_id, secret)}"


def _public_id_from_cam_token(token):
    secret = config("CAM_LINK_SECRET", default="")
    public_id, _, signature = str(token or "").partition(".")
    if not secret or not signature:
        return None
    expected = _cam_signature(public_id, secret)
    if not hmac.compare_digest(signature.encode(), expected.encode()):
        return None
    return public_id


def cam_opened(token):
    """Record that the borrower opened the CAM. A reload is a replay (one
    event per opportunity). The opportunity's public_id is the goodloanFileId
    GV-06 sends to Arive as the MISMO LoanIdentifier."""
    public_id = _public_id_from_cam_token(token)
    if public_id is None:
        return Capture(BAD_TOKEN)
    opp = Opportunity.objects.filter(public_id=public_id).first()
    if opp is None:
        return Capture(NOT_FOUND)
    if opp.current_stage in TERMINAL:
        return Capture(NO_OPEN_OPPORTUNITY, opp)
    return _record(
        opp,
        Stage.CAM_OPENED,
        Source.CAM,
        timezone.now(),
        f"cam_opened:{public_id}",
        f"cam:{public_id}",
    )


# ------------------------------------------------- GV-06 application submitted


def application_submitted(public_id, arive_reference, occurred_at):
    """Record a SUCCESSFUL MISMO send to Arive. Call it only after Arive
    accepted the file: a failed send must not advance the stage, which is why
    a non-empty arive_reference (the loan reference Arive returned) is
    required. One event per opportunity; a re-send is a replay.

    Raises ValueError for a bad public_id or arive_reference, or a naive
    occurred_at.
    """
    public_id = uuid.UUID(str(public_id))
    if not _ARIVE_REFERENCE.match(str(arive_reference or "")):
        raise ValueError("arive_reference is required: the send must have succeeded")
    opp = Opportunity.objects.filter(public_id=public_id).first()
    if opp is None:
        return Capture(NOT_FOUND)
    if opp.current_stage in TERMINAL:
        return Capture(NO_OPEN_OPPORTUNITY, opp)
    return _record(
        opp,
        Stage.APPLICATION_SUBMITTED,
        Source.MISMO_SEND,
        occurred_at,
        f"application_submitted:{public_id}",
        f"arive:{arive_reference}",
    )
