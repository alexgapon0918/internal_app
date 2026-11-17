"""Automatic soft pulls: the ones nobody clicked.

When the lien reconciliation or the confidence score is unsure, it may ask for
a fresh credit file. Salvador, 2026-10-26: that pull runs only for a client
whose consent basis (ClientConsentBasis) is Portfolio -- permissible purpose
through servicing rights -- or Opted-in lead, with the written consent's
version and date on file. Anyone else gets a rep task and no pull.

Every automatic trigger calls request_automatic_soft_pull. Nothing else may
reach Pre-Fi without a rep or the client asking.
"""

import logging

from decouple import config
from django.utils import timezone

from sales_app.models import (
    ClientConsentBasis,
    ClientOwner,
    SoftPullConsentTask,
    Users,
)

logger = logging.getLogger(__name__)


def request_automatic_soft_pull(user_id, *, reason):
    """Pull this client's credit file automatically, if their consent allows.

    `reason` names the trigger (e.g. "lien_reconciliation"); it goes on the
    rep task and on the prefi row's requested_by.

    Returns what happened: "task" (no consent basis: a rep task is open and
    nothing was pulled), "not_configured", "missing_fields", "ambiguous_file",
    "in_progress", "cooldown", "failed" or "pulled". Only "pulled" and
    "failed" reached the vendor.
    """
    from sales_app import views

    basis = ClientConsentBasis.for_user(user_id)
    if not basis.allows_automatic_pull:
        open_consent_task(user_id, reason)
        return "task"

    # Pre-Fi requires a ConsentIP on every request, and an automatic pull has
    # no person in front of it. Unset means no pull: never invent an address.
    consent_ip = config("AUTO_SOFT_PULL_CONSENT_IP", default="")
    if not consent_ip:
        logger.warning("automatic soft pull for %s skipped: no consent IP set", user_id)
        return "not_configured"

    lead = Users.objects.filter(user_id=user_id).first()
    if lead is None or views._prefi_missing_fields(lead):
        return "missing_fields"
    # The rows are written with nobody reviewing them, so a file whose write
    # would land on a row the portal does not show is refused before billing.
    if views._financial_status_is_ambiguous(lead):
        return "ambiguous_file"

    def pull_member(member_id, consent_dt):
        pull = views._run_prefi_pull(
            lead,
            requested_by=f"auto:{reason}"[:254],
            consent_ip=consent_ip,
            # An opted-in lead's consent date is when they signed, as Quick
            # Register sends the borrower's authorization date.
            consent_dt=(
                timezone.localtime(basis.consent_date)
                if basis.consent_date
                else consent_dt
            ),
            disclaimer_version=basis.consent_version or basis.basis,
        )
        if pull.error is None:
            try:
                views._persist_client_rows(member_id, pull.rows)
            except Exception:
                # Billed already; the prefi row and cooldown stand, the file
                # is untouched (all-or-nothing) and the log says why.
                logger.exception("automatic soft pull write failed for %s", member_id)
        return pull

    admission = views._admit_household_pull(user_id, [user_id], pull_member)
    if admission.status != "admitted":
        return admission.status
    return "failed" if admission.pulls[user_id].error else "pulled"


def open_consent_task(user_id, reason):
    """The client's open consent task, created if there is none."""
    owner = (
        ClientOwner.objects.filter(user_id=user_id)
        .values_list("owner_username", flat=True)
        .first()
    )
    task, _ = SoftPullConsentTask.objects.get_or_create(
        user_id=user_id,
        resolved_at=None,
        defaults={"reason": reason[:64], "owner_username": owner or ""},
    )
    return task
