"""Broker-routing JSON API for V3 (BR-7 / BR-9 / BR-10; EXSTNGIMPL-523/525/526).

Internal endpoints under /internal/routing/, called by V3's goodloan-api
server, never by a browser:

- ``X-GoodLoan-Service-Token`` must match ROUTING_ENGINE_SECRET (empty
  secret = every call refused), like the soft-pull refresh endpoint.
- ``X-GoodLoan-Acting-User`` names the person V3 is acting for (a username).
  Every response is scoped to that person's PlatformRole through
  sales_app/org_scope.py: admins see everything, Jason (broker owner) his
  company, George (AE) his assigned companies, a loan officer only their own
  rows and assignments, and never a score or a rank.

All routing math stays in Django (sales_app/routing/); V3 renders it.
Outreach is drafts, not sends: nothing here sends an email.
"""

import csv
import hmac
import io
import json
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import wraps

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt

from sales_app.models import (
    PRODUCT_LABELS,
    US_STATE_CODES,
    AEAssignment,
    BrokerRep,
    Campaign,
    CampaignTarget,
    OutreachAction,
    PlatformRole,
    ProductionProfile,
    RankFeedback,
)
from sales_app.org_scope import (
    can_see_scores,
    platform_role_for,
    visible_campaigns,
    visible_routing_rows,
)
from sales_app.routing import channel, fair_lending, feedback, lift, scoring
from sales_app.routing.licensing import target_states
from sales_app.routing.scoreboard import scoreboard


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def _service_token_matches(request, caller):
    """Constant-time check of the caller's service token; a blank secret denies."""
    expected = getattr(settings, f"{caller}_SECRET", "") or ""
    provided = request.META.get("HTTP_X_GOODLOAN_SERVICE_TOKEN", "")
    if not expected or not provided:
        return False
    return hmac.compare_digest(str(provided), str(expected))


def routing_endpoint(*methods):
    """Service-token auth, acting user, JSON body and error mapping."""

    def wrap(view):
        @csrf_exempt
        @wraps(view)
        def inner(request, *args, **kwargs):
            if request.method not in methods:
                return JsonResponse({"error": "Method not allowed"}, status=405)
            if not _service_token_matches(request, "ROUTING_ENGINE"):
                return JsonResponse({"error": "Forbidden"}, status=403)
            username = request.META.get("HTTP_X_GOODLOAN_ACTING_USER", "").strip()
            user = (
                get_user_model()
                .objects.filter(username=username, is_active=True)
                .first()
                if username
                else None
            )
            if user is None:
                return JsonResponse({"error": "Unknown acting user"}, status=403)
            body = {}
            if request.method in ("POST", "PATCH") and request.body:
                try:
                    body = json.loads(request.body)
                except json.JSONDecodeError:
                    return JsonResponse({"error": "Body is not JSON"}, status=400)
                if not isinstance(body, dict):
                    return JsonResponse(
                        {"error": "Body must be a JSON object"}, status=400
                    )
            try:
                return view(request, user, body, *args, **kwargs)
            except ApiError as exc:
                return JsonResponse({"error": exc.message}, status=exc.status)
            except (ValueError, scoring.WeightError) as exc:
                return JsonResponse({"error": str(exc)}, status=400)
            except PermissionError as exc:
                return JsonResponse({"error": str(exc) or "Forbidden"}, status=403)
            except fair_lending.RoutingBlocked as exc:
                return JsonResponse(
                    {"error": str(exc), "fair_lending": True}, status=409
                )

        return inner

    return wrap


# --- Helpers -------------------------------------------------------------------


def _require_manager(user):
    if not can_see_scores(user):
        raise ApiError(403, "Only admins, broker owners and AEs can do this.")


def _campaign_for(user, campaign_id):
    campaign = visible_campaigns(user, Campaign.objects.filter(pk=campaign_id)).first()
    if campaign is None:
        raise ApiError(404, "No such campaign.")
    return campaign


def _decimal(value, name):
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"{name} must be a number.") from exc


