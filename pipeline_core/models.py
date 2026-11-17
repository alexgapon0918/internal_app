"""God View data foundation: what the file is and where it stands.

Two groups, in the `default` database beside sales_app:

* Entity graph: Person, Household, HouseholdMembership, Property, Lien,
  Tradeline. Each has a stable `public_id`.
* Pipeline (GV-01, GV-03): Opportunity and its append-only StageEvent log.

Who works a file is the org model in sales_app (GV-02 / OB-3 / BR-1:
Lender, BrokerCompany, BrokerRep, AccountExecutive, AEAssignment,
PlatformRole), and who may see it is sales_app.org_scope. Opportunity has the
five fields org_scope.visible_opportunities() filters on: owner,
broker_company, lender, submitted_to_lender_at and current_stage.

Two rules hold everywhere here:

1. No foreign key reaches a legacy table. `users` and `financial_status` are
   managed=False and owned by the data pipeline, and `internal_user` lives in
   the `for_auth` database, which a foreign key cannot cross. Legacy rows are
   referenced by plain integer id, the pattern ClientOwner and HouseholdMember
   already use.
2. No client PII is copied. Names, contact details, date of birth, DNC and
   consent stay on `users` and the consent ledger; balances stay on
   `financial_status`. The graph holds identity, relationships and
   attribution, and points at the legacy row that holds each fact.

docs/adr/0001-god-view-entity-model.md explains the mapping.
"""

import uuid

from django.db import models
from django.db.models import Q
from django.utils import timezone

from pipeline_core.stages import TERMINAL, EndedReason, Stage
from sales_app.client_types import (
    LEVEL_CASHOUT_GENERAL,
    LEVEL_CONVENTIONAL,
    LEVEL_DSCR,
    LEVEL_FHA,
    LEVEL_HELOC,
    LEVEL_IRRRL,
    LEVEL_PURCHASE,
    LEVEL_VA_CASHOUT,
)
from sales_app.models import BrokerCompany, BrokerRep, Lender


def _public_id():
    return models.UUIDField(default=uuid.uuid4, unique=True, editable=False)


# ------------------------------------------------------------ entity graph


