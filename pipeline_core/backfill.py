"""Build the entity graph from today's legacy rows. Idempotent; plan first.

build_plan() only reads. It loads the legacy rows (users, the latest
financial_status per client, active household_members, client_owners) and
the graph built so far, and returns what is missing. apply_plan() writes
exactly that. Re-running after a full apply plans nothing.

What maps to what (docs/adr/0001-god-view-entity-model.md):

* users row -> Person (legacy_user_id).
* households row with active members -> Household (legacy_household_id);
  every client in no household -> a household of one.
* active household_members row -> HouseholdMembership (role kept).
* each household -> one subject Property, state from the primary's users row.
* each lien slot a member's latest financial_status reports (first mortgage,
  second mortgage, credit line) -> one Lien per household per slot, plus one
  Tradeline per member whose file reports it, owned by that member (FCRA).
* each household with no opportunity -> one Opportunity at Opportunity
  created, owned by the primary's client_owners rep when that rep is an
  active BrokerRep (sales_app org model), with its opportunity_created
  StageEvent (source backfill).

Only user_id and state are read from `users`. No name, contact or date of
birth is loaded, so none can reach the graph or the command's output.

A client linked in household_members AFTER the graph gave them a household
of one is counted as `linked_since_backfill` and left where it is: moving
them means merging two opportunities, which is a rep's decision.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, time
from datetime import timezone as dt_timezone

from django.db import transaction
from django.db.models import Min
from django.utils import timezone

from pipeline_core.models import (
    LEVEL_TO_PRODUCT,
    Household,
    HouseholdMembership,
    Lien,
    Opportunity,
    Person,
    Property,
    StageEvent,
    Tradeline,
)
from pipeline_core.stages import Source, Stage
from sales_app.models import BrokerCompany, BrokerRep

BATCH = 2000

SLOT_FIELDS = {
    Lien.LegacySlot.FIRST_MORTGAGE: (
        "mortgage_overall_balance",
        "mortgage_monthly_payment",
    ),
    Lien.LegacySlot.SECOND_MORTGAGE: (
        "second_mortgage_balance",
        "second_mortgage_monthly_payment",
    ),
    Lien.LegacySlot.CREDIT_LINE: ("heloc_balance", "heloc_payment"),
}
FS_FIELDS = (
    "financial_status_id",
    "user_id",
    "level",
    *{f for pair in SLOT_FIELDS.values() for f in pair},
)


def reported_slots(fs_row):
    """The lien slots a financial_status row reports: a balance or a payment above zero."""
    return [
        slot
        for slot, fields in SLOT_FIELDS.items()
        if any((fs_row.get(f) or 0) > 0 for f in fields)
    ]


@dataclass
class HouseholdPlan:
    key: tuple  # ("graph", id) | ("legacy", households.id) | ("single", user_id)
    members: list  # [(user_id, role)], primary first
    create_household: bool = False
    new_memberships: list = field(default_factory=list)  # [(user_id, role, source)]
    create_property: bool = False
    property_state: str = ""
    new_liens: list = field(default_factory=list)  # [slot]
    new_tradelines: list = field(default_factory=list)  # [(slot, user_id, fs_id)]
    opportunity: dict | None = None


@dataclass
class Plan:
    households: list
    new_person_user_ids: list
    counts: Counter
    default_company_id: int | None = None


def _only(qs, field, ids):
    """Narrow qs to ids on a restricted run. A full run reads whole tables:
    a 225k-element IN list costs minutes and narrows nothing."""
    return qs if ids is None else qs.filter(**{f"{field}__in": list(ids)})


def _few(ids, limit=5000):
    """ids when there are few enough to filter on, else None (read it all)."""
    ids = list(ids)
    return ids if len(ids) <= limit else None


def _load_legacy(user_ids):
    from sales_app.models import ClientOwner, FinancialStatus, HouseholdMember, Users

    users = Users.objects.all()
    if user_ids is not None:
        users = users.filter(user_id__in=user_ids)
    states = {
        uid: (st or "").strip().upper()
        for uid, st in users.values_list("user_id", "state")
    }

    fs_qs = _only(FinancialStatus.objects.all(), "user_id", user_ids)
    latest = {
        row["user_id"]: row
        for row in fs_qs.order_by("user_id", "-created_at", "-financial_status_id")
        .distinct("user_id")
        .values(*FS_FIELDS)
    }
    first_seen = dict(
        fs_qs.values("user_id")
        .annotate(first=Min("created_at"))
        .values_list("user_id", "first")
    )

    legacy_households = defaultdict(list)
    missing_members = 0
    for hh_id, uid, role in (
        HouseholdMember.objects.filter(unlinked_at__isnull=True)
        .order_by("household_id", "user_id")
        .values_list("household_id", "user_id", "role")
    ):
        if uid in states:
            legacy_households[hh_id].append((uid, role))
        elif user_ids is None:
            missing_members += 1

    owners = dict(
        _only(ClientOwner.objects.all(), "user_id", user_ids).values_list(
            "user_id", "owner_rep_id"
        )
    )
    return states, latest, first_seen, legacy_households, missing_members, owners


def _primary_first(members):
    return sorted(members, key=lambda m: (m[1] != "primary", m[0]))


def build_plan(user_ids=None, default_company_name=None):
    """Plan the back-fill. Reads only; writes nothing."""
    counts = Counter()
    default_company_id = None
    if default_company_name:
        default_company_id = BrokerCompany.objects.get(name=default_company_name).pk

    states, latest, first_seen, legacy_households, missing_members, owners = (
        _load_legacy(user_ids)
    )
    counts["legacy_users"] = len(states)
    counts["legacy_users_with_financial_status"] = len(latest)
    counts["legacy_households_with_active_members"] = len(legacy_households)
    counts["legacy_active_household_members"] = sum(
        map(len, legacy_households.values())
    )
    counts["legacy_household_members_missing_user"] = missing_members
    counts["legacy_client_owners"] = len(owners)

    persons = dict(
        _only(Person.objects.all(), "legacy_user_id", user_ids).values_list(
            "legacy_user_id", "pk"
        )
    )
    person_to_uid = {pk: uid for uid, pk in persons.items()}
    memberships = {}  # user_id -> (household_id, role)
    restricted = user_ids is not None
    for pid, hid, role in _only(
        HouseholdMembership.objects.filter(left_at__isnull=True),
        "person_id",
        persons.values() if restricted else None,
    ).values_list("person_id", "household_id", "role"):
        if pid in person_to_uid:
            memberships[person_to_uid[pid]] = (hid, role)
    graph_by_legacy_hh = dict(
        Household.objects.filter(legacy_household_id__isnull=False).values_list(
            "legacy_household_id", "pk"
        )
    )
    legacy_hh_of_graph = {pk: legacy for legacy, pk in graph_by_legacy_hh.items()}
    legacy_of_user = {
        uid: hh for hh, members in legacy_households.items() for uid, _ in members
    }
    legacy_role = {
        uid: role for members in legacy_households.values() for uid, role in members
    }

    groups = defaultdict(list)
    for uid in states:
        if uid in memberships:
            hid, role = memberships[uid]
            groups[("graph", hid)].append((uid, role))
            hh = legacy_of_user.get(uid)
            if hh is not None and legacy_hh_of_graph.get(hid) != hh:
                counts["anomaly_linked_since_backfill"] += 1
            continue
        hh = legacy_of_user.get(uid)
        if hh is None:
            groups[("single", uid)].append((uid, "primary"))
        elif hh in graph_by_legacy_hh:
            groups[("graph", graph_by_legacy_hh[hh])].append((uid, legacy_role[uid]))
        else:
            groups[("legacy", hh)].append((uid, legacy_role[uid]))

    graph_ids = [key[1] for key in groups if key[0] == "graph"] if restricted else None
    subject_props = set(
        _only(
            Property.objects.filter(is_subject=True), "household_id", graph_ids
        ).values_list("household_id", flat=True)
    )
    liens = set(
        _only(Lien.objects.all(), "property__household_id", graph_ids).values_list(
            "property__household_id", "legacy_slot"
        )
    )
    tradelines = set(
        _only(
            Tradeline.objects.filter(source=Tradeline.Source.FINANCIAL_STATUS),
            "lien__property__household_id",
            graph_ids,
        ).values_list(
            "lien__property__household_id", "lien__legacy_slot", "owner__legacy_user_id"
        )
    )
    with_opportunity = set(
        _only(Opportunity.objects.all(), "household_id", graph_ids).values_list(
            "household_id", flat=True
        )
    )
    # client_owners.owner_rep_id is an InternalUser id; BrokerRep.user_id too.
    reps = BrokerRep.objects.filter(active=True, user_id__in=set(owners.values()))
    staff = dict(reps.values_list("user_id", "pk"))
    staff_company = dict(reps.values_list("pk", "broker_company_id"))

    plans = []
    for key, members in groups.items():
        members = _primary_first(members)
        plan = HouseholdPlan(key=key, members=members)
        existing = key[0] == "graph"
        hid = key[1] if existing else None
        if not existing:
            plan.create_household = True
            counts[f"create_households_{key[0]}"] += 1
        for uid, role in members:
            if uid not in memberships:
                source = (
                    HouseholdMembership.Source.SINGLETON
                    if key[0] == "single"
                    else HouseholdMembership.Source.LEGACY_LINK
                )
                plan.new_memberships.append((uid, role, source))
        counts["create_memberships"] += len(plan.new_memberships)

        primary_uid = members[0][0]
        if not existing or hid not in subject_props:
            plan.create_property = True
            plan.property_state = states.get(primary_uid) or next(
                (states[u] for u, _ in members if states.get(u)), ""
            )
            counts["create_properties"] += 1

        for uid, _ in members:
            fs = latest.get(uid)
            if fs is None:
                continue
            for slot in reported_slots(fs):
                if (hid, slot) not in liens and slot not in plan.new_liens:
                    plan.new_liens.append(slot)
                    counts[f"create_liens_{slot}"] += 1
                if (hid, slot, uid) not in tradelines:
                    plan.new_tradelines.append((slot, uid, fs["financial_status_id"]))
                    counts["create_tradelines"] += 1
        if len({uid for _, uid, _ in plan.new_tradelines}) > 1:
            counts["households_with_shared_lien_reported_by_two_files"] += 1

        if not existing or hid not in with_opportunity:
            counts["create_opportunities"] += 1
            level = next(
                (
                    latest[u]["level"]
                    for u, _ in members
                    if u in latest and latest[u]["level"]
                ),
                None,
            )
            owner_rep_id = next((owners[u] for u, _ in members if u in owners), None)
            owner_pk = staff.get(owner_rep_id)
            if owner_rep_id is None:
                counts["opportunities_unowned_no_client_owner"] += 1
            elif owner_pk is None:
                counts["opportunities_unowned_rep_not_an_active_broker_rep"] += 1
            else:
                counts["opportunities_owned"] += 1
            company = staff_company.get(owner_pk) or default_company_id
            if company is None:
                counts["opportunities_without_broker_company"] += 1
            dates = [first_seen[u] for u, _ in members if first_seen.get(u)]
            plan.opportunity = {
                "primary_uid": primary_uid,
                "product": LEVEL_TO_PRODUCT.get(level),
                "owner_id": owner_pk,
                "broker_company_id": company,
                "occurred_at": (
                    datetime.combine(min(dates), time(0), tzinfo=dt_timezone.utc)
                    if dates
                    else None
                ),
                "raw_ref": (
                    f"financial_status:{latest[primary_uid]['financial_status_id']}"
                    if primary_uid in latest
                    else f"users:{primary_uid}"
                ),
            }
            counts[f"product_{plan.opportunity['product'] or 'unknown'}"] += 1

        if (
            plan.create_household
            or plan.new_memberships
            or plan.create_property
            or plan.new_liens
            or plan.new_tradelines
            or plan.opportunity
        ):
            plans.append(plan)

    new_people = sorted(set(states) - set(persons))
    counts["create_persons"] = len(new_people)
    counts["existing_persons"] = len(persons)
    return Plan(plans, new_people, counts, default_company_id)


def apply_plan(plan, now=None):
    """Write what build_plan() found missing, in one transaction."""
    now = now or timezone.now()
    with transaction.atomic():
        Person.objects.bulk_create(
            [
                Person(legacy_user_id=uid, created_at=now)
                for uid in plan.new_person_user_ids
            ],
            batch_size=BATCH,
        )
        all_uids = {uid for hp in plan.households for uid, _ in hp.members}
        person_of = dict(
            _only(Person.objects.all(), "legacy_user_id", _few(all_uids)).values_list(
                "legacy_user_id", "pk"
            )
        )

        to_create = [hp for hp in plan.households if hp.create_household]
        created = Household.objects.bulk_create(
            [
                Household(
                    legacy_household_id=hp.key[1] if hp.key[0] == "legacy" else None,
                    created_at=now,
                )
                for hp in to_create
            ],
            batch_size=BATCH,
        )
        household_of = {hp.key: hh.pk for hp, hh in zip(to_create, created)}
        for hp in plan.households:
            if hp.key[0] == "graph":
                household_of[hp.key] = hp.key[1]

        HouseholdMembership.objects.bulk_create(
            [
                HouseholdMembership(
                    household_id=household_of[hp.key],
                    person_id=person_of[uid],
                    role=role,
                    source=source,
                    joined_at=now,
                )
                for hp in plan.households
                for uid, role, source in hp.new_memberships
            ],
            batch_size=BATCH,
        )

        new_props = [hp for hp in plan.households if hp.create_property]
        Property.objects.bulk_create(
            [
                Property(
                    household_id=household_of[hp.key],
                    is_subject=True,
                    state=hp.property_state,
                    source_legacy_user_id=hp.members[0][0],
                    created_at=now,
                )
                for hp in new_props
            ],
            batch_size=BATCH,
        )
        hids = _few(household_of.values())
        property_of = dict(
            _only(
                Property.objects.filter(is_subject=True), "household_id", hids
            ).values_list("household_id", "pk")
        )

        Lien.objects.bulk_create(
            [
                Lien(
                    property_id=property_of[household_of[hp.key]],
                    position=Lien.SLOT_POSITION[slot],
                    legacy_slot=slot,
                    created_at=now,
                )
                for hp in plan.households
                for slot in hp.new_liens
            ],
            batch_size=BATCH,
        )
        lien_of = {
            (hid, slot): pk
            for pk, hid, slot in _only(
                Lien.objects.all(), "property__household_id", hids
            ).values_list("pk", "property__household_id", "legacy_slot")
        }
        Tradeline.objects.bulk_create(
            [
                Tradeline(
                    lien_id=lien_of[(household_of[hp.key], slot)],
                    owner_id=person_of[uid],
                    source=Tradeline.Source.FINANCIAL_STATUS,
                    legacy_financial_status_id=fs_id,
                    created_at=now,
                )
                for hp in plan.households
                for slot, uid, fs_id in hp.new_tradelines
            ],
            batch_size=BATCH,
        )

        with_opp = [hp for hp in plan.households if hp.opportunity]
        opportunities = Opportunity.objects.bulk_create(
            [
                Opportunity(
                    household_id=household_of[hp.key],
                    property_id=property_of[household_of[hp.key]],
                    primary_person_id=person_of[hp.opportunity["primary_uid"]],
                    product=hp.opportunity["product"],
                    owner_id=hp.opportunity["owner_id"],
                    broker_company_id=hp.opportunity["broker_company_id"],
                    current_stage=Stage.OPPORTUNITY_CREATED,
                    stage_entered_at=hp.opportunity["occurred_at"] or now,
                    created_at=hp.opportunity["occurred_at"] or now,
                )
                for hp in with_opp
            ],
            batch_size=BATCH,
        )
        StageEvent.objects.bulk_create(
            [
                StageEvent(
                    event_id=f"backfill:{opp.public_id}:opportunity_created",
                    opportunity=opp,
                    stage=Stage.OPPORTUNITY_CREATED,
                    source=Source.BACKFILL,
                    occurred_at=opp.stage_entered_at,
                    received_at=now,
                    raw_ref=hp.opportunity["raw_ref"],
                )
                for hp, opp in zip(with_opp, opportunities)
            ],
            batch_size=BATCH,
        )
    return len(opportunities)
