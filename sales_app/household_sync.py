"""The Household is the dominant profile (2026-10-21).

Once two client files are linked into a Household, the household is the main
profile. Its SHARED fields belong to the household and are kept equal on both
members' files. Per-person fields (login, name, birth date, phone, email,
DNC, consent, soft pull, FICO, tradelines, income, and the Spouse Name field
``wife_husband_names``) are never copied.

Two writers share that job, ONE per field (reconciled with main, 2026-10-24):

* ``sales_app.household_property`` owns the house figures and loan terms
  (its SHARED_FIELDS: home value, purchase, taxes, insurance, lender, original
  loan, rates and terms). It aligns them at link and writes them through on
  the Edit page, the soft pull save and the household page's property card.
* This module owns everything else that is shared: the address, the loan
  program and quote fields (``level`` ...), ``campaign``, the base rate, the
  owner, title-check answers and favorites.
* Balances, payments and ``mortgage_secondary_number`` are NEVER copied
  between the two files (Salvador, 2026-10-22): each file is its own bureau
  pull, and a copied second-lien count made the other file's second mortgage
  disappear. The household's debt totals are computed into
  ``household_profiles`` instead.

This module's entry points:

* ``seed_household`` -- at link time, for this module's fields. The
  primary's (Borrower's) values win; the spouse's value fills a field only
  when the primary's is empty.
* ``write_through`` -- after a rep saves a shared field on either member's
  file, the same value lands on the other member's file.
* ``shared_snapshot`` + ``sync_after_save`` -- the convenience pair a save
  path uses: snapshot before writing, then sync whatever actually changed.
* ``recompute_household_profile`` -- the household's own figures in
  ``household_profiles``, which the client Dashboard Lambda overlays so both
  spouses see the household's numbers. Deleted on unlink.
* ``effective_financial_values`` / ``calculation_inputs`` -- the portal's own
  savings figures for a household member come from that same row, so the
  portal and the Dashboard agree.

Safety rules carried over from the July 2026 household spec and the incidents
since (see docs/superpowers/specs/2026-10-21-household-dominant-profile-design.md):

* Writes go through ``QuerySet.update()`` with an explicit field list, so no
  column outside the registry is ever touched and no post_save receiver or
  full FinancialStatus recompute runs. The 2026-07-24 wipe came from the
  legacy full recompute (``touched_categories=None``); nothing here calls it.
* Each person's tradelines stay theirs (FCRA attribution). The household's
  debt totals are COMPUTED from both files with the existing merge rules
  (``utils/household.merge_entries``) and stored only in the profile row.
* Every value this module changes on a file is logged as a ClientFieldEdit
  with ``screen="household_sync"``, naming the household and the source user.
* ``household_profiles`` is hand-applied in production, and deploy never runs
  migrate. Every read and write of it runs inside a savepoint and fails open:
  a missing table costs the household overlay, never the page or the save.
"""

import copy
import logging
from decimal import Decimal
from types import SimpleNamespace

from django.db import DatabaseError, models, transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

SYNC_SCREEN = "household_sync"

# ---------------------------------------------------------------------------
# The registry: which fields belong to the household
# ---------------------------------------------------------------------------

# users columns. The residence is the subject property.
SHARED_USER_FIELDS = ("address", "city", "state", "zip_code")

# financial_status columns, grouped as the design table groups them. The
# property and lien groups are what the household profile CARRIES
# (PROFILE_FS_FIELDS); this module no longer writes them -- see SHARED_FS_FIELDS.
SHARED_FS_PROPERTY_FIELDS = (
    "home_market_value",
    "home_market_value_source",
    "purchase_price",
    "purchase_date",
    "property_taxes",
    "homeowners_insurance_annual",
    "property_tax_exempt",
    "insurance_escrowed",
)
SHARED_FS_LIEN_FIELDS = (
    "mortgage_overall_balance",
    "mortgage_highest_balance",
    "mortgage_monthly_payment",
    "mortgage_highest_payment",
    "mortgage_current_rate",
    "mortgage_term_length",
    "original_loan_amount",
    "original_loan_date",
    "lender",
    "va_loan_date",
    "mortgage_secondary_number",
    # The two flags travel with the values they describe.
    "original_loan_date_imputed",
    "mortgage_current_rate_imputed",
    "second_mortgage_balance",
    "second_mortgage_monthly_payment",
    "second_mortgage_current_rate",
    "second_mortgage_term_length",
    "heloc_balance",
    "heloc_payment",
)
SHARED_FS_LOAN_FIELDS = (
    "level",
    "requested_cash_out",
    "quoted_loan_amount",
    "quoted_rate",
    "va_benefit_used_before",
    "va_funding_fee_exempt",
    "disability_verified",
    "consolidate_student_loans",
    "new_term_with_goodloan",
)
SHARED_FS_WORKFLOW_FIELDS = ("campaign",)

# What household_profiles.fields carries for the household (the Dashboard
# Lambda's contract), from the Borrower's file with the spouse's filling its
# blanks. Unchanged by the 2026-10-24 reconcile.
PROFILE_FS_FIELDS = (
    SHARED_FS_PROPERTY_FIELDS
    + SHARED_FS_LIEN_FIELDS
    + SHARED_FS_LOAN_FIELDS
    + SHARED_FS_WORKFLOW_FIELDS
)

