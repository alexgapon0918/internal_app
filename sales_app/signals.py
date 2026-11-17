import logging

from django.db import DatabaseError, transaction
from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver

from .models import BaseRate, FinancialStatus, FinancialMetrics, Users

logger = logging.getLogger(__name__)


@receiver(post_save, sender=FinancialStatus)
def financial_status_refresh_cached_savings(sender, instance, **kwargs):
    """
    Keep FinancialStatus.cached_monthly_savings in sync after saves.
    Uses QuerySet.update() so post_save is not fired again (no recursion).
    Skips when only cached_monthly_savings was written (e.g. bulk_update intent).
    """
    update_fields = kwargs.get("update_fields")
    if update_fields is not None and set(update_fields) <= {"cached_monthly_savings"}:
        return
    if instance.user_id is None:
        return

    try:
        # prefetch_related is required, not an optimization: the calculation
        # engine reads its input by position and Django's prefetch cache
        # occupies one of those slots. Without it every financial field is
        # read shifted by one. See _user_positional_data in views.py.
        user = Users.objects.prefetch_related("financialstatus_set").get(
            pk=instance.user_id
        )
    except Users.DoesNotExist:
        return

    metrics_list = list(
        FinancialMetrics.objects.filter(user_id=instance.user_id).order_by("metrics_id")
    )
    fm_dict = {instance.user_id: metrics_list} if metrics_list else {}

    from sales_app.views import compute_cached_monthly_savings_decimal

    try:
        dec = compute_cached_monthly_savings_decimal(
            user, instance, fm_dict, use_cache=False
        )
    except Exception as exc:
        logger.warning(
            "Could not recompute cached_monthly_savings for financial_status %s: %s",
            instance.pk,
            exc,
        )
        dec = None

    FinancialStatus.objects.filter(pk=instance.pk).update(cached_monthly_savings=dec)

    # EXSTNGIMPL-321: estimated income rides the same save, and deliberately
    # reuses the calculation result rather than running the engine a second
    # time -- this is a hot path on every financial_status write. The Clients
    # list's non-mortgage balance (ClientListFigures) reads the same result.
    _store_client_figures(user, instance, fm_dict)


def _store_client_figures(user, financial_status, fm_dict):
    """Keep `client_estimated_income` and `client_list_figures` in step with
    the client's row, from one engine result.

    Income is stored off the row that was saved, as it always was. The list's
    non-mortgage balance is the client page's, so it is computed off the row
    that page reads -- the newest (completeness.selection) -- which is the
    saved row for everyone but the clients with several rows, whose soft-pull
    saves write to their oldest.

    A failure must not take the save down with it: both are list
    conveniences, and the list falls back to the live figure.
    """
    from sales_app.completeness.selection import latest_financial_status
    from sales_app.views import client_calculated_data, figure_decimal

    calculated = client_calculated_data(user, financial_status, fm_dict)
    _store_estimated_income(financial_status, calculated)

    current = latest_financial_status(user) or financial_status
    if current.pk != financial_status.pk:
        calculated = client_calculated_data(user, current, fm_dict)
    _store_list_figures(current, calculated, figure_decimal)


def _store_estimated_income(financial_status, calculated):
    """Keep `client_estimated_income` in step with the client's current row.

    The Clients-list drawer filters on income, which is not stored anywhere and
    cannot be reproduced in SQL -- see `ClientEstimatedIncome` for the full
    reason. Computing it here means the filter and the client's own page can
    never disagree, because only one of them does the arithmetic.

    A client whose income cannot be derived is a client the income filter
    does not return, which is the correct outcome anyway.
    """
    from .models import ClientEstimatedIncome
    from sales_app.views import figure_decimal

    # An engine failure stores NULL (undefined), never a stale figure.
    try:
        ClientEstimatedIncome.objects.update_or_create(
            user_id=financial_status.user_id,
            defaults={
                "annual_income": figure_decimal(calculated, "estimatedAnnualSalary"),
                "source_financial_status_id": financial_status.pk,
            },
        )
    except Exception as exc:
        logger.warning(
            "Could not store estimated income for user %s: %s",
            financial_status.user_id,
            exc,
        )


def _store_list_figures(financial_status, calculated, figure_decimal):
    """Keep `client_list_figures` (the list's Non-Mortgage column) current."""
    from .models import ClientListFigures

    # NULL when the engine failed: the list then shows the live figure.
    try:
        ClientListFigures.objects.update_or_create(
            user_id=financial_status.user_id,
            defaults={
                "non_mortgage_balance": figure_decimal(
                    calculated, "nonMortgageBalance"
                ),
                "source_financial_status_id": financial_status.pk,
            },
        )
    except Exception as exc:
        logger.warning(
            "Could not store list figures for user %s: %s",
            financial_status.user_id,
            exc,
        )


# --------------------------------------------------------------------------
# A product base rate changed: the cached savings of every client priced off
# it are stale. See sales_app/savings_refresh.py for the whole mechanism.

_NO_ROW = object()


@receiver(pre_save, sender=BaseRate)
def base_rate_remember_previous(sender, instance, raw=False, **kwargs):
    """Note the stored rate, so a save that changes nothing triggers nothing.

    The Base Rates page saves on every submit, unchanged rate or not.
    """
    if raw:
        return
    try:
        instance._previous_base_rate = (
            BaseRate.objects.filter(pk=instance.pk)
            .values_list("base_rate", flat=True)
            .first()
        )
    except DatabaseError:
        instance._previous_base_rate = _NO_ROW


@receiver(post_save, sender=BaseRate)
def base_rate_saved_refresh_cached_savings(sender, instance, raw=False, **kwargs):
    if raw:
        return
    previous = getattr(instance, "_previous_base_rate", _NO_ROW)
    if previous not in (None, _NO_ROW) and previous == instance.base_rate:
        return
    _base_rate_changed(instance.client_type)


@receiver(post_delete, sender=BaseRate)
def base_rate_deleted_refresh_cached_savings(sender, instance, **kwargs):
    _base_rate_changed(instance.client_type)


def _base_rate_changed(client_type):
    """Mark and schedule, without ever failing the rate change itself.

    A stale Saving column is a lesser fault than a product rate that will not
    save; a failure is logged, and `precompute_savings` repairs the column.
    """
    from .pricing_version import forget_pricing_version
    from .savings_refresh import base_rate_changed

    forget_pricing_version()
    try:
        with transaction.atomic():
            base_rate_changed(client_type)
    except Exception:
        logger.exception(
            "Could not mark cached savings stale after the %s base rate changed; "
            "run `manage.py precompute_savings`",
            client_type,
        )
