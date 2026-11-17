"""Who sees what: role scoping for God View and broker routing (GV-02).

EXSTNGIMPL-481. ``visible_opportunities(user, qs)`` narrows a queryset to the
rows a user may see. It filters a queryset the caller passes in instead of
querying a model itself, so it works before GV-01's Opportunity exists and
for any model with these five fields:

- ``owner`` -- ForeignKey to BrokerRep (the loan officer on the file)
- ``broker_company`` -- ForeignKey to BrokerCompany
- ``lender`` -- ForeignKey to Lender, nullable
- ``submitted_to_lender_at`` -- nullable datetime, set when the file is first
  submitted to that lender
- ``current_stage`` -- one of GV-01's stage strings (see IN_PROCESSING_STAGES)

The contract was agreed with the God View session on 2026-10-21.
"""

from dataclasses import dataclass

from django.db.models import BooleanField, Case, QuerySet, Value, When

from sales_app.models import AEAssignment, BrokerRep, CampaignTarget, PlatformRole

#: Name of the per-row annotation added to lender-scoped querysets.
REDACTED_FIELD = "borrower_redacted"

#: GV-01 stages a processor sees: application submitted onward, excluding
#: ``ended`` (suspended / denied / withdrawn). Mirrors V3's processor scope
#: (deals after Send to Processing). GV-01 imports this constant.
IN_PROCESSING_STAGES = (
    "application_submitted",
    "submitted_to_lender",
    "conditionally_approved",
    "clear_to_close",
    "closed",
)


@dataclass(frozen=True)
class ScopedResult:
    """A scoped queryset plus whether any of its rows must hide the borrower.

    ``redact_borrower`` is True only for lender users. Their rows carry a
    ``borrower_redacted`` annotation: True for a file not yet submitted to
    that lender.
    """

    qs: QuerySet
    redact_borrower: bool
    role: str | None


def platform_role_for(user):
    """The user's PlatformRole, or None for anonymous users and users without one."""
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    return (
        PlatformRole.objects.select_related("broker_company", "lender")
        .filter(user_id=user.pk)
        .first()
    )


def visible_opportunities(user, qs):
    """Narrow ``qs`` to what ``user`` may see.

    - admin: every row.
    - broker_owner: rows of their broker company.
    - ae: rows of the broker companies the AE is assigned to.
    - rep: rows the rep owns.
    - lender: rows sent to their lender. A row not yet submitted to that
      lender has ``borrower_redacted=True``.
    - processor: their broker company's rows whose ``current_stage`` is in
      IN_PROCESSING_STAGES.

    Lender redaction rule (pilot, until counsel answers GV-19 /
    EXSTNGIMPL-506): before a file is submitted, a lender may see counts and
    rates only. A caller must NEVER render a row with ``borrower_redacted``
    set as a list item with borrower fields (name, contact, address). Show
    those rows only as aggregates.

    Anyone else gets an EMPTY queryset, never an error and never every row.
    That covers users with no PlatformRole, a broker owner, processor or
    lender user whose company or lender isn't set, and a rep with no active
    BrokerRep. V3's telemarketer, LO assistant and capital-markets users have
    no PlatformRole and land here: "others none for now" (Salvador,
    2026-10-21).

    No role, no clients -- Django superusers included (Salvador, 2026-10-22).
    An admin login sees every row only once it has an admin PlatformRole;
    is_superuser alone grants nothing here. A superuser with another role
    gets that role's scope.
    """
    role = platform_role_for(user)
    if role is None:
        return ScopedResult(qs.none(), False, None)

    if role.role == PlatformRole.ADMIN:
        return ScopedResult(qs, False, role.role)

    if role.role == PlatformRole.BROKER_OWNER:
        if not role.broker_company_id:
            return ScopedResult(qs.none(), False, role.role)
        return ScopedResult(
            qs.filter(broker_company_id=role.broker_company_id), False, role.role
        )

    if role.role == PlatformRole.AE:
        company_ids = list(
            AEAssignment.objects.filter(account_executive__user_id=user.pk).values_list(
                "broker_company_id", flat=True
            )
        )
        return ScopedResult(
            qs.filter(broker_company_id__in=company_ids), False, role.role
        )

    if role.role == PlatformRole.REP:
        rep = BrokerRep.objects.filter(user_id=user.pk, active=True).first()
        if rep is None:
            return ScopedResult(qs.none(), False, role.role)
        return ScopedResult(qs.filter(owner_id=rep.pk), False, role.role)

    if role.role == PlatformRole.LENDER:
        if not role.lender_id:
            return ScopedResult(qs.none(), True, role.role)
        scoped = qs.filter(lender_id=role.lender_id).annotate(
            **{
                REDACTED_FIELD: Case(
                    When(submitted_to_lender_at__isnull=True, then=Value(True)),
                    default=Value(False),
                    output_field=BooleanField(),
                )
            }
        )
        return ScopedResult(scoped, True, role.role)

    if role.role == PlatformRole.PROCESSOR:
        if not role.broker_company_id:
            return ScopedResult(qs.none(), False, role.role)
        return ScopedResult(
            qs.filter(
                broker_company_id=role.broker_company_id,
                current_stage__in=IN_PROCESSING_STAGES,
            ),
            False,
            role.role,
        )

    return ScopedResult(qs.none(), False, role.role)