# What this module WRITES onto the files. The property and lien groups are out:
# household_property is the one writer of the house figures and loan terms,
# and balances, payments and mortgage_secondary_number are never copied.
# disability_verified is one person's VA disability: the profile carries the
# household's (the Borrower's), but it is never copied onto the other file.
SHARED_FS_FIELDS = tuple(
    f
    for f in SHARED_FS_LOAN_FIELDS + SHARED_FS_WORKFLOW_FIELDS
    if f != "disability_verified"
)

# Sidecar tables keyed per user that hold a household-level fact. Each is
# synced by its own small writer below; the names are what write_through and
# the snapshot use.
SIDECAR_BASE_RATE = "base_rate"
SIDECAR_OWNER = "owner"
SIDECAR_TITLE_CHECK = "title_check"
SHARED_SIDECARS = (SIDECAR_BASE_RATE, SIDECAR_OWNER, SIDECAR_TITLE_CHECK)
# Favorites are per rep (auth_app.UserFavoriteClient), so they are mirrored by
# sync_favorite() for the one rep who toggled, and unioned at link time.

# Never copied, whatever a caller passes. Listed so the rule is code, not a
# comment: wife_husband_names names the OTHER person, so copying it would make
# each spouse name themselves.
NEVER_SYNCED = frozenset(
    {
        "first_name",
        "last_name",
        "middle_name",
        "email",
        "phone_number",
        "birth_date",
        "fico",
        "cognito_sub",
        "cognito_username",
        "do_not_call",
        "wife_husband_names",
        "data_as_of",
        "needs_review",
        "review_reasons",
        "cached_monthly_savings",
        "created_at",
    }
)

# The debt aggregates the household profile carries as HOUSEHOLD TOTALS.
# Exactly the list in the contract.
DEBT_AGGREGATE_FIELDS = (
    "all_balances",
    "monthly_payment",
    "current_balances",
    "non_mortgage_heloc_balances",
    "resolving_debt",
    "resolving_debt_monthly_payment",
    "bankcard_trade_balance",
    "bankcard_balance",
    "personal_finance_total_balance",
    "installment_debt",
    "installment_debt_wo_student_loan",
    "installment_total_monthly_payment",
    "installment_estimated_monthly_payment",
    "installment_max_payment",
    "auto_loan_total_balance",
    "auto_loan_max_payment",
    "auto_loan_max_payment_2",
    "student_loan_balance",
    "student_loan_payment",
)
# Aggregates the soft-pull totals never write: bureau-only figures, summed
# across the two files even when both have tradelines.
_BUREAU_ONLY_AGGREGATES = (
    "bankcard_trade_balance",
    "bankcard_balance",
    "personal_finance_total_balance",
)
# Aggregates that already contain the shared liens, so a second member's
# figure is added net of them.
_LIEN_INCLUSIVE = {
    "all_balances": ("mortgage_overall_balance", "second_mortgage_balance"),
    "monthly_payment": (
        "mortgage_monthly_payment",
        "second_mortgage_monthly_payment",
    ),
}
# Soft-pull categories that are the household's liens. Mortgage and second
# mortgage come from the Borrower's columns (the profile's figure), never from
# rows; a HELOC row on the spouse's report alone is dropped when the primary
# reports one.
_COLUMN_LIEN_CATEGORIES = ("mortgage", "second_mortgage")
_ROW_LIEN_CATEGORIES = ("heloc",)

PROFILE_EXTRA_KEYS = ("fico", "open_accounts_count")
PROFILE_VERSION = 1


# ---------------------------------------------------------------------------
# Membership
# ---------------------------------------------------------------------------


def _savepoint():
    from sales_app.models import HouseholdMember

    return transaction.atomic(using=HouseholdMember.objects.db)


def household_pair(household_id):
    """(primary_user_id, spouse_user_id) for a household with exactly two
    active members, else None.

    The Borrower is the member whose role is ``primary``. Roles are assigned
    by user_id order on every link path, so the lower id breaks the tie if the
    stored roles ever disagree with that.
    """
    from sales_app.models import HouseholdMember

    members = list(
        HouseholdMember.objects.filter(
            household_id=household_id, unlinked_at__isnull=True
        )
        .order_by("user_id")
        .values_list("user_id", "role")
    )
    if len(members) != 2:
        return None
    primaries = [uid for uid, role in members if role == HouseholdMember.Role.PRIMARY]
    primary = primaries[0] if len(primaries) == 1 else members[0][0]
    spouse = next(uid for uid, _role in members if uid != primary)
    return primary, spouse


def household_for(user_id):
    """(household_id, primary_user_id, spouse_user_id) for this user's active
    pair, or None. Fails open when the household tables are unavailable."""
    from sales_app.models import HouseholdMember

    if user_id is None:
        return None
    try:
        with _savepoint():
            household_id = (
                HouseholdMember.objects.filter(
                    user_id=user_id, unlinked_at__isnull=True
                )
                .values_list("household_id", flat=True)
                .first()
            )
            if not household_id:
                return None
            pair = household_pair(household_id)
    except DatabaseError:
        logger.warning("household tables unavailable", exc_info=True)
        return None
    if pair is None:
        return None
    return (household_id, pair[0], pair[1])


