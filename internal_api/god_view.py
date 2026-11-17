"""God View for the rep app: the pipeline (GV-08), a prospect's timeline
(GV-09) and stall flags (GV-10), scoped by role (GV-11).

Every row comes through pipeline_core.visibility, which is
org_scope.visible_opportunities(): a rep sees their own files, a broker owner
their company's, an AE their assigned companies', a lender the files sent to
them, an admin everything, and a login with no PlatformRole nothing. A
lender's files not yet submitted to them are counted, never listed or named
(GV-11, until counsel answers GV-19).

Nothing is computed for the app beyond what Django already holds: stages and
their timestamps are the StageEvent log's, days in stage and the stall flag
are pipeline_core.stall's. Times are ISO 8601 in UTC; the app shows them in
the viewer's time zone.
"""

from datetime import date

from django.utils import timezone

from auth_app.models import UserAccessLog
from auth_app.signals import get_client_ip
from pipeline_core.models import Product
from pipeline_core.stages import PURCHASE_ONLY, STAGE_ORDER, EndedReason, Source, Stage
from pipeline_core.stall import StallRules
from pipeline_core.visibility import nameable_opportunities, scoped_opportunities
from sales_app.models import BrokerCompany, BrokerRep, Users
from sales_app.org_scope import REDACTED_FIELD

DEFAULT_CARDS = 50
MAX_CARDS = 500
COLUMNS = [s for s in STAGE_ORDER if s != Stage.ENDED]


class FilterError(ValueError):
    pass


def audit(request, principal):
    """GV-11: one UserAccessLog row per God View read."""
    UserAccessLog.objects.create(
        event=UserAccessLog.GOD_VIEW,
        user=principal.rep,
        path=request.get_full_path()[:255],
        ip_address=get_client_ip(request) or "0.0.0.0",
        user_agent=request.META.get("HTTP_USER_AGENT", "Unknown")[:255],
    )


def _int(params, key):
    value = params.get(key)
    if value in (None, ""):
        return None
    if not str(value).isdigit():
        raise FilterError(f"{key} must be a whole number.")
    return int(value)


def _date(params, key):
    value = params.get(key)
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise FilterError(f"{key} must be a date, YYYY-MM-DD.")


def parse_filters(params):
    product = params.get("product") or None
    if product and product not in Product.values:
        raise FilterError(f"product must be one of {', '.join(Product.values)}.")
    stage = params.get("stage") or None
    if stage and stage not in Stage.values:
        raise FilterError("stage is not a pipeline stage.")
    limit = _int(params, "limit")
    return {
        "broker": _int(params, "broker"),
        "rep": _int(params, "rep"),
        "product": product,
        "createdFrom": _date(params, "createdFrom"),
        "createdTo": _date(params, "createdTo"),
        "stalled": str(params.get("stalled", "")).lower() in ("1", "true", "yes"),
        "stage": stage,
        "limit": min(limit if limit is not None else DEFAULT_CARDS, MAX_CARDS),
    }


_FIELDS = (
    "id",
    "public_id",
    "current_stage",
    "stage_entered_at",
    "created_at",
    "product",
    "closed_reason",
    "lender_id",
    "owner_id",
    "broker_company_id",
    "primary_person__legacy_user_id",
)


def _iso(value):
    return value.isoformat() if value else None


def _names(model, ids, label):
    fields = ("full_name", "username") if model is BrokerRep else ("name",)
    return {
        row["id"]: label(row)
        for row in model.objects.filter(pk__in=ids).values("id", *fields)
    }


def _rep_label(row):
    return row.get("full_name") or row.get("username")


def _cards(rows):
    """The card JSON for rows that may be listed (never a redacted one)."""
    client_ids = [r["primary_person__legacy_user_id"] for r in rows]
    borrowers = {
        u["user_id"]: " ".join(p for p in (u["first_name"], u["last_name"]) if p)
        for u in Users.objects.filter(user_id__in=client_ids).values(
            "user_id", "first_name", "last_name"
        )
    }
    reps = _names(BrokerRep, {r["owner_id"] for r in rows}, _rep_label)
    brokers = _names(
        BrokerCompany, {r["broker_company_id"] for r in rows}, lambda r: r["name"]
    )
    cards = []
    for r in rows:
        stall = r["stall"]
        client_id = r["primary_person__legacy_user_id"]
        cards.append(
            {
                "opportunityId": str(r["public_id"]),
                "clientId": client_id,
                "borrowerName": borrowers.get(client_id) or None,
                "product": r["product"],
                "productLabel": Product(r["product"]).label if r["product"] else None,
                "stage": r["current_stage"],
                "stageLabel": Stage(r["current_stage"]).label,
                "stageEnteredAt": _iso(r["stage_entered_at"]),
                "createdAt": _iso(r["created_at"]),
                "daysInStage": stall.days_in_stage,
                "stall": (
                    {
                        "limitDays": stall.limit.days,
                        "businessDays": stall.limit.business_days,
                        "confirmed": stall.limit.confirmed,
                        "stalled": stall.stalled,
                    }
                    if stall.limit
                    else None
                ),
                "endedReason": r["closed_reason"] or None,
                "owner": (
                    {"id": r["owner_id"], "name": reps.get(r["owner_id"])}
                    if r["owner_id"]
                    else None
                ),
                "broker": (
                    {
                        "id": r["broker_company_id"],
                        "name": brokers.get(r["broker_company_id"]),
                    }
                    if r["broker_company_id"]
                    else None
                ),
            }
        )
    return cards


