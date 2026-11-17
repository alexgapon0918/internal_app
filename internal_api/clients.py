"""PATCH /internal/clients/<id>/: the app's edits to a client's rows.

Only the columns the body names are written, with the portal's own rules:

- ``user`` columns go through apply_soft_pull_user_details, the writer the
  soft-pull and Household cards use. Same validation (FICO 300-850, a real
  email and phone, a 5-digit ZIP, a US state), and the same duplicate-client
  checks the Edit page runs. middle_name and do_not_call, which that writer
  does not cover, are checked here.
- ``financialStatus`` columns go to the newest row (latest_financial_status),
  the row the client page shows, with Edit Profile's rules: a rate within the
  portal's bounds, a typed home value outranking the AVM
  (home_market_value_source = manual), and a title-filled value losing its
  "public record" mark once the rep changes it.
- Every change is a ClientFieldEdit row with screen "goodloan_app" and the
  rep's username, like the soft-pull panel's edits.

The whole PATCH is one transaction: a rejected column writes nothing.
"""

import datetime
from decimal import Decimal, InvalidOperation

from django.db import transaction

from sales_app.completeness import autofill as title_autofill
from sales_app.completeness.selection import latest_financial_status
from sales_app.completeness.status import RATE_MAX, RATE_MIN
from sales_app.models import FinancialStatus, Users
from sales_app.services import LEVEL_MAPPING, MANUAL_SOURCE
from sales_app.views import _record_field_edits, apply_soft_pull_user_details

from .serializers import FINANCIAL_STATUS_COLUMNS, USER_COLUMNS

EDIT_SCREEN = "goodloan_app"

WRITABLE_USER_COLUMNS = frozenset(USER_COLUMNS) - {"user_id"}
WRITABLE_FINANCIAL_COLUMNS = frozenset(FINANCIAL_STATUS_COLUMNS) - {"user_id"}

_MONEY_COLUMNS = (
    "home_market_value",
    "property_taxes",
    "purchase_price",
    "mortgage_overall_balance",
)
_MIDDLE_NAME_MAX = Users._meta.get_field("middle_name").max_length


class PatchRejected(ValueError):
    """A body this endpoint will not write. ``field`` is e.g. "user.fico"."""

    def __init__(self, field, message):
        super().__init__(message)
        self.field = field


def unknown_columns(body):
    """'part.column' for every key the body may not write, in order."""
    unknown = []
    for key in body:
        if key not in ("user", "financialStatus"):
            unknown.append(key)
    for part, allowed in (
        ("user", WRITABLE_USER_COLUMNS),
        ("financialStatus", WRITABLE_FINANCIAL_COLUMNS),
    ):
        unknown += [f"{part}.{k}" for k in (body.get(part) or {}) if k not in allowed]
    return unknown


def _birth_date_for_panel(value):
    """What the app sends (YYYY-MM-DD, YYYY-MM, YYYYMM or MM/YYYY) -> MM/YYYY."""
    text = "" if value is None else str(value).strip()
    for fmt in ("%Y-%m-%d", "%Y-%m", "%Y%m", "%m/%Y"):
        try:
            return datetime.datetime.strptime(text, fmt).strftime("%m/%Y")
        except ValueError:
            continue
    return text  # the panel's cleaner rejects it with its own message


def _panel_payload(user_changes):
    payload = {}
    for column, value in user_changes.items():
        if column in ("middle_name", "do_not_call"):
            continue
        if column == "birth_date":
            value = _birth_date_for_panel(value)
        payload[column] = "" if value is None else str(value)
    return payload


def _clean_money(column, value):
    if value is None or value == "":
        raise PatchRejected(
            f"financialStatus.{column}",
            f"{column} cannot be cleared from the app, as on the Edit page.",
        )
    if isinstance(value, bool):
        raise PatchRejected(f"financialStatus.{column}", f"{column} must be a number.")
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        raise PatchRejected(f"financialStatus.{column}", f"{column} must be a number.")
    if not amount.is_finite() or amount < 0:
        raise PatchRejected(
            f"financialStatus.{column}", f"{column} must be zero or more."
        )
    return amount


