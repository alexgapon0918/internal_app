"""The God View stage model: one ordered list shared by every writer.

The PRD's stage table (Prospect Status Dashboard, "Pipeline stage model"):
four stages GoodLoan records itself, then the lender's LOS stages that come
back from GoodLoan's own Arive through Zapier. Purchase adds Pre-approved and
Under contract between CAM opened and Application submitted.

A prospect's stage is the furthest one reached, derived from its stage events
(GV-03). A late event never moves it backward. Closed and Ended are final.

GV-13's LOS ingestor and GV-10's stall flags read these constants rather than
keeping their own copies, so the order is written once.
"""

import re
from dataclasses import dataclass

from django.db import models


class Stage(models.TextChoices):
    OPPORTUNITY_CREATED = "opportunity_created", "Opportunity created"
    DASHBOARD_OPENED = "dashboard_opened", "Dashboard opened"
    CAM_OPENED = "cam_opened", "CAM opened"
    PRE_APPROVED = "pre_approved", "Pre-approved"
    UNDER_CONTRACT = "under_contract", "Under contract"
    APPLICATION_SUBMITTED = "application_submitted", "Application submitted"
    SUBMITTED_TO_LENDER = "submitted_to_lender", "Submitted to lender"
    CONDITIONALLY_APPROVED = "conditionally_approved", "Conditionally approved"
    CLEAR_TO_CLOSE = "clear_to_close", "Clear to close"
    CLOSED = "closed", "Closed"
    ENDED = "ended", "Ended"


# Declaration order above IS the pipeline order.
STAGE_ORDER = tuple(Stage)
RANK = {stage: index for index, stage in enumerate(STAGE_ORDER)}

TERMINAL = frozenset({Stage.CLOSED, Stage.ENDED})
PURCHASE_ONLY = frozenset({Stage.PRE_APPROVED, Stage.UNDER_CONTRACT})

# Stages that prove the file reached a lender. Ended is not here: Arive can
# suspend or withdraw a file that never left GoodLoan.
SUBMITTED_STAGES = frozenset(
    {
        Stage.SUBMITTED_TO_LENDER,
        Stage.CONDITIONALLY_APPROVED,
        Stage.CLEAR_TO_CLOSE,
        Stage.CLOSED,
    }
)


class EndedReason(models.TextChoices):
    """Why a file is Ended. Not in George's list, but without them a dead file
    would sit at "submitted" forever (PRD, inbound data contract)."""

    SUSPENDED = "suspended", "Suspended"
    DENIED = "denied", "Denied"
    WITHDRAWN = "withdrawn", "Withdrawn"


# The inbound LOS contract's `status` enum (PRD, "Inbound data contract (V1)")
# onto our stages. GV-13 maps each payload through this and nothing else.
LOS_STATUS_TO_STAGE = {
    "submitted": (Stage.SUBMITTED_TO_LENDER, ""),
    "conditionally_approved": (Stage.CONDITIONALLY_APPROVED, ""),
    "clear_to_close": (Stage.CLEAR_TO_CLOSE, ""),
    "closed": (Stage.CLOSED, ""),
    "suspended": (Stage.ENDED, EndedReason.SUSPENDED),
    "denied": (Stage.ENDED, EndedReason.DENIED),
    "withdrawn": (Stage.ENDED, EndedReason.WITHDRAWN),
}


@dataclass(frozen=True)
class StallLimit:
    days: int
    business_days: bool
    confirmed: bool


# GV-10 reads this. Only the dashboard and CAM limits are confirmed (Salvador,
# 21 Oct 2026); the rest are the PRD's proposals for George to confirm. The PRD
# sets limits per lender, so these are the defaults a lender's own row
# overrides once GV-10 adds one.
STALL_LIMITS = {
    Stage.OPPORTUNITY_CREATED: StallLimit(3, False, False),
    Stage.DASHBOARD_OPENED: StallLimit(3, False, True),
    Stage.CAM_OPENED: StallLimit(3, False, True),
    Stage.PRE_APPROVED: StallLimit(30, False, False),
    Stage.UNDER_CONTRACT: StallLimit(3, False, False),
    Stage.APPLICATION_SUBMITTED: StallLimit(3, True, False),
    Stage.SUBMITTED_TO_LENDER: StallLimit(5, True, False),
    Stage.CONDITIONALLY_APPROVED: StallLimit(10, True, False),
    # "5 business days, or the contract closing date for purchase".
    Stage.CLEAR_TO_CLOSE: StallLimit(5, True, False),
}


class Source(models.TextChoices):
    """Where a stage event came from. GV-09's timeline shows this."""

    SALES_APP = "sales_app", "Rep added the client"
    BULK_LOAD = "bulk_load", "Bulk load"
    BACKFILL = "backfill", "Back-filled from legacy rows"
    SEED = "seed", "Staging seed data"
    DASHBOARD_LOG = "dashboard_log", "Borrower dashboard log"
    CAM = "cam", "CAM"
    MISMO_SEND = "mismo_send", "MISMO send to Arive"
    MANUAL_ADMIN = "manual_admin", "Set by a GoodLoan admin"


# A lender's LOS reports as "los:<lender>", the lender's name slugified, e.g.
# "los:goodloan" for a Lender named "GoodLoan".
LOS_SOURCE_PREFIX = "los:"
_LOS_SOURCE = re.compile(r"^los:[a-z0-9][a-z0-9-]{0,48}$")


def is_valid_source(source):
    return source in Source.values or bool(_LOS_SOURCE.match(source or ""))


def los_source(lender):
    """The stage-event source for a lender's LOS feed. Takes a sales_app
    Lender or its name."""
    from django.utils.text import slugify

    source = f"{LOS_SOURCE_PREFIX}{slugify(getattr(lender, 'name', lender))}"
    if not _LOS_SOURCE.match(source):
        raise ValueError(f"cannot make a source from lender {lender!r}")
    return source