class Person(models.Model):
    """A human borrower. One per legacy `users` row.

    Holds no PII. Everything that is per person -- login, date of birth,
    contact, DNC and consent, soft pull, credit, income -- is read from the
    legacy row `legacy_user_id` names, or keyed on it (soft_pull_entries,
    lead_consent_records, client_estimated_income all key on users.user_id).
    """

    public_id = _public_id()
    legacy_user_id = models.IntegerField(
        unique=True,
        null=True,
        blank=True,
        help_text="users.user_id. NULL only for a person created after the legacy tables.",
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "pipeline_persons"

    def __str__(self):
        return f"Person {self.public_id} (user {self.legacy_user_id})"


class Household(models.Model):
    """The dominant profile once people are linked (decided 21 Oct 2026).

    Shared at household level: the property, its liens, taxes and insurance,
    program, deal stage and the assigned loan officer and team -- which is why
    an Opportunity hangs off a Household, not a Person. Every person has one:
    a client nobody has linked is a household of one.
    """

    public_id = _public_id()
    legacy_household_id = models.BigIntegerField(
        unique=True,
        null=True,
        blank=True,
        help_text="sales_app households.id. NULL for a household of one.",
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "pipeline_households"

    def __str__(self):
        return f"Household {self.public_id}"


class HouseholdMembership(models.Model):
    class Role(models.TextChoices):
        PRIMARY = "primary", "Primary"
        SPOUSE = "spouse", "Spouse"

    class Source(models.TextChoices):
        LEGACY_LINK = "legacy_link", "From household_members"
        SINGLETON = "singleton", "Household of one"
        MANUAL = "manual", "Linked in God View"

    household = models.ForeignKey(
        Household, on_delete=models.PROTECT, related_name="memberships"
    )
    person = models.ForeignKey(
        Person, on_delete=models.PROTECT, related_name="memberships"
    )
    role = models.CharField(max_length=10, choices=Role.choices)
    source = models.CharField(max_length=16, choices=Source.choices)
    joined_at = models.DateTimeField(default=timezone.now)
    left_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "pipeline_household_memberships"
        constraints = [
            models.UniqueConstraint(
                fields=["person"],
                condition=Q(left_at__isnull=True),
                name="uniq_active_membership_per_person",
            )
        ]

    def __str__(self):
        return f"{self.person_id} in {self.household_id} ({self.role})"


class Property(models.Model):
    """A property a household owns. `is_subject` marks the home the legacy
    financial_status file describes; DSCR doors (property_entries) can join
    later as non-subject rows.

    Only the state is kept, because licensing (OB-4, BR-4) needs it in a
    query. The street address stays on the users row `source_legacy_user_id`
    names.
    """

    public_id = _public_id()
    household = models.ForeignKey(
        Household, on_delete=models.PROTECT, related_name="properties"
    )
    is_subject = models.BooleanField(default=True)
    state = models.CharField(max_length=2, blank=True, default="")
    source_legacy_user_id = models.IntegerField(
        null=True, blank=True, help_text="users.user_id whose address describes it."
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "pipeline_properties"
        verbose_name_plural = "properties"
        constraints = [
            models.UniqueConstraint(
                fields=["household"],
                condition=Q(is_subject=True),
                name="uniq_subject_property_per_household",
            )
        ]

    def __str__(self):
        return f"Property {self.public_id}"


class Lien(models.Model):
    """An existing loan secured by a property, by lien position.

    A junior lien is a "Second lien" whether it is a closed-end loan or a line
    of credit (PRD D3); the label never says HELOC. `legacy_slot` records
    which legacy columns describe it, because financial_status carries a
    second mortgage and a HELOC in separate columns.

    Shared by the household. Which credit file reported it is a Tradeline.
    """

    class Position(models.IntegerChoices):
        FIRST = 1, "First lien"
        SECOND = 2, "Second lien"

    class LegacySlot(models.TextChoices):
        FIRST_MORTGAGE = "first_mortgage", "financial_status mortgage_*"
        SECOND_MORTGAGE = "second_mortgage", "financial_status second_mortgage_*"
        CREDIT_LINE = "credit_line", "financial_status heloc_*"

    SLOT_POSITION = {
        LegacySlot.FIRST_MORTGAGE: Position.FIRST,
        LegacySlot.SECOND_MORTGAGE: Position.SECOND,
        LegacySlot.CREDIT_LINE: Position.SECOND,
    }

    public_id = _public_id()
    property = models.ForeignKey(
        Property, on_delete=models.PROTECT, related_name="liens"
    )
    position = models.SmallIntegerField(choices=Position.choices)
    legacy_slot = models.CharField(max_length=16, choices=LegacySlot.choices)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "pipeline_liens"
        constraints = [
            models.UniqueConstraint(
                fields=["property", "legacy_slot"], name="uniq_lien_slot_per_property"
            )
        ]

    def __str__(self):
        return f"{self.get_position_display()} {self.public_id}"


class Tradeline(models.Model):
    """One person's credit file reporting a lien.

    FCRA attribution: a tradeline keeps the person whose file it came from,
    even though the lien it reports is shared by the household. Two spouses
    whose files both carry the mortgage give one Lien and two Tradelines, and
    nothing about one spouse's file is ever presented as the other's.
    """

    class Source(models.TextChoices):
        FINANCIAL_STATUS = "financial_status", "financial_status row"
        SOFT_PULL = "soft_pull", "soft_pull_entries row"

    public_id = _public_id()
    lien = models.ForeignKey(Lien, on_delete=models.PROTECT, related_name="tradelines")
    owner = models.ForeignKey(
        Person, on_delete=models.PROTECT, related_name="tradelines"
    )
    source = models.CharField(max_length=20, choices=Source.choices)
    legacy_financial_status_id = models.IntegerField(null=True, blank=True)
    legacy_soft_pull_entry_id = models.BigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "pipeline_tradelines"
        constraints = [
            models.UniqueConstraint(
                fields=["lien", "owner", "source"],
                name="uniq_tradeline_per_owner_source",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        source="financial_status",
                        legacy_financial_status_id__isnull=False,
                    )
                    | Q(source="soft_pull", legacy_soft_pull_entry_id__isnull=False)
                ),
                name="tradeline_points_at_its_source_row",
            ),
        ]

    def __str__(self):
        return f"Tradeline {self.public_id} owner={self.owner_id}"


# ---------------------------------------------------------------- pipeline


class Product(models.TextChoices):
    VA_CASH_OUT = "va_cash_out", "VA cash-out"
    VA_IRRRL = "va_irrrl", "VA IRRRL"
    FHA_CASH_OUT = "fha_cash_out", "FHA cash-out"
    SECOND_LIEN = "second_lien", "Second lien"
    DSCR = "dscr", "DSCR"
    CONVENTIONAL = "conventional", "Conventional"
    PURCHASE = "purchase", "Purchase"
    CASH_OUT_GENERAL = "cash_out_general", "Cash-out"


LEVEL_TO_PRODUCT = {
    LEVEL_VA_CASHOUT: Product.VA_CASH_OUT,
    LEVEL_IRRRL: Product.VA_IRRRL,
    LEVEL_FHA: Product.FHA_CASH_OUT,
    LEVEL_HELOC: Product.SECOND_LIEN,
    LEVEL_DSCR: Product.DSCR,
    LEVEL_CONVENTIONAL: Product.CONVENTIONAL,
    LEVEL_PURCHASE: Product.PURCHASE,
    LEVEL_CASHOUT_GENERAL: Product.CASH_OUT_GENERAL,
}


class OpportunityQuerySet(models.QuerySet):
    def visible_to(self, user):
        """org_scope.visible_opportunities() over these rows, with no rows at
        all for a login that has no PlatformRole (Salvador, 2026-10-22). Returns
        a ScopedResult: honour `redact_borrower` -- a lender's rows not yet
        submitted to them are counts only."""
        from pipeline_core.visibility import scoped_opportunities

        return scoped_opportunities(user, self)


class Opportunity(models.Model):
    """One deal a household is working toward, from created to closed (GV-01).

    The stage fields are not editable: record_stage_event() derives them from
    the StageEvent log and is the only writer (GV-03). `public_id` is the
    stable id GV-06 can hand to the MISMO export as goodloan_file_id.
    """

    public_id = _public_id()
    household = models.ForeignKey(
        Household, on_delete=models.PROTECT, related_name="opportunities"
    )
    property = models.ForeignKey(
        Property,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="opportunities",
    )
    primary_person = models.ForeignKey(
        Person,
        on_delete=models.PROTECT,
        related_name="primary_opportunities",
        help_text="The file the rep works; its legacy_user_id is GV-01's users FK.",
    )
    product = models.CharField(
        max_length=20, choices=Product.choices, null=True, blank=True
    )
    owner = models.ForeignKey(
        BrokerRep,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="owned_opportunities",
        help_text="The assigned loan officer. NULL = unowned.",
    )
    broker_company = models.ForeignKey(
        BrokerCompany,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="opportunities",
    )
    lender = models.ForeignKey(
        Lender,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="opportunities",
    )
    current_stage = models.CharField(
        max_length=24,
        choices=Stage.choices,
        default=Stage.OPPORTUNITY_CREATED,
        editable=False,
    )
    stage_entered_at = models.DateTimeField(editable=False)
    submitted_to_lender_at = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        help_text="First event proving the file reached a lender. Lender scoping keys on it.",
    )
    closed_reason = models.CharField(
        max_length=16,
        choices=EndedReason.choices,
        blank=True,
        default="",
        editable=False,
    )
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    objects = OpportunityQuerySet.as_manager()

    class Meta:
        db_table = "pipeline_opportunities"
        verbose_name_plural = "opportunities"
        indexes = [
            models.Index(fields=["current_stage"], name="idx_opp_stage"),
            models.Index(fields=["owner"], name="idx_opp_owner"),
            models.Index(fields=["broker_company"], name="idx_opp_company"),
            models.Index(fields=["lender"], name="idx_opp_lender"),
        ]
        constraints = [
            # A household works one deal at a time. A later offer (a second
            # lien after a cash-out closes) is a new opportunity once the
            # first is Closed or Ended.
            models.UniqueConstraint(
                fields=["household"],
                condition=~Q(current_stage__in=sorted(s.value for s in TERMINAL)),
                name="uniq_open_opportunity_per_household",
            ),
            models.CheckConstraint(
                condition=Q(closed_reason="") | Q(current_stage=Stage.ENDED),
                name="opp_closed_reason_only_when_ended",
            ),
        ]

    def __str__(self):
        return f"Opportunity {self.public_id} ({self.get_current_stage_display()})"