def _clean_financial(column, value):
    field = f"financialStatus.{column}"
    if column in _MONEY_COLUMNS:
        return _clean_money(column, value)
    if column == "mortgage_current_rate":
        rate = _clean_money(column, value)
        if not (RATE_MIN <= rate <= RATE_MAX):
            raise PatchRejected(
                field,
                f"Mortgage rate must be between {RATE_MIN}% and {RATE_MAX}%, "
                "as a percent (5.75 for 5.75%).",
            )
        return rate
    if column == "level":
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or value not in LEVEL_MAPPING
        ):
            raise PatchRejected(field, f"level must be one of {sorted(LEVEL_MAPPING)}.")
        return value
    if column == "purchase_date":
        text = "" if value is None else str(value).strip()
        for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
            try:
                # Stored DD/MM/YYYY, the form Edit Profile writes and the
                # client page reads.
                return datetime.datetime.strptime(text, fmt).strftime("%d/%m/%Y")
            except ValueError:
                continue
        raise PatchRejected(field, "purchase_date must be a date, YYYY-MM-DD.")
    if column == "lender":
        text = "" if value is None else str(value).strip()
        if not text:
            raise PatchRejected(
                field, "lender cannot be cleared from the app, as on the Edit page."
            )
        return text
    raise PatchRejected(field, f"{column} cannot be edited here.")


def _apply_user_columns(user_id, user_changes):
    """Write the user columns; return the edits for ClientFieldEdit."""
    ok, message, field, edits = apply_soft_pull_user_details(
        user_id, _panel_payload(user_changes)
    )
    if not ok:
        raise PatchRejected(f"user.{field}" if field else "user", message)

    extra = {}
    if "middle_name" in user_changes:
        value = user_changes["middle_name"]
        text = "" if value is None else str(value).strip()
        if len(text) > _MIDDLE_NAME_MAX:
            raise PatchRejected(
                "user.middle_name",
                f"Middle name must be {_MIDDLE_NAME_MAX} characters or fewer.",
            )
        extra["middle_name"] = text or None
    if "do_not_call" in user_changes:
        if not isinstance(user_changes["do_not_call"], bool):
            raise PatchRejected(
                "user.do_not_call", "do_not_call must be true or false."
            )
        extra["do_not_call"] = user_changes["do_not_call"]
    if extra:
        user = Users.objects.get(pk=user_id)
        changed = [c for c, v in extra.items() if getattr(user, c) != v]
        for column in changed:
            edits.append(
                {
                    "field_key": column,
                    "old": getattr(user, column),
                    "new": extra[column],
                }
            )
            setattr(user, column, extra[column])
        if changed:
            user.save(update_fields=changed)
    return edits


def _apply_financial_columns(user_id, changes):
    user = Users.objects.prefetch_related("financialstatus_set").get(pk=user_id)
    financial_status = latest_financial_status(user)
    if financial_status is None:
        raise PatchRejected(
            "financialStatus", "This client has no financial record to change."
        )
    cleaned = {
        column: _clean_financial(column, value) for column, value in changes.items()
    }

    before = title_autofill.snapshot(financial_status)
    edits, changed = [], []
    for column, value in cleaned.items():
        old = getattr(financial_status, column)
        if old == value:
            continue
        edits.append(
            {
                "field_key": column,
                "old": old,
                "new": value,
                "financial_status_id": financial_status.pk,
            }
        )
        setattr(financial_status, column, value)
        changed.append(column)
    if not changed:
        return []
    if "home_market_value" in changed:
        # A value a person typed beats the Pre-Fi AVM (save_user_edit_view).
        financial_status.home_market_value_source = MANUAL_SOURCE
        changed.append("home_market_value_source")
    financial_status.save(update_fields=changed)
    title_autofill.forget_changed(user, financial_status, before)
    return edits


def apply_patch(user_id, body, principal):
    """Write the body's columns; raise PatchRejected if any is refused."""
    if not isinstance(body, dict) or not all(
        isinstance(body.get(part, {}), dict) for part in ("user", "financialStatus")
    ):
        raise PatchRejected(
            "", 'The body must be {"user": {...}, "financialStatus": {...}}.'
        )
    unknown = unknown_columns(body)
    if unknown:
        raise PatchRejected(
            unknown[0], f"Unknown or read-only columns: {', '.join(unknown)}"
        )

    with transaction.atomic(using=FinancialStatus.objects.db):
        edits = []
        if body.get("user"):
            edits += _apply_user_columns(user_id, body["user"])
        if body.get("financialStatus"):
            edits += _apply_financial_columns(user_id, body["financialStatus"])
        _record_field_edits(user_id, edits, principal.label, screen=EDIT_SCREEN)
    return edits