def partner_of(user_id):
    """(household_id, partner_user_id), or None outside an active pair."""
    found = household_for(user_id)
    if found is None:
        return None
    household_id, primary, spouse = found
    return household_id, (spouse if int(user_id) == primary else primary)


# ---------------------------------------------------------------------------
# Reading and comparing values
# ---------------------------------------------------------------------------


def _latest_fs(user_id):
    """The row the client's pages and calculation read (newest by created_at).

    Write-through targets this row on the partner. Soft-pull rows hang off the
    LOWEST row instead (views._soft_pull_entries_for); for the ~3,271 clients
    with more than one row the two differ, and the sync follows the row the
    calculation reads.
    """
    from sales_app.completeness.selection import latest_financial_status
    from sales_app.models import Users

    user = (
        Users.objects.prefetch_related("financialstatus_set").filter(pk=user_id).first()
    )
    if user is None:
        return None, None
    return user, latest_financial_status(user)


def _is_blank(value):
    if value is None:
        return True
    if isinstance(value, str) and not value.strip():
        return True
    return False


def _same(field, left, right):
    """Equality as a rep would read it: blank == blank, '27332' == 27332."""
    if _is_blank(left) and _is_blank(right):
        return True
    if field == "zip_code":
        from sales_app.utils.zip_code import format_zip_code

        return format_zip_code(left) == format_zip_code(right)
    if isinstance(left, str) or isinstance(right, str):
        return str(left).strip() == str(right).strip()
    if (
        isinstance(left, (int, float, Decimal))
        and isinstance(right, (int, float, Decimal))
        and not isinstance(left, bool)
        and not isinstance(right, bool)
    ):
        return Decimal(str(left)) == Decimal(str(right))
    return left == right


def _user_write_value(field, value):
    if field == "zip_code":
        # users.zip_code is an INTEGER column, so a legacy ZIP may have lost
        # its leading zero. The two files are one address, so restoring it is
        # not a guess -- same reasoning as views._create_spouse_record.
        from sales_app.utils.zip_code import format_zip_code

        return format_zip_code(value) or None
    if isinstance(value, str) and not value.strip():
        return None
    return value


def _audit_text(value):
    if value is None:
        return ""
    return str(value)


def _note(household_id, source_user_id, screen):
    note = f"synced from household {household_id}; source user {source_user_id}"
    if screen:
        note += f"; via {screen}"
    return note


def _base_rate_of(user_id):
    from sales_app.models import ClientBaseRateOverride

    row = ClientBaseRateOverride.objects.filter(user_id=user_id).first()
    return row


def _owner_of(user_id):
    from sales_app.models import ClientOwner

    return ClientOwner.objects.filter(user_id=user_id).first()


def shared_snapshot(user_id):
    """Every shared value on this user's file, or None outside a household.

    Taken BEFORE a save path writes, and handed to sync_after_save after it,
    so only what the save actually changed is written through.
    """
    if household_for(user_id) is None:
        return None
    user, financial_status = _latest_fs(user_id)
    if user is None:
        return None
    snapshot = {field: getattr(user, field) for field in SHARED_USER_FIELDS}
    if financial_status is not None:
        snapshot.update(
            {field: getattr(financial_status, field) for field in SHARED_FS_FIELDS}
        )
    rate = _base_rate_of(user_id)
    snapshot[SIDECAR_BASE_RATE] = rate.base_rate if rate else None
    owner = _owner_of(user_id)
    snapshot[SIDECAR_OWNER] = owner.owner_rep_id if owner else None
    return snapshot


# ---------------------------------------------------------------------------
# Writers
# ---------------------------------------------------------------------------


def _edit(user_id, field_key, old, new, *, financial_status_id=None, note, by):
    from sales_app.models import ClientFieldEdit

    return ClientFieldEdit(
        user_id=user_id,
        financial_status_id=financial_status_id,
        field_key=field_key[:64],
        old_value=_audit_text(old),
        new_value=_audit_text(new),
        note=note,
        screen=SYNC_SCREEN,
        edited_by=(by or "system")[:150],
        edited_at=timezone.now(),
    )


def _copy_columns(
    source_user_id,
    target_user_id,
    fields,
    *,
    household_id,
    by,
    screen,
    source_financial_status_id=None,
):
    """Copy shared users/financial_status columns from source to target.

    Only columns whose values differ are written, with update() and an
    explicit field list. Returns the ClientFieldEdit rows (unsaved).

    ``source_financial_status_id`` names the row the save wrote when that is
    not the source's newest row (the soft-pull writers use the LOWEST row);
    the values are read from it so the partner gets what was saved.
    """
    from sales_app.models import FinancialStatus, Users

    fields = [f for f in fields if f not in NEVER_SYNCED]
    user_fields = [f for f in fields if f in SHARED_USER_FIELDS]
    fs_fields = [f for f in fields if f in SHARED_FS_FIELDS]
    if not user_fields and not fs_fields:
        return []

    source_user, source_fs = _latest_fs(source_user_id)
    target_user, target_fs = _latest_fs(target_user_id)
    if source_user is None or target_user is None:
        return []
    if source_financial_status_id is not None:
        source_fs = (
            FinancialStatus.objects.filter(
                pk=source_financial_status_id, user_id=source_user_id
            ).first()
            or source_fs
        )

    note = _note(household_id, source_user_id, screen)
    edits = []

    user_changes = {}
    for field in user_fields:
        new = getattr(source_user, field)
        old = getattr(target_user, field)
        if _same(field, old, new):
            continue
        user_changes[field] = _user_write_value(field, new)
        edits.append(
            _edit(target_user_id, field, old, user_changes[field], note=note, by=by)
        )
    if user_changes:
        Users.objects.filter(pk=target_user_id).update(**user_changes)

    if source_fs is not None and target_fs is not None and fs_fields:
        fs_changes = {}
        for field in fs_fields:
            new = getattr(source_fs, field)
            old = getattr(target_fs, field)
            if _same(field, old, new):
                continue
            if field == "new_term_with_goodloan" and new is None:
                continue  # NOT NULL column with no default
            fs_changes[field] = new
            edits.append(
                _edit(
                    target_user_id,
                    field,
                    old,
                    new,
                    financial_status_id=target_fs.pk,
                    note=note,
                    by=by,
                )
            )
        if fs_changes:
            FinancialStatus.objects.filter(pk=target_fs.pk).update(**fs_changes)
    return edits