def _options(qs):
    """What the filter chips offer: only brokers, reps and products in scope."""
    seen = (
        qs.order_by().values_list("broker_company_id", "owner_id", "product").distinct()
    )
    broker_ids, rep_ids, products = set(), set(), set()
    for broker_id, rep_id, product in seen:
        broker_ids.add(broker_id)
        rep_ids.add(rep_id)
        products.add(product)
    brokers = _names(BrokerCompany, broker_ids - {None}, lambda r: r["name"])
    reps = _names(BrokerRep, rep_ids - {None}, _rep_label)
    return {
        "brokers": [
            {"id": k, "name": v} for k, v in sorted(brokers.items(), key=lambda i: i[1])
        ],
        "reps": [
            {"id": k, "name": v}
            for k, v in sorted(reps.items(), key=lambda i: i[1] or "")
        ],
        "products": [
            {"value": p.value, "label": p.label} for p in Product if p.value in products
        ],
    }


def pipeline(user, filters, now=None):
    """GET /internal/pipeline/: stage columns with counts and cards."""
    scoped = scoped_opportunities(user)
    qs = scoped.qs
    options = _options(qs)
    if filters["broker"] is not None:
        qs = qs.filter(broker_company_id=filters["broker"])
    if filters["rep"] is not None:
        qs = qs.filter(owner_id=filters["rep"])
    if filters["product"]:
        qs = qs.filter(product=filters["product"])
    if filters["createdFrom"]:
        qs = qs.filter(created_at__date__gte=filters["createdFrom"])
    if filters["createdTo"]:
        qs = qs.filter(created_at__date__lte=filters["createdTo"])
    fields = _FIELDS + ((REDACTED_FIELD,) if scoped.redact_borrower else ())
    rules = StallRules()
    by_stage = {stage.value: [] for stage in STAGE_ORDER}
    # Oldest stage entry first = longest in stage first.
    for row in qs.order_by("stage_entered_at", "id").values(*fields):
        row["stall"] = rules.status(
            row["current_stage"], row["lender_id"], row["stage_entered_at"], now
        )
        if filters["stalled"] and not row["stall"].stalled:
            continue
        by_stage[row["current_stage"]].append(row)

    def column(stage, rows):
        listable = [r for r in rows if not r.get(REDACTED_FIELD)]
        shown = (
            listable[: filters["limit"]] if filters["stage"] in (None, stage) else []
        )
        return {
            "stage": stage.value,
            "label": stage.label,
            "purchaseOnly": stage in PURCHASE_ONLY,
            "count": len(rows),
            "stalledCount": sum(r["stall"].stalled for r in rows),
            "redactedCount": len(rows) - len(listable),
            "cards": _cards(shown),
        }

    ended_rows = by_stage[Stage.ENDED]
    ended = column(Stage.ENDED, ended_rows)
    ended["byReason"] = {
        reason.value: sum(r["closed_reason"] == reason for r in ended_rows)
        for reason in EndedReason
    }
    return {
        "role": scoped.role,
        "redactsBorrowers": scoped.redact_borrower,
        "asOf": _iso(now or timezone.now()),
        "filters": {
            **filters,
            "createdFrom": _iso(filters["createdFrom"]),
            "createdTo": _iso(filters["createdTo"]),
        },
        "options": options,
        "total": sum(len(rows) for rows in by_stage.values()),
        "columns": [column(stage, by_stage[stage]) for stage in COLUMNS],
        "ended": ended,
    }


def source_label(source):
    if source in Source.values:
        return Source(source).label
    if source.startswith("los:"):
        return f"Lender LOS ({source[4:]})"
    return source


def timeline(user, opportunity_id, now=None):
    """GET /internal/opportunities/<id>/timeline/: every stage event, newest
    first, or None when the caller may not see this file by name."""
    opp = nameable_opportunities(user).filter(public_id=opportunity_id).first()
    if opp is None:
        return None
    row = {
        "id": opp.pk,
        "public_id": opp.public_id,
        "current_stage": opp.current_stage,
        "stage_entered_at": opp.stage_entered_at,
        "created_at": opp.created_at,
        "product": opp.product,
        "closed_reason": opp.closed_reason,
        "lender_id": opp.lender_id,
        "owner_id": opp.owner_id,
        "broker_company_id": opp.broker_company_id,
        "primary_person__legacy_user_id": opp.primary_person.legacy_user_id,
    }
    row["stall"] = StallRules().status(
        opp.current_stage, opp.lender_id, opp.stage_entered_at, now
    )
    events = list(opp.stage_events.order_by("-occurred_at", "-id"))
    opens = sorted(
        e.occurred_at
        for e in events
        if e.stage == Stage.DASHBOARD_OPENED and e.source == Source.DASHBOARD_LOG
    )
    return {
        "opportunity": _cards([row])[0],
        "dashboardOpens": {
            "count": len(opens),
            "first": _iso(opens[0]) if opens else None,
            "last": _iso(opens[-1]) if opens else None,
        },
        "events": [
            {
                "stage": e.stage,
                "stageLabel": Stage(e.stage).label,
                "source": e.source,
                "sourceLabel": source_label(e.source),
                "reason": e.reason or None,
                "occurredAt": _iso(e.occurred_at),
                "receivedAt": _iso(e.received_at),
            }
            for e in events
        ],
    }