def _campaign_fields(body, partial=False):
    """Validated Campaign fields from a request body."""
    out = {}
    if "name" in body or not partial:
        name = str(body.get("name") or "").strip()
        if not name:
            raise ValueError("A campaign needs a name.")
        out["name"] = name[:200]
    if "product" in body or not partial:
        if body.get("product") not in PRODUCT_LABELS:
            raise ValueError("Unknown product.")
        out["product"] = body["product"]
    if "states" in body:
        states = sorted({str(s).strip().upper() for s in body.get("states") or []})
        bad = [s for s in states if s not in US_STATE_CODES]
        if bad:
            raise ValueError(f"Unknown state(s): {', '.join(bad)}.")
        out["states"] = states
    if "counties" in body:
        counties = []
        for item in body.get("counties") or []:
            state, sep, county = str(item).partition(":")
            if not sep or state.upper() not in US_STATE_CODES or not county.strip():
                raise ValueError(f'Counties look like "TX:Harris"; got {item!r}.')
            counties.append(f"{state.upper()}:{county.strip()}")
        out["counties"] = sorted(set(counties))
    for name in ("min_amount", "max_amount", "max_ltv", "goal_volume"):
        if name in body:
            out[name] = _decimal(body[name], name)
    for name in ("min_fico", "max_fico", "goal_units"):
        if name in body:
            value = body[name]
            out[name] = None if value in (None, "") else int(value)
    for name in ("start_date", "end_date"):
        if name in body or not partial:
            try:
                out[name] = date.fromisoformat(str(body.get(name)))
            except ValueError as exc:
                raise ValueError(f"{name} must be YYYY-MM-DD.") from exc
    if "weights" in body:
        scoring.normalize_weights(body["weights"] or {})  # validates
        out["weights"] = body["weights"] or {}
    if "status" in body:
        if body["status"] not in dict(Campaign.STATUS_CHOICES):
            raise ValueError("Unknown status.")
        out["status"] = body["status"]
    return out


def _company_for_new_campaign(user, body):
    # The PlatformRole decides; is_superuser grants nothing (Salvador,
    # 2026-10-23). An AE who is also a superuser is still held to their
    # assigned companies.
    role = platform_role_for(user)
    role_name = role.role if role else None
    if role_name == PlatformRole.BROKER_OWNER:
        return role.broker_company_id
    allowed = None
    if role_name == PlatformRole.AE:
        allowed = set(
            AEAssignment.objects.filter(account_executive__user_id=user.pk).values_list(
                "broker_company_id", flat=True
            )
        )
        if body.get("broker_company_id") is None and len(allowed) == 1:
            return next(iter(allowed))
    company_id = body.get("broker_company_id")
    if company_id is None:
        raise ValueError("broker_company_id is required.")
    if allowed is not None and int(company_id) not in allowed:
        raise ApiError(403, "You are not assigned to that broker company.")
    return int(company_id)


def _money(value):
    return None if value is None else str(value)


def campaign_json(campaign, user):
    data = {
        "id": campaign.pk,
        "name": campaign.name,
        "product": campaign.product,
        "product_label": PRODUCT_LABELS.get(campaign.product, campaign.product),
        "states": campaign.states,
        "counties": campaign.counties,
        "target_states": target_states(campaign),
        "start_date": campaign.start_date.isoformat(),
        "end_date": campaign.end_date.isoformat(),
        "status": campaign.status,
        "broker_company": (
            campaign.broker_company.name if campaign.broker_company_id else None
        ),
    }
    if not can_see_scores(user):
        return data  # a loan officer sees what they were routed, nothing more
    data.update(
        {
            "broker_company_id": campaign.broker_company_id,
            "ranking_unit": campaign.ranking_unit,
            "min_amount": _money(campaign.min_amount),
            "max_amount": _money(campaign.max_amount),
            "min_fico": campaign.min_fico,
            "max_fico": campaign.max_fico,
            "max_ltv": _money(campaign.max_ltv),
            "goal_volume": _money(campaign.goal_volume),
            "goal_units": campaign.goal_units,
            "weights": scoring.normalize_weights(campaign.weights),
            "measurement_mode": campaign.measurement_mode or None,
            "assigned_count": campaign.targets.filter(
                group=CampaignTarget.TARGETED
            ).count(),
            "created_by": campaign.created_by_username,
            "fair_lending": {
                "flagged": campaign.fair_lending_flagged,
                "findings": campaign.fair_lending_findings,
                "reason": campaign.fair_lending_reason or None,
                "approved_by": campaign.fair_lending_approved_by_username or None,
                "approved_at": (
                    campaign.fair_lending_approved_at.isoformat()
                    if campaign.fair_lending_approved_at
                    else None
                ),
                "routable": not (
                    campaign.fair_lending_flagged and not campaign.fair_lending_reason
                ),
            },
        }
    )
    return data