def _copy_base_rate(source_user_id, target_user_id, *, household_id, by, screen):
    from sales_app.models import ClientBaseRateOverride

    source = _base_rate_of(source_user_id)
    target = _base_rate_of(target_user_id)
    old = target.base_rate if target else None
    new = source.base_rate if source else None
    if _same(SIDECAR_BASE_RATE, old, new):
        return []
    if source is None:
        ClientBaseRateOverride.objects.filter(user_id=target_user_id).delete()
    else:
        ClientBaseRateOverride.objects.update_or_create(
            user_id=target_user_id,
            defaults={
                "base_rate": source.base_rate,
                "set_by": source.set_by,
                "set_at": source.set_at,
            },
        )
    return [
        _edit(
            target_user_id,
            SIDECAR_BASE_RATE,
            old,
            new,
            note=_note(household_id, source_user_id, screen),
            by=by,
        )
    ]


def _copy_owner(source_user_id, target_user_id, *, household_id, by, screen):
    from sales_app.models import ClientOwner

    source = _owner_of(source_user_id)
    target = _owner_of(target_user_id)
    old = target.owner_username if target else None
    new = source.owner_username if source else None
    if (source.owner_rep_id if source else None) == (
        target.owner_rep_id if target else None
    ):
        return []
    if source is None:
        ClientOwner.objects.filter(user_id=target_user_id).delete()
    else:
        ClientOwner.objects.update_or_create(
            user_id=target_user_id,
            defaults={
                "owner_rep_id": source.owner_rep_id,
                "owner_username": source.owner_username,
                "source": SYNC_SCREEN,
                "assigned_at": source.assigned_at,
            },
        )
    return [
        _edit(
            target_user_id,
            SIDECAR_OWNER,
            old,
            new,
            note=_note(household_id, source_user_id, screen),
            by=by,
        )
    ]


def _copy_title_checks(source_user_id, target_user_id, *, household_id, by, screen):
    """Copy the source's title-check answers the target does not hold.

    Append-only and keyed by (check_key, fingerprint): an answer only silences
    the finding whose two compared values it carries, so on the other file it
    matters exactly when that file shows the same finding -- which, for the
    shared property fields, it does.
    """
    from sales_app.models import TitleCheckResolution

    have = set(
        TitleCheckResolution.objects.filter(user_id=target_user_id).values_list(
            "check_key", "fingerprint", "action"
        )
    )
    _target_user, target_fs = _latest_fs(target_user_id)
    note = _note(household_id, source_user_id, screen)
    new_rows = []
    edits = []
    for row in TitleCheckResolution.objects.filter(user_id=source_user_id).order_by(
        "resolved_at", "id"
    ):
        key = (row.check_key, row.fingerprint, row.action)
        if key in have:
            continue
        have.add(key)
        new_rows.append(
            TitleCheckResolution(
                user_id=target_user_id,
                financial_status_id=getattr(target_fs, "pk", None),
                check_key=row.check_key,
                fingerprint=row.fingerprint,
                action=row.action,
                title_value=row.title_value,
                file_value=row.file_value,
                note=(row.note + " " if row.note else "") + f"[{note}]",
                resolved_by=row.resolved_by,
                resolved_at=row.resolved_at,
            )
        )
        edits.append(
            _edit(
                target_user_id,
                f"title_check.{row.check_key}",
                None,
                row.action,
                note=note,
                by=by,
            )
        )
    if new_rows:
        TitleCheckResolution.objects.bulk_create(new_rows)
    return edits


def _write(
    source_user_id,
    target_user_id,
    fields,
    *,
    household_id,
    by,
    screen,
    source_financial_status_id=None,
):
    fields = set(fields)
    edits = _copy_columns(
        source_user_id,
        target_user_id,
        [f for f in fields if f in SHARED_USER_FIELDS or f in SHARED_FS_FIELDS],
        household_id=household_id,
        by=by,
        screen=screen,
        source_financial_status_id=source_financial_status_id,
    )
    if SIDECAR_BASE_RATE in fields:
        edits += _copy_base_rate(
            source_user_id,
            target_user_id,
            household_id=household_id,
            by=by,
            screen=screen,
        )
    if SIDECAR_OWNER in fields:
        edits += _copy_owner(
            source_user_id,
            target_user_id,
            household_id=household_id,
            by=by,
            screen=screen,
        )
    if SIDECAR_TITLE_CHECK in fields:
        edits += _copy_title_checks(
            source_user_id,
            target_user_id,
            household_id=household_id,
            by=by,
            screen=screen,
        )
    return edits