def can_receive_transfer(user_id, state):
    """True only for an active loan officer licensed in ``state`` (OB-3).

    A telemarketer, LO assistant or anyone else without an active BrokerRep
    has no licensed states, so they can never receive a transfer.
    """
    return (
        BrokerRep.objects.filter(user_id=user_id, active=True)
        .filter(licensed_states__contains=[(state or "").upper()])
        .exists()
    )


# --- Broker routing (BR-1, EXSTNGIMPL-516) -----------------------------------

#: Roles that may see fit scores and rankings. Loan officers never do.
SCORE_ROLES = (PlatformRole.ADMIN, PlatformRole.BROKER_OWNER, PlatformRole.AE)


def can_see_scores(user):
    """True for admins, broker owners and AEs; never for a loan officer.
    Reads the PlatformRole only: a superuser with no role sees no scores
    (Salvador, 2026-10-22)."""
    role = platform_role_for(user)
    return role is not None and role.role in SCORE_ROLES


def _routing_scope(user):
    """("all" | "companies" | "rep" | "none", value) for the routing tables.
    No PlatformRole means "none", superusers included (Salvador, 2026-10-22)."""
    role = platform_role_for(user)
    if role is None:
        return "none", None
    if role.role == PlatformRole.ADMIN:
        return "all", None
    if role.role == PlatformRole.BROKER_OWNER and role.broker_company_id:
        return "companies", [role.broker_company_id]
    if role.role == PlatformRole.AE:
        return "companies", list(
            AEAssignment.objects.filter(account_executive__user_id=user.pk).values_list(
                "broker_company_id", flat=True
            )
        )
    if role.role == PlatformRole.REP:
        rep = BrokerRep.objects.filter(user_id=user.pk, active=True).first()
        if rep is not None:
            return "rep", rep.pk
    return "none", None


def visible_routing_rows(
    user, qs, rep_field="broker_rep", company_field="broker_company"
):
    """Narrow a broker-routing queryset (closed loans, actions, profiles).

    admin: everything. Broker owner: their company. AE: the companies they
    are assigned to. Loan officer: rows where ``rep_field`` is them. Anyone
    else, including lender and processor users: nothing.
    """
    kind, value = _routing_scope(user)
    if kind == "all":
        return qs
    if kind == "companies":
        return qs.filter(**{f"{company_field}__in": value})
    if kind == "rep":
        return qs.filter(**{rep_field: value})
    return qs.none()


def visible_campaigns(user, qs):
    """Campaigns a user may open. A loan officer sees only campaigns they are
    assigned to (targeted, not holdout), and never their score or rank."""
    kind, value = _routing_scope(user)
    if kind == "rep":
        return qs.filter(
            targets__broker_rep=value, targets__group=CampaignTarget.TARGETED
        ).distinct()
    return visible_routing_rows(user, qs, company_field="broker_company")
