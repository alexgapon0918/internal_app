"""Stage-event intake endpoints (GV-04, GV-05, GV-06). POST JSON, csrf_exempt.

* dashboard-opened/ and application-submitted/ are service calls: header
  X-GoodLoan-Stage-Token must equal STAGE_EVENT_SECRET (unset refuses).
* cam-opened/ is called by the borrower's browser, so the signed link token
  in the body is its only credential.

400 bad body, 403 bad token, 404 no such row or opportunity, otherwise 200
{"created": bool, "outcome": ...}; a replay is 200 with created false.
"""

import hmac
import json

from decouple import config
from django.http import JsonResponse
from django.utils.dateparse import parse_datetime
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from pipeline_core import capture

_STATUS = {capture.NOT_FOUND: 404, capture.BAD_TOKEN: 403}


def _stage_token_ok(request):
    expected = config("STAGE_EVENT_SECRET", default="")
    provided = request.headers.get("X-GoodLoan-Stage-Token", "")
    if not expected or not provided:
        return False
    return hmac.compare_digest(provided.encode(), expected.encode())


def _body(request):
    try:
        body = json.loads(request.body or b"")
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def _respond(result, **extra):
    return JsonResponse(
        {"created": result.created, "outcome": result.outcome, **extra},
        status=_STATUS.get(result.outcome, 200),
    )


def _bad(message):
    return JsonResponse({"error": message}, status=400)


@csrf_exempt
@require_POST
def dashboard_opened(request):
    if not _stage_token_ok(request):
        return JsonResponse({"error": "Forbidden"}, status=403)
    row_id = (_body(request) or {}).get("dashboardAccessLogId")
    if type(row_id) is not int or row_id < 1:
        return _bad("dashboardAccessLogId must be a positive integer.")
    return _respond(capture.dashboard_opened(row_id))


@csrf_exempt
@require_POST
def cam_opened(request):
    token = (_body(request) or {}).get("token")
    if not isinstance(token, str) or not token:
        return _bad("token is required.")
    result = capture.cam_opened(token)
    if result.opportunity is None:
        return _respond(result)
    return _respond(result, goodloanFileId=str(result.opportunity.public_id))


@csrf_exempt
@require_POST
def application_submitted(request):
    if not _stage_token_ok(request):
        return JsonResponse({"error": "Forbidden"}, status=403)
    body = _body(request)
    if body is None:
        return _bad("Body must be a JSON object.")
    try:
        occurred_at = parse_datetime(str(body.get("occurredAt") or ""))
        if occurred_at is None:
            raise ValueError("occurredAt must be an ISO 8601 date-time")
        result = capture.application_submitted(
            body.get("goodloanFileId"), body.get("ariveReference"), occurred_at
        )
    except ValueError as exc:
        return _bad(str(exc))
    return _respond(result)