def _save_edits(edits):
    from sales_app.models import ClientFieldEdit

    if edits:
        ClientFieldEdit.objects.bulk_create(edits)


def write_through(
    source_user_id,
    changed_fields,
    by,
    screen,
    *,
    recompute=True,
    source_financial_status_id=None,
):
    """Copy the changed SHARED fields from source to its household partner.

    ``changed_fields`` may name anything; only registry fields are copied and
    per-person fields are ignored, so a caller can pass every field a form
    posted. A no-op outside an active two-member household. Returns the list
    of ClientFieldEdit rows written (on the partner's file).

    Recomputes the household profile afterwards unless ``recompute=False``.
    """
    found = household_for(source_user_id)
    if found is None:
        return []
    household_id, primary, spouse = found
    target = spouse if int(source_user_id) == primary else primary
    with transaction.atomic():
        edits = _write(
            source_user_id,
            target,
            changed_fields or (),
            household_id=household_id,
            by=by,
            screen=screen,
            source_financial_status_id=source_financial_status_id,
        )
        _save_edits(edits)
    if recompute:
        recompute_household_profile(household_id)
    return edits


def sync_after_save(user_id, before, by, screen, *, extra_fields=()):
    """Write through what a save changed, then recompute the profile.

    ``before`` is shared_snapshot(user_id) taken before the save; None (the
    user was not in a household) makes this a no-op. The profile is
    recomputed even when no shared field moved, because the save may have
    changed this person's own debts, which the household totals include.
    """
    if before is None:
        return []
    after = shared_snapshot(user_id)
    if after is None:
        return []
    changed = [
        field
        for field, value in after.items()
        if not _same(field, before.get(field), value)
    ]
    return write_through(user_id, changed + list(extra_fields), by, screen)


# Which shared columns a soft-pull save derives from its rows, by category.
# The lien balances and payments it also derives are never copied (2026-10-22).
_SOFT_PULL_SHARED_COLUMNS = {
    "student_loan": ("consolidate_student_loans",),
}


def sync_after_soft_pull(user_id, financial_status_id, categories, by):
    """After update_financial_status_from_soft_pull saved one file.

    Writes through the shared columns the save derived from rows -- only for
    the categories the save touched or holds rows in. A category with no rows
    that the save did not touch was PRESERVED on this file (the 2026-07-24
    guard), so there is nothing new to copy, and copying a zero from it is
    exactly how that wipe would spread to the partner. Balances and payments
    are not among them: each file keeps its own bureau's. Then recomputes the
    household profile, since this person's debts changed.
    """
    fields = []
    for category in categories or ():
        fields.extend(_SOFT_PULL_SHARED_COLUMNS.get(category, ()))
    return write_through(
        user_id,
        fields,
        by or "system",
        "soft_pull_save",
        source_financial_status_id=financial_status_id,
    )


def sync_favorite(rep, client_user_id, is_favorited):
    """Mirror one rep's favorite mark onto the household partner."""
    from auth_app.favorite_cache import invalidate_user_favorites_cache
    from auth_app.models import UserFavoriteClient

    found = partner_of(client_user_id)
    if found is None:
        return False
    household_id, partner = found
    using = UserFavoriteClient.objects.db
    with transaction.atomic(using=using):
        if is_favorited:
            _row, changed = UserFavoriteClient.objects.get_or_create(
                user=rep, client_id=partner
            )
        else:
            changed = bool(
                UserFavoriteClient.objects.filter(user=rep, client_id=partner).delete()[
                    0
                ]
            )
    if changed:
        _save_edits(
            [
                _edit(
                    partner,
                    "favorite",
                    None if is_favorited else rep.get_username(),
                    rep.get_username() if is_favorited else None,
                    note=_note(household_id, client_user_id, "favorite"),
                    by=rep.get_username(),
                )
            ]
        )
        invalidate_user_favorites_cache(rep.id)
    return changed


def _union_favorites(primary, spouse, *, household_id, by):
    """Link time: a rep who starred either file has starred the household."""
    from auth_app.favorite_cache import invalidate_user_favorites_cache
    from auth_app.models import UserFavoriteClient

    edits = []
    using = UserFavoriteClient.objects.db
    with transaction.atomic(using=using):
        by_client = {primary: set(), spouse: set()}
        for rep_id, client_id in UserFavoriteClient.objects.filter(
            client_id__in=[primary, spouse]
        ).values_list("user_id", "client_id"):
            by_client[client_id].add(rep_id)
        for client_id, other in ((primary, spouse), (spouse, primary)):
            for rep_id in by_client[other] - by_client[client_id]:
                UserFavoriteClient.objects.get_or_create(
                    user_id=rep_id, client_id=client_id
                )
                invalidate_user_favorites_cache(rep_id)
                edits.append(
                    _edit(
                        client_id,
                        "favorite",
                        None,
                        f"rep {rep_id}",
                        note=_note(household_id, other, "household_link"),
                        by=by,
                    )
                )
    return edits