def _refresh(campaign):
    """Re-check fair lending and re-score after the targeting changed."""
    fair_lending.check_campaign(campaign)
    scoring.score_campaign(campaign)


def _log(campaign, rep_ids, action, user, detail=None):
    OutreachAction.objects.bulk_create(
        [
            OutreachAction(
                campaign=campaign,
                broker_rep_id=rep_id,
                action=action,
                actor_user_id=user.pk,
                actor_username=user.get_username(),
                detail=detail or {},
            )
            for rep_id in rep_ids
        ]
    )


def _selected(campaign, body):
    """rep_ids from the body, else the campaign's assigned (targeted) LOs."""
    ids = body.get("rep_ids")
    if ids:
        return [int(i) for i in ids]
    return list(
        campaign.targets.filter(group=CampaignTarget.TARGETED).values_list(
            "broker_rep_id", flat=True
        )
    )


# --- Campaigns (BR-7) ----------------------------------------------------------


@routing_endpoint("GET", "POST")
def campaigns(request, user, body):
    if request.method == "GET":
        qs = visible_campaigns(user, Campaign.objects.select_related("broker_company"))
        return JsonResponse({"results": [campaign_json(c, user) for c in qs]})
    _require_manager(user)
    fields = _campaign_fields(body)
    if fields["end_date"] < fields["start_date"]:
        raise ValueError("end_date is before start_date.")
    with transaction.atomic():
        campaign = Campaign.objects.create(
            broker_company_id=_company_for_new_campaign(user, body),
            created_by_user_id=user.pk,
            created_by_username=user.get_username(),
            **fields,
        )
        _refresh(campaign)
    return JsonResponse(campaign_json(campaign, user), status=201)


@routing_endpoint("GET", "PATCH")
def campaign_detail(request, user, body, campaign_id):
    campaign = _campaign_for(user, campaign_id)
    if request.method == "PATCH":
        _require_manager(user)
        fields = _campaign_fields(body, partial=True)
        for name, value in fields.items():
            setattr(campaign, name, value)
        if campaign.end_date < campaign.start_date:
            raise ValueError("end_date is before start_date.")
        with transaction.atomic():
            campaign.save()
            if set(fields) & {"product", "states", "counties"}:
                _refresh(campaign)
            if fields.get("status") == "active":
                lift.draw_holdout(campaign)
        campaign.refresh_from_db()
    return JsonResponse(campaign_json(campaign, user))


@routing_endpoint("GET")
def campaign_ranking(request, user, body, campaign_id):
    """Ranked LOs. ``?weights={...}`` re-ranks live from stored scores (sliders)."""
    campaign = _campaign_for(user, campaign_id)
    _require_manager(user)
    weights = campaign.weights
    if request.GET.get("weights"):
        try:
            weights = json.loads(request.GET["weights"])
        except json.JSONDecodeError as exc:
            raise ValueError("weights must be JSON.") from exc
    ranking = scoring.rank(campaign, weights)
    groups = dict(
        campaign.targets.exclude(broker_rep=None).values_list("broker_rep_id", "group")
    )
    reps = {
        r.pk: r
        for r in BrokerRep.objects.filter(pk__in=[row.rep_id for row in ranking.ranked])
    }
    rows = []
    for row in ranking.ranked:
        rows.append(
            {
                "rep_id": row.rep_id,
                "name": row.name,
                "nmls_id": row.nmls_id,
                "rank": row.rank,
                "fit_score": row.fit_score,
                "building": row.building,
                "reasons": row.reasons,
                "dimensions": row.dimensions,
                "channel_type": row.channel_type,
                "channel_source": reps[row.rep_id].channel_source or None,
                "channel_confidence": _money(reps[row.rep_id].channel_confidence),
                "last_funded_on": row.last_funded_on,
                "licensed_states": row.licensed_states,
                "group": groups.get(row.rep_id),
            }
        )
    return JsonResponse(
        {
            "campaign": campaign_json(campaign, user),
            "weights": ranking.weights,
            "default_weights": scoring.normalize_weights(None),
            "rows": rows,
            "excluded": ranking.excluded,
        }
    )


