"""Opening opportunities and recording stage events (GV-01, GV-03).

record_stage_event() is the only writer of Opportunity.current_stage,
stage_entered_at, submitted_to_lender_at and closed_reason. It appends the
event, then re-derives all four from the opportunity's full event log, so the
stored stage is always exactly derive_state(events).
"""

import uuid
from dataclasses import dataclass
from datetime import datetime

from django.db import IntegrityError, transaction
from django.utils import timezone

from pipeline_core.models import Opportunity, Product, StageEvent
from pipeline_core.stages import (
    PURCHASE_ONLY,
    RANK,
    SUBMITTED_STAGES,
    TERMINAL,
    Stage,
    is_valid_source,
)


@dataclass(frozen=True)
class StageState:
    stage: str
    entered_at: datetime
    submitted_to_lender_at: datetime | None
    closed_reason: str


def derive_state(events):
    """The stage an event log implies.

    * The furthest stage reached wins; a late, earlier-stage event changes
      nothing.
    * Closed and Ended are final. If both appear, the later one (by when it
      happened at the source) wins.
    * The stage was entered at the earliest event for it, so a late event that
      happened earlier moves stage_entered_at back, never the stage.
    """
    events = list(events)
    if not events:
        raise ValueError("an opportunity has at least its opportunity_created event")
    terminal = [e for e in events if e.stage in TERMINAL]
    if terminal:
        last = max(terminal, key=lambda e: (e.occurred_at, e.received_at, e.pk or 0))
        stage, entered_at, reason = last.stage, last.occurred_at, last.reason
    else:
        stage = max((e.stage for e in events), key=lambda s: RANK[s])
        entered_at = min(e.occurred_at for e in events if e.stage == stage)
        reason = ""
    submitted = [e.occurred_at for e in events if e.stage in SUBMITTED_STAGES]
    return StageState(stage, entered_at, min(submitted) if submitted else None, reason)


def stage_timestamps(events):
    """First time each stage happened. GV-09's timeline and GV-12's
    days-per-stage read this; nothing is stored per stage."""
    first = {}
    for event in sorted(events, key=lambda e: e.occurred_at):
        first.setdefault(event.stage, event.occurred_at)
    return first


def days_in_stage(opportunity, now=None):
    return ((now or timezone.now()) - opportunity.stage_entered_at).days


@dataclass(frozen=True)
class RecordResult:
    event: StageEvent
    created: bool
    moved: bool


def _validate(opportunity, stage, source, reason, occurred_at):
    if stage not in Stage.values:
        raise ValueError(f"unknown stage: {stage!r}")
    if not is_valid_source(source):
        raise ValueError(f"unknown source: {source!r}")
    if (stage == Stage.ENDED) != bool(reason):
        raise ValueError(
            "an Ended event needs a reason, and only an Ended event has one"
        )
    if timezone.is_naive(occurred_at):
        raise ValueError("occurred_at must be timezone-aware")
    if (
        stage in PURCHASE_ONLY
        and opportunity.product
        and opportunity.product != Product.PURCHASE
    ):
        raise ValueError(f"{stage} is a purchase-only stage")


def record_stage_event(
    *,
    opportunity,
    stage,
    source,
    occurred_at,
    event_id=None,
    raw_ref="",
    reason="",
    recorded_by_user_id=None,
):
    """Append one event and re-derive the opportunity's stage.

    Idempotent on event_id: a replay returns the stored event and writes
    nothing. External sources must pass their own event_id; without one a
    random id is used, which is only right for a one-off manual entry.
    """
    _validate(opportunity, stage, source, reason, occurred_at)
    event_id = event_id or f"{source}:{uuid.uuid4().hex}"
    with transaction.atomic():
        opp = Opportunity.objects.select_for_update().get(pk=opportunity.pk)
        existing = StageEvent.objects.filter(event_id=event_id).first()
        if existing is not None:
            if existing.opportunity_id != opp.pk:
                raise ValueError(
                    f"event_id {event_id!r} belongs to another opportunity"
                )
            return RecordResult(existing, created=False, moved=False)
        try:
            with transaction.atomic():
                event = StageEvent.objects.create(
                    event_id=event_id,
                    opportunity=opp,
                    stage=stage,
                    source=source,
                    reason=reason,
                    occurred_at=occurred_at,
                    raw_ref=raw_ref,
                    recorded_by_user_id=recorded_by_user_id,
                )
        except IntegrityError:
            return RecordResult(
                StageEvent.objects.get(event_id=event_id), created=False, moved=False
            )
        state = derive_state(opp.stage_events.all())
        moved = state.stage != opp.current_stage
        fields = {
            "current_stage": state.stage,
            "stage_entered_at": state.entered_at,
            "submitted_to_lender_at": state.submitted_to_lender_at,
            "closed_reason": state.closed_reason,
        }
        Opportunity.objects.filter(pk=opp.pk).update(
            updated_at=timezone.now(), **fields
        )
        for name, value in fields.items():
            setattr(opportunity, name, value)
    return RecordResult(event, created=True, moved=moved)


def open_opportunity(
    *,
    household,
    primary_person,
    source,
    event_id,
    property=None,
    product=None,
    owner=None,
    broker_company=None,
    lender=None,
    occurred_at=None,
    raw_ref="",
    recorded_by_user_id=None,
):
    """Create an opportunity with its opportunity_created event, atomically."""
    occurred_at = occurred_at or timezone.now()
    with transaction.atomic():
        opp = Opportunity.objects.create(
            household=household,
            primary_person=primary_person,
            property=property,
            product=product,
            owner=owner,
            broker_company=broker_company or (owner.broker_company if owner else None),
            lender=lender,
            stage_entered_at=occurred_at,
            created_at=occurred_at,
        )
        record_stage_event(
            opportunity=opp,
            stage=Stage.OPPORTUNITY_CREATED,
            source=source,
            occurred_at=occurred_at,
            event_id=event_id,
            raw_ref=raw_ref,
            recorded_by_user_id=recorded_by_user_id,
        )
    return opp