# ---------------------------------------------------------------------------
# Seeding at link time
# ---------------------------------------------------------------------------


def seed_household(household, by, screen="household_link"):
    """Make the two files agree on every shared field, primary first.

    For each shared field the household's value is the primary's; the
    spouse's value is used only when the primary's is empty. Whichever file
    does not already hold that value is updated, and every change is logged.
    Per-person fields are never touched. Idempotent: a second run changes
    nothing. Recomputes the profile.

    Returns the ClientFieldEdit rows written, or [] when the household is not
    an active pair.
    """
    household_id = getattr(household, "pk", household)
    pair = household_pair(household_id)
    if pair is None:
        return []
    primary, spouse = pair
    by = by or "system"

    with transaction.atomic():
        p_user, p_fs = _latest_fs(primary)
        s_user, s_fs = _latest_fs(spouse)
        if p_user is None or s_user is None:
            return []

        # Fields the primary has empty and the spouse can fill: those flow
        # spouse -> primary. Everything else flows primary -> spouse.
        fill_from_spouse = []
        for field in SHARED_USER_FIELDS:
            if _is_blank(getattr(p_user, field)) and not _is_blank(
                getattr(s_user, field)
            ):
                fill_from_spouse.append(field)
        if p_fs is not None and s_fs is not None:
            for field in SHARED_FS_FIELDS:
                if _is_blank(getattr(p_fs, field)) and not _is_blank(
                    getattr(s_fs, field)
                ):
                    fill_from_spouse.append(field)
        p_rate, s_rate = _base_rate_of(primary), _base_rate_of(spouse)
        if p_rate is None and s_rate is not None:
            fill_from_spouse.append(SIDECAR_BASE_RATE)
        p_owner, s_owner = _owner_of(primary), _owner_of(spouse)
        if p_owner is None and s_owner is not None:
            fill_from_spouse.append(SIDECAR_OWNER)

        from_primary = [
            f
            for f in SHARED_USER_FIELDS + SHARED_FS_FIELDS + SHARED_SIDECARS
            if f not in fill_from_spouse
        ]

        edits = _write(
            spouse,
            primary,
            fill_from_spouse,
            household_id=household_id,
            by=by,
            screen=screen,
        )
        edits += _write(
            primary,
            spouse,
            from_primary,
            household_id=household_id,
            by=by,
            screen=screen,
        )
        # Title-check answers are a union: either file's answer holds.
        edits += _copy_title_checks(
            spouse, primary, household_id=household_id, by=by, screen=screen
        )
        _save_edits(edits)

    try:
        favorite_edits = _union_favorites(
            primary, spouse, household_id=household_id, by=by
        )
    except DatabaseError:
        logger.warning(
            "household %s: could not union favorites", household_id, exc_info=True
        )
    else:
        _save_edits(favorite_edits)
        edits += favorite_edits

    recompute_household_profile(household_id)
    return edits


# ---------------------------------------------------------------------------
# The household profile (household_profiles)
# ---------------------------------------------------------------------------


def _fs_field(name):
    from sales_app.models import FinancialStatus

    return FinancialStatus._meta.get_field(name)


def _to_json(name, value):
    """A financial_status value as the contract stores it."""
    if value is None:
        return None
    if name in PROFILE_EXTRA_KEYS:
        return int(value)
    field = _fs_field(name)
    if isinstance(field, models.DecimalField):
        quantum = Decimal(1).scaleb(-field.decimal_places)
        return str(Decimal(str(value)).quantize(quantum))
    if isinstance(field, models.BooleanField):
        return bool(value)
    if isinstance(field, models.IntegerField):
        return int(value)
    return str(value)


def _from_json(name, value):
    if value is None:
        return None
    if name in PROFILE_EXTRA_KEYS:
        return int(value)
    return _fs_field(name).to_python(value)


def _sum(values):
    """Sum of the known values; None when none is known (NULL stays null)."""
    known = [Decimal(str(v)) for v in values if v is not None]
    if not known:
        return None
    return sum(known, Decimal("0"))


def _clone(instance, overlay=None):
    """An unsaved copy whose __dict__ has the SAME keys in the SAME order.

    Not copy.copy(): Django's Model.__reduce__ adds a `_django_version` key to
    the copy's __dict__, and views._user_positional_data reads Users by
    position out of __dict__ -- one extra key there shifts every
    financial_status index services.py reads. Here only existing keys are
    overwritten, so positions cannot move (test_household_dominant pins it).

    Never save a clone.
    """
    state = instance.__dict__.copy()
    state["_state"] = copy.copy(instance._state)
    state["_state"].fields_cache = instance._state.fields_cache.copy()
    for key, value in (overlay or {}).items():
        if key in state and key not in ("_state", "_prefetched_objects_cache"):
            state[key] = value
    clone = instance.__class__.__new__(instance.__class__)
    clone.__dict__.update(state)
    return clone


def _rows_for_totals(rows):
    return [
        SimpleNamespace(
            category=row["category"],
            balance_amount=row["balance_amount"],
            payment_amount=row["payment_amount"],
            flag_for_including=row["flag_for_including"],
            # Omitted rows are out of every total (#591).
            omitted=row.get("omitted", False),
            ownership=row.get("ownership", "personal"),
        )
        for row in rows
    ]