@routing_endpoint("GET")
def rep_profile(request, user, body, rep_id):
    """BR-3 profile page data. A loan officer may open only their own."""
    profiles = visible_routing_rows(
        user, ProductionProfile.objects.filter(broker_rep_id=rep_id)
    )
    rep = visible_routing_rows(
        user, BrokerRep.objects.filter(pk=rep_id), rep_field="pk"
    ).first()
    if rep is None:
        raise ApiError(404, "No such loan officer.")
    return JsonResponse(
        {
            "rep_id": rep.pk,
            "name": rep.display_name,
            "nmls_id": rep.nmls_id,
            "licensed_states": rep.licensed_states,
            "channel_type": rep.channel_type,
            "channel_source": rep.channel_source or None,
            "channel_confidence": _money(rep.channel_confidence),
            "profiles": {
                p.product: {"as_of": p.as_of.isoformat(), "metrics": p.metrics}
                for p in profiles
            },
        }
    )


@routing_endpoint("POST")
def rep_channel(request, user, body, rep_id):
    """BR-6 override by a manager who can see the loan officer."""
    _require_manager(user)
    rep = visible_routing_rows(
        user, BrokerRep.objects.filter(pk=rep_id), rep_field="pk"
    ).first()
    if rep is None:
        raise ApiError(404, "No such loan officer.")
    channel.override_label(rep, body.get("channel_type"), user, body.get("note", ""))
    rep.refresh_from_db()
    return JsonResponse(
        {
            "rep_id": rep.pk,
            "channel_type": rep.channel_type,
            "channel_source": rep.channel_source,
            "channel_confidence": _money(rep.channel_confidence),
        }
    )


@routing_endpoint("POST")
def campaign_sign_off(request, user, body, campaign_id):
    """BR-11: the broker owner or an admin records the business reason."""
    campaign = _campaign_for(user, campaign_id)
    fair_lending.record_business_reason(campaign, user, body.get("reason"))
    return JsonResponse(campaign_json(campaign, user))


@routing_endpoint("POST")
def campaign_feedback(request, user, body, campaign_id):
    """BR-12: "rank wrong" mark, or a rank / assignment override (kind "override")."""
    campaign = _campaign_for(user, campaign_id)
    _require_manager(user)
    kind = body.get("kind") or RankFeedback.RANK_WRONG
    if kind not in dict(RankFeedback.KIND_CHOICES):
        raise ValueError("Unknown kind.")
    rep_id = int(body.get("rep_id") or 0)
    if not campaign.scores.filter(broker_rep_id=rep_id).exists():
        raise ValueError("That loan officer isn't in this campaign's ranking.")
    with transaction.atomic():
        mark = feedback.record_mark(
            campaign, rep_id, user, body.get("reason"), body.get("text", ""), kind=kind
        )
        if kind == RankFeedback.OVERRIDE:
            _log(
                campaign,
                [rep_id],
                OutreachAction.OVERRIDE,
                user,
                {"reason": mark.reason, "text": mark.text},
            )
    return JsonResponse(
        {"id": mark.pk, "kind": mark.kind, "reason": mark.reason}, status=201
    )


# --- Routing actions (BR-9) ----------------------------------------------------


