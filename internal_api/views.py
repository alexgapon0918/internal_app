"""The internal API's views. Auth and scoping: auth.py, scoping.py."""

import json
import logging
import time

from django.http import Http404, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from sales_app.client_types import is_dscr_level
from sales_app.completeness.selection import latest_financial_status
from sales_app.models import PortalSetting, Users

from . import auth, god_view, openapi, scoping
from .calculated import calculated_for
from .clients import PatchRejected, apply_patch
from .dscr import dscr_for
from .pricing import PricingInputError, price
from .serializers import client_rows, households_for

logger = logging.getLogger(__name__)

MAX_IDS = 500
NO_SUCH_CLIENT = {"error": "No such client"}


def _json_body(request):
    try:
        return json.loads(request.body or b"{}"), None
    except (ValueError, UnicodeDecodeError):
        return None, JsonResponse({"error": "The body must be JSON."}, status=400)


def _rep_json(rep):
    return {
        "id": rep.pk,
        "username": rep.get_username(),
        "email": rep.email or None,
        "firstName": rep.first_name or None,
        "lastName": rep.last_name or None,
        "isStaff": rep.is_staff,
        "isSuperuser": rep.is_superuser,
    }


def _token_response(rep, signed_in=None):
    token, expires_at = auth.issue_rep_token(rep, signed_in)
    return JsonResponse(
        {
            "token": token,
            "tokenType": "Bearer",
            "expiresAt": expires_at,
            "expiresIn": max(0, expires_at - int(time.time())),
            "rep": _rep_json(rep),
        }
    )


@csrf_exempt
@require_POST
def token(request):
    """Password + authenticator code -> a short-lived rep token."""
    body, error = _json_body(request)
    if error:
        return error
    identifier = str(body.get("username") or body.get("email") or "")
    password = body.get("password") or ""
    otp = body.get("otp") or ""
    if not identifier or not password or not otp:
        return JsonResponse(
            {"error": "username (or email), password and otp are required."}, status=400
        )
    username = auth.resolve_username(identifier)
    if auth.sign_in_locked(request, username):
        return JsonResponse(
            {"error": "Too many failed sign-ins. Try again in 15 minutes."}, status=429
        )
    rep = auth.check_credentials(request, username, password)
    if rep is None:
        auth.record_failed_sign_in(request, username)
        return JsonResponse({"error": "Wrong username, password or code."}, status=401)
    if not auth.has_confirmed_totp(rep):
        return JsonResponse(
            {
                "error": "Set up two-factor sign-in on the portal first.",
                "code": "totp_not_set_up",
            },
            status=403,
        )
    if not auth.verify_totp(rep, otp):
        auth.record_failed_sign_in(request, username)
        return JsonResponse({"error": "Wrong username, password or code."}, status=401)
    auth.clear_failed_sign_ins(request, username)
    return _token_response(rep)


@csrf_exempt
@require_POST
def token_refresh(request):
    """A fresh token for a valid one, never past the session's 12-hour cap."""
    bearer = auth._bearer(request)
    if bearer is None:
        return JsonResponse({"error": "Forbidden"}, status=403)
    try:
        rep, signed_in = auth.rep_from_token(bearer)
    except auth.TokenRejected as e:
        return JsonResponse({"error": str(e), "code": "token_invalid"}, status=401)
    return _token_response(rep, signed_in)


@auth.internal_endpoint(methods=["GET"], service=False)
def me(request, principal):
    return JsonResponse(_rep_json(principal.rep))


def _parse_ids(raw):
    ids = []
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        if not part.isdigit():
            raise ValueError(part)
        ids.append(int(part))
    return ids


@auth.internal_endpoint(methods=["GET"])
def client_list(request, principal):
    try:
        ids = _parse_ids(request.GET.get("ids"))
    except ValueError as e:
        return JsonResponse({"error": f"ids must be whole numbers: {e}"}, status=400)
    if not ids:
        return JsonResponse({"error": "ids is required"}, status=400)
    if len(ids) > MAX_IDS:
        return JsonResponse({"error": f"At most {MAX_IDS} ids per call."}, status=400)
    visible = scoping.visible_user_ids(principal, ids)
    users = {
        u.user_id: u
        for u in Users.objects.filter(user_id__in=visible).prefetch_related(
            "financialstatus_set"
        )
    }
    households = households_for(list(users))
    return JsonResponse(
        {
            "results": [
                client_rows(users[i], households.get(i))
                for i in dict.fromkeys(ids)
                if i in users
            ]
        }
    )