def _household_rows(primary_entries, spouse_entries, primary_id, *, column_liens=True):
    """Both files' rows, joint accounts once, liens once.

    merge_entries collapses an account both reports carry. On top of that the
    liens are the household's single property. With ``column_liens`` (the
    included figures) mortgage and second-mortgage rows are dropped, because
    their figures come from the Borrower's columns (spouse filling blanks). A lien row reported
    only on the spouse's file is dropped when the primary reports one in the
    same category (HELOC always; mortgage and second mortgage too when
    ``column_liens`` is off, as for the book's unticked rows).
    """
    from sales_app.utils.household import merge_entries

    rows = merge_entries(primary_entries, spouse_entries)
    row_liens = _ROW_LIEN_CATEGORIES + (() if column_liens else _COLUMN_LIEN_CATEGORIES)
    primary_lien_categories = {
        e["category"] for e in primary_entries if e["category"] in row_liens
    }
    kept = []
    for row in rows:
        if column_liens and row["category"] in _COLUMN_LIEN_CATEGORIES:
            continue
        owners = {source["user_id"] for source in row["sources"]}
        if row["category"] in primary_lien_categories and primary_id not in owners:
            continue
        kept.append(row)
    return rows, kept


def build_household_fields(primary_id, spouse_id):
    """The `fields` overlay for one pair, or None when neither has a file."""
    from sales_app.models import FinancialMetrics, Users
    from sales_app.completeness.selection import latest_financial_status
    from sales_app.utils.household import entry_as_dict

    users = {
        u.user_id: u
        for u in Users.objects.filter(
            user_id__in=[primary_id, spouse_id]
        ).prefetch_related("financialstatus_set")
    }
    files = {
        uid: (latest_financial_status(users[uid]) if uid in users else None)
        for uid in (primary_id, spouse_id)
    }
    base = files[primary_id] or files[spouse_id]
    if base is None:
        return None

    # The household's value for each field: the Borrower's, the spouse's where
    # the Borrower's is blank -- what the files held after a seed when the
    # sync still wrote these columns. Read only; neither file is written.
    other = files[spouse_id] if base is files[primary_id] else None
    household_values = {}
    for name in PROFILE_FS_FIELDS:
        value = getattr(base, name)
        if _is_blank(value) and other is not None:
            value = getattr(other, name)
        household_values[name] = value
    fields = {name: _to_json(name, value) for name, value in household_values.items()}

    from sales_app.views import _apply_soft_pull_totals, _soft_pull_entries_for

    entries = {
        uid: [entry_as_dict(e) for e in _soft_pull_entries_for(uid)]
        for uid in (primary_id, spouse_id)
    }
    members_with_files = [files[uid] for uid in (primary_id, spouse_id) if files[uid]]

    if entries[primary_id] and entries[spouse_id] and files[primary_id]:
        # Both have tradelines: dedupe with the household merge rules and run
        # the SAME soft-pull totals a save runs, on an unsaved copy of the
        # primary's file. touched_categories=set(): a category neither report
        # carries keeps the primary's stored figure (the 2026-07-24 guard),
        # which is also how the shared mortgage enters all_balances -- once.
        all_rows, rows = _household_rows(
            entries[primary_id], entries[spouse_id], primary_id
        )
        work = _clone(files[primary_id], household_values)
        _apply_soft_pull_totals(
            work,
            _rows_for_totals(rows),
            touched_categories=set(),
            user_id=primary_id,
            user_fin_id=work.pk,
        )
        for name in DEBT_AGGREGATE_FIELDS:
            if name in _BUREAU_ONLY_AGGREGATES:
                value = _sum(getattr(f, name) for f in members_with_files)
            else:
                value = getattr(work, name)
            fields[name] = _to_json(name, value)
        open_accounts = len(all_rows)
    else:
        # At least one person has no tradeline data (prescreen aggregates
        # only), so there is nothing to dedupe against: add the per-person
        # aggregates. A second member's lien-inclusive totals are added net of
        # the shared liens, which the household already counts once. A joint
        # card both prescreens report is counted twice here -- the accepted
        # limit recorded in the design.
        for name in DEBT_AGGREGATE_FIELDS:
            parts = []
            for index, f in enumerate(files[uid] for uid in (primary_id, spouse_id)):
                if f is None:
                    continue
                value = getattr(f, name)
                if value is not None and index > 0 and name in _LIEN_INCLUSIVE:
                    net = Decimal(str(value)) - sum(
                        Decimal(str(getattr(f, lien) or 0))
                        for lien in _LIEN_INCLUSIVE[name]
                    )
                    value = max(net, Decimal("0"))
                parts.append(value)
            fields[name] = _to_json(name, _sum(parts))
        open_accounts = _sum(
            FinancialMetrics.objects.filter(
                user_id__in=[primary_id, spouse_id]
            ).values_list("open_accounts_count", flat=True)
        )

    scores = [
        users[uid].fico
        for uid in (primary_id, spouse_id)
        if uid in users and users[uid].fico
    ]
    if scores:
        fico = min(scores)
    else:
        fico = users[primary_id].fico if primary_id in users else None
    fields["fico"] = _to_json("fico", fico)
    fields["open_accounts_count"] = _to_json("open_accounts_count", open_accounts)
    return fields