@routing_endpoint("POST")
def campaign_assign(request, user, body, campaign_id):
    """Assign selected LOs (rep_ids) or the top N proven LOs to the campaign."""
    campaign = _campaign_for(user, campaign_id)
    _require_manager(user)
    fair_lending.assert_routable(campaign)
    lift.draw_holdout(campaign)  # fixes the measurement mode before the first routing
    ranking = scoring.rank(campaign)
    holdout = set(
        campaign.targets.filter(group=CampaignTarget.HOLDOUT).values_list(
            "broker_rep_id", flat=True
        )
    )
    eligible = [r.rep_id for r in ranking.ranked]
    if body.get("top_n"):
        n = int(body["top_n"])
        if n < 1:
            raise ValueError("top_n must be at least 1.")
        chosen = [
            r.rep_id
            for r in ranking.ranked
            if not r.building and r.rep_id not in holdout
        ][:n]
    else:
        chosen = [int(i) for i in body.get("rep_ids") or []]
        if not chosen:
            raise ValueError("Pick loan officers (rep_ids) or a top_n.")
        not_eligible = [i for i in chosen if i not in eligible]
        if not_eligible:
            raise ValueError(f"Not eligible for this campaign: {not_eligible}.")
        held = [i for i in chosen if i in holdout]
        if held:
            raise ValueError(f"Held out for measurement, can't be assigned: {held}.")
    with transaction.atomic():
        for rep_id in chosen:
            CampaignTarget.objects.update_or_create(
                campaign=campaign,
                broker_rep_id=rep_id,
                defaults={
                    "group": CampaignTarget.TARGETED,
                    "assigned_by_user_id": user.pk,
                    "assigned_by_username": user.get_username(),
                },
            )
        _log(campaign, chosen, OutreachAction.ASSIGN, user)
        if campaign.status == "draft":
            campaign.status = "active"
            campaign.save(update_fields=["status"])
    return JsonResponse({"assigned": chosen, "campaign": campaign_json(campaign, user)})


@routing_endpoint("POST")
def campaign_export(request, user, body, campaign_id):
    """CSV of the selected (default: assigned) LOs for the lender's or broker's CRM."""
    campaign = _campaign_for(user, campaign_id)
    _require_manager(user)
    ids = _selected(campaign, body)
    rows = {r.rep_id: r for r in scoring.rank(campaign).ranked}
    reps = {r.pk: r for r in BrokerRep.objects.filter(pk__in=ids)}
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        [
            "loan_officer",
            "nmls_id",
            "licensed_states",
            "campaign",
            "product",
            "states",
            "rank",
            "fit_score",
            "reason_1",
        ]
    )
    for rep_id in ids:
        rep, row = reps.get(rep_id), rows.get(rep_id)
        if rep is None:
            continue
        writer.writerow(
            [
                rep.display_name,
                rep.nmls_id,
                " ".join(rep.licensed_states),
                campaign.name,
                PRODUCT_LABELS.get(campaign.product),
                " ".join(target_states(campaign)),
                row.rank if row and row.rank else "",
                row.fit_score if row else "",
                row.reasons[0] if row and row.reasons else "",
            ]
        )
    exported = [i for i in ids if i in reps]
    _log(campaign, exported, OutreachAction.EXPORT, user)
    return JsonResponse(
        {
            "filename": f"campaign-{campaign.pk}-loan-officers.csv",
            "csv": buf.getvalue(),
            "count": len(exported),
        }
    )


def draft_for(campaign, rep):
    """Editable outreach text the AE copies into their own email. Never sent."""
    product = PRODUCT_LABELS.get(campaign.product, campaign.product)
    area = (
        ", ".join(c.split(":", 1)[1] for c in campaign.counties)
        or "/".join(target_states(campaign))
        or "your licensed states"
    )
    first = (rep.full_name or rep.username).split()[0]
    lender = f"{campaign.lender.name}'s" if campaign.lender_id else "our"
    subject = f"{product} push in {area} through {campaign.end_date:%b %d}"
    body = (
        f"Hi {first},\n\n"
        f"We're focusing on {product} loans in {area} from "
        f"{campaign.start_date:%b %d} to {campaign.end_date:%b %d, %Y}, and your "
        f"track record makes you a strong fit.\n\n"
        f"Program summary: {product}"
        + (
            f", loan amounts {campaign.min_amount:,.0f} to {campaign.max_amount:,.0f}"
            if campaign.min_amount and campaign.max_amount
            else ""
        )
        + (f", FICO {campaign.min_fico}+" if campaign.min_fico else "")
        + ".\n"
        f"Rate-sheet note: {lender} current {product} rate sheet is attached; "
        "pricing is as of the sheet's date and can change daily.\n\n"
        "Reply with the files you're working on and I'll help you get them moving.\n"
    )
    return subject, body