def _client(principal, user_id):
    if not scoping.can_see(principal, user_id):
        return None
    return (
        Users.objects.filter(pk=user_id).prefetch_related("financialstatus_set").first()
    )


@auth.internal_endpoint(methods=["GET", "PATCH"])
def client_detail(request, principal, user_id):
    if request.method == "PATCH" and principal.is_service:
        return JsonResponse(
            {
                "error": "This needs a rep's sign-in; the service token is read-only.",
                "code": "rep_required",
            },
            status=403,
        )
    user = _client(principal, user_id)
    if user is None:
        return JsonResponse(NO_SUCH_CLIENT, status=404)
    if request.method == "PATCH":
        body, error = _json_body(request)
        if error:
            return error
        try:
            apply_patch(user_id, body, principal)
        except PatchRejected as e:
            return JsonResponse({"error": str(e), "field": e.field}, status=400)
        user = _client(principal, user_id)
    return JsonResponse(client_rows(user, households_for([user_id]).get(user_id)))


@auth.internal_endpoint(methods=["GET"])
def client_calculated(request, principal, user_id):
    if not scoping.can_see(principal, user_id):
        return JsonResponse(NO_SUCH_CLIENT, status=404)
    try:
        return JsonResponse(calculated_for(user_id))
    except Http404:
        return JsonResponse(NO_SUCH_CLIENT, status=404)
    except Exception:
        # The client page shows its error page for the same file; the app
        # gets the same answer as JSON rather than Django's HTML 500.
        logger.exception("internal_api: the engine failed for user_id=%s", user_id)
        return JsonResponse(
            {
                "error": "The engine could not calculate this client's figures. It has been logged.",
                "code": "engine_error",
            },
            status=500,
        )


@auth.internal_endpoint(methods=["GET"])
def client_dscr(request, principal, user_id):
    """The borrower DSCR dashboard's figures (EXSTNGIMPL-399), see dscr.py.

    Switched off, it answers {"enabled": false} before looking the client up,
    so the borrower's page falls back to the standard view and the answer
    says nothing about whether the client exists.
    """
    if not scoping.can_see(principal, user_id):
        return JsonResponse(NO_SUCH_CLIENT, status=404)
    if not PortalSetting.is_on(PortalSetting.BORROWER_DSCR_DASHBOARD):
        return JsonResponse({"enabled": False})
    user = _client(principal, user_id)
    if user is None:
        return JsonResponse(NO_SUCH_CLIENT, status=404)
    financial_status = latest_financial_status(user)
    if not is_dscr_level(financial_status.level if financial_status else None):
        return JsonResponse(
            {"error": "Not a DSCR client.", "code": "not_dscr"}, status=403
        )
    try:
        return JsonResponse(dscr_for(user_id))
    except Exception:
        logger.exception("internal_api: DSCR figures failed for user_id=%s", user_id)
        return JsonResponse(
            {
                "error": "The engine could not calculate this client's figures. It has been logged.",
                "code": "engine_error",
            },
            status=500,
        )


@auth.internal_endpoint(methods=["POST"])
def pricing_rate(request, principal):
    body, error = _json_body(request)
    if error:
        return error
    user_id = body.get("portalUserId")
    if isinstance(user_id, bool) or not isinstance(user_id, int):
        return JsonResponse(
            {"error": "portalUserId must be a whole number."}, status=400
        )
    user = _client(principal, user_id)
    if user is None:
        return JsonResponse(NO_SUCH_CLIENT, status=404)
    try:
        return JsonResponse(price(user, body))
    except PricingInputError as e:
        return JsonResponse({"error": str(e)}, status=400)


@auth.internal_endpoint(methods=["GET"], service=False)
def pipeline(request, principal):
    """GV-08/10/11: stage columns for the signed-in user's scope."""
    try:
        filters = god_view.parse_filters(request.GET)
    except god_view.FilterError as e:
        return JsonResponse({"error": str(e)}, status=400)
    god_view.audit(request, principal)
    return JsonResponse(god_view.pipeline(principal.rep, filters))


@auth.internal_endpoint(methods=["GET"], service=False)
def opportunity_timeline(request, principal, opportunity_id):
    """GV-09: one prospect's stage events, if the user may see it by name."""
    god_view.audit(request, principal)
    body = god_view.timeline(principal.rep, opportunity_id)
    if body is None:
        return JsonResponse({"error": "No such prospect"}, status=404)
    return JsonResponse(body)


@require_GET
def schema(request):
    """The OpenAPI document. Public: it names routes and shapes, no data."""
    return JsonResponse(openapi.document())