class AppendOnlyError(Exception):
    """An attempt to change or delete a stage event."""


class _AppendOnlyQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise AppendOnlyError("stage events are append-only")

    def delete(self):
        raise AppendOnlyError("stage events are append-only")

    def bulk_update(self, objs, fields, batch_size=None):
        raise AppendOnlyError("stage events are append-only")


class StageEvent(models.Model):
    """One thing that happened to an opportunity, as its source reported it.

    Append-only (GV-03): the ORM refuses update and delete, and a database
    trigger (migration 0002) refuses them from any other client too. An
    opportunity's stage is a function of these rows alone -- see
    pipeline_core.services.derive_state -- so days-in-stage and GV-09's
    timeline come straight from here.
    """

    event_id = models.CharField(
        max_length=200,
        unique=True,
        help_text="Unique per update from its source; a replay writes nothing.",
    )
    opportunity = models.ForeignKey(
        Opportunity, on_delete=models.PROTECT, related_name="stage_events"
    )
    stage = models.CharField(max_length=24, choices=Stage.choices)
    source = models.CharField(
        max_length=64,
        help_text="dashboard_log, cam, mismo_send, los:<lender>, manual_admin, ...",
    )
    reason = models.CharField(
        max_length=16, choices=EndedReason.choices, blank=True, default=""
    )
    occurred_at = models.DateTimeField(help_text="When it happened at the source.")
    received_at = models.DateTimeField(default=timezone.now)
    raw_ref = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Pointer to the source row or stored payload, e.g. dashboard_access_log:123.",
    )
    recorded_by_user_id = models.IntegerField(
        null=True, blank=True, help_text="InternalUser.id when a person recorded it."
    )

    objects = _AppendOnlyQuerySet.as_manager()

    class Meta:
        db_table = "pipeline_stage_events"
        ordering = ["occurred_at", "id"]
        indexes = [
            models.Index(
                fields=["opportunity", "occurred_at"], name="idx_stage_event_opp"
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(stage=Stage.ENDED) & ~Q(reason="")
                    | ~Q(stage=Stage.ENDED) & Q(reason="")
                ),
                name="stage_event_reason_iff_ended",
            ),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise AppendOnlyError("stage events are append-only")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError("stage events are append-only")

    def __str__(self):
        return f"{self.stage} via {self.source} at {self.occurred_at:%Y-%m-%d %H:%M}"