def recompute_household_profile(household):
    """Rewrite this household's household_profiles row from both files.

    Deletes the row when the household is no longer an active pair. Fails
    open: a missing table logs and returns None. Never writes to either file.
    """
    from sales_app.models import HouseholdProfile

    household_id = getattr(household, "pk", household)
    try:
        with _savepoint():
            pair = household_pair(household_id)
            fields = build_household_fields(*pair) if pair else None
            if fields is None:
                HouseholdProfile.objects.filter(household_id=household_id).delete()
                return None
            profile, _created = HouseholdProfile.objects.update_or_create(
                household_id=household_id,
                defaults={
                    "fields": fields,
                    "member_user_ids": [pair[0], pair[1]],
                    "computed_at": timezone.now(),
                    "version": PROFILE_VERSION,
                },
            )
            return profile
    except DatabaseError:
        logger.warning(
            "household %s: household_profiles unavailable; profile not written",
            household_id,
            exc_info=True,
        )
        return None
    except Exception:
        # Derived data must never fail the save that triggered it (a pull is
        # already billed by the time some callers get here). A profile that
        # could not be recomputed is removed rather than left stale, so the
        # portal and the Dashboard fall back to each person's own numbers.
        logger.exception("household %s: profile could not be computed", household_id)
        delete_household_profile(household_id)
        return None


def recompute_for_user(user_id):
    """Recompute the profile of this user's household, if any.

    For a change to a per-person input the household figures read -- a new
    FICO from a pull, say -- that no shared-field sync accompanies.
    """
    found = household_for(user_id)
    if found is None:
        return None
    return recompute_household_profile(found[0])


def delete_household_profile(household):
    """Unlink: the Dashboard goes back to each person's own numbers."""
    from sales_app.models import HouseholdProfile

    household_id = getattr(household, "pk", household)
    try:
        with _savepoint():
            HouseholdProfile.objects.filter(household_id=household_id).delete()
    except DatabaseError:
        logger.warning(
            "household %s: household_profiles unavailable; nothing to delete",
            household_id,
            exc_info=True,
        )


# ---------------------------------------------------------------------------
# Reading the profile back for the portal's own figures
# ---------------------------------------------------------------------------


def effective_financial_values(user_id):
    """The household's values for this client, by financial_status column name
    (plus ``fico`` and ``open_accounts_count``), or None.

    None -- and so each person's own numbers -- unless the client is in an
    active two-member household that has a profile row computed for exactly
    that pair. That is the same condition the Dashboard Lambda's query uses,
    so the portal and the Dashboard switch together.
    """
    from sales_app.models import HouseholdProfile

    found = household_for(user_id)
    if found is None:
        return None
    household_id, primary, spouse = found
    try:
        with _savepoint():
            profile = HouseholdProfile.objects.filter(household_id=household_id).first()
    except DatabaseError:
        logger.warning("household_profiles unavailable", exc_info=True)
        return None
    if profile is None or not isinstance(profile.fields, dict):
        return None
    if set(profile.member_user_ids or []) != {primary, spouse}:
        return None
    allowed = (
        set(PROFILE_FS_FIELDS) | set(DEBT_AGGREGATE_FIELDS) | set(PROFILE_EXTRA_KEYS)
    )
    values = {}
    for name, raw in profile.fields.items():
        if name not in allowed:
            continue
        try:
            values[name] = _from_json(name, raw)
        except Exception:
            logger.warning(
                "household %s: unreadable profile value %s=%r", household_id, name, raw
            )
    return values


def calculation_inputs(user, financial_status):
    """(user, financial_status) to feed the calculation for this client.

    Outside a household with a profile, the SAME two objects come back, so
    nothing about a non-household client changes. Inside one, unsaved clones
    carrying the household's values (fico included) are returned; their
    __dict__ keys and order are the originals', so every positional index is
    where it was. The originals are never modified -- callers keep returning
    them for display and for anything that saves.
    """
    if user is None or financial_status is None:
        return user, financial_status
    values = effective_financial_values(user.user_id)
    if not values:
        return user, financial_status
    fs_overlay = {
        name: value
        for name, value in values.items()
        if name not in PROFILE_EXTRA_KEYS and name in financial_status.__dict__
    }
    calc_fs = _clone(financial_status, fs_overlay)
    calc_user = user
    if values.get("fico") is not None:
        calc_user = _clone(user, {"fico": values["fico"]})
    return calc_user, calc_fs


def household_unchecked_totals(user_id):
    """The book's unticked-debt totals for the household, or None.

    Both files' UNTICKED rows, merged with the household rules (joint
    accounts once, liens once), through the same totals function the single
    file uses. None outside a household with a profile, so the caller keeps
    using the person's own.
    """
    if not effective_financial_values(user_id):
        return None
    found = household_for(user_id)
    if found is None:
        return None
    _household_id, primary, spouse = found
    from sales_app.utils.household import entry_as_dict
    from sales_app.views import _soft_pull_entries_for, unchecked_totals_from_entries

    unticked = {
        uid: [
            entry_as_dict(e)
            for e in _soft_pull_entries_for(uid)
            if not e.flag_for_including
        ]
        for uid in (primary, spouse)
    }
    _all_rows, rows = _household_rows(
        unticked[primary], unticked[spouse], primary, column_liens=False
    )
    return unchecked_totals_from_entries(_rows_for_totals(rows))