@routing_endpoint("POST")
def campaign_drafts(request, user, body, campaign_id):
    """Drafts, not sends: returns editable text per LO and logs a draft action."""
    campaign = _campaign_for(user, campaign_id)
    _require_manager(user)
    ids = _selected(campaign, body)
    drafts = []
    for rep in BrokerRep.objects.filter(pk__in=ids).order_by("full_name", "username"):
        subject, text = draft_for(campaign, rep)
        drafts.append(
            {
                "rep_id": rep.pk,
                "name": rep.display_name,
                "subject": subject,
                "body": text,
            }
        )
    _log(campaign, [d["rep_id"] for d in drafts], OutreachAction.DRAFT, user)
    return JsonResponse({"drafts": drafts})


@routing_endpoint("GET")
def campaign_actions(request, user, body, campaign_id):
    """Who did what, when, for which LO."""
    campaign = _campaign_for(user, campaign_id)
    _require_manager(user)
    actions = campaign.actions.select_related("broker_rep").order_by(
        "-created_at", "-pk"
    )
    return JsonResponse(
        {
            "results": [
                {
                    "id": a.pk,
                    "action": a.action,
                    "action_label": a.get_action_display(),
                    "rep_id": a.broker_rep_id,
                    "rep_name": a.broker_rep.display_name if a.broker_rep_id else None,
                    "actor": a.actor_username,
                    "at": a.created_at.isoformat(),
                    "detail": a.detail,
                }
                for a in actions
            ]
        }
    )


@routing_endpoint("GET")
def my_assignments(request, user, body):
    """A loan officer's routed campaigns, with no score or rank."""
    rep = BrokerRep.objects.filter(user_id=user.pk, active=True).first()
    if rep is None:
        return JsonResponse({"results": []})
    qs = Campaign.objects.filter(
        targets__broker_rep=rep, targets__group=CampaignTarget.TARGETED
    ).distinct()
    results = []
    for c in qs:
        data = campaign_json(c, None)  # never the manager fields
        target = c.targets.get(broker_rep=rep)
        data["assigned_at"] = target.created_at.isoformat()
        data["assigned_by"] = target.assigned_by_username or None
        results.append(data)
    return JsonResponse({"results": results})


# --- Scoreboard (BR-10) and lift (BR-8) ----------------------------------------


@routing_endpoint("GET")
def campaign_scoreboard(request, user, body, campaign_id):
    campaign = _campaign_for(user, campaign_id)
    _require_manager(user)
    return JsonResponse(scoreboard(campaign))


# --- Weight review (BR-12, admin) ----------------------------------------------


@routing_endpoint("GET")
def weight_review(request, user, body):
    if not feedback.is_admin(user):
        raise ApiError(403, "Admins only.")
    try:
        start = date.fromisoformat(request.GET.get("start", ""))
        end = date.fromisoformat(request.GET.get("end", ""))
    except ValueError as exc:
        raise ValueError("start and end must be YYYY-MM-DD.") from exc
    return JsonResponse(feedback.weight_review(start, end))


@routing_endpoint("POST")
def apply_weights(request, user, body):
    change = feedback.apply_weights(
        user, body.get("weights") or {}, body.get("note", "")
    )
    return JsonResponse(
        {
            "weights": change.new_weights,
            "applied_by": change.applied_by_username,
            "applied_at": change.applied_at.isoformat(),
        },
        status=201,
    )