class StageStallLimit(models.Model):
    """GV-10: a stall limit an admin set, overriding stages.STALL_LIMITS.

    A row with a lender applies to that lender's files; a row without one to
    every file. pipeline_core.stall reads them on each request, so a change
    shows on the next page load. Edited in the Django admin.
    """

    stage = models.CharField(max_length=24, choices=Stage.choices)
    lender = models.ForeignKey(
        Lender,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="stall_limits",
        help_text="Empty = every lender.",
    )
    days = models.PositiveSmallIntegerField()
    business_days = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "pipeline_stall_limits"
        constraints = [
            models.UniqueConstraint(
                fields=["stage", "lender"],
                condition=Q(lender__isnull=False),
                name="uniq_stall_limit_per_lender_stage",
            ),
            models.UniqueConstraint(
                fields=["stage"],
                condition=Q(lender__isnull=True),
                name="uniq_default_stall_limit_per_stage",
            ),
            # Closed and Ended files are never stalled (GV-10).
            models.CheckConstraint(
                condition=~Q(stage__in=sorted(s.value for s in TERMINAL)),
                name="stall_limit_not_on_a_final_stage",
            ),
        ]

    def __str__(self):
        unit = "business days" if self.business_days else "days"
        return f"{self.get_stage_display()}: {self.days} {unit} ({self.lender or 'every lender'})"
