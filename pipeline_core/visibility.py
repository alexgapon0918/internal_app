"""Households and clients a user may see, derived from sales_app.org_scope.

No role rules live here. org_scope.visible_opportunities() decides which
opportunities a user sees; this module follows those opportunities to their
households and to the legacy users rows behind them.

A lender's rows that are not yet submitted to them come back from org_scope
flagged `borrower_redacted`. They are dropped here, so a client list built on
this module never names a borrower before submission (GV-11, until counsel
answers GV-19). Counts of those files come from org_scope directly.

No role, no clients (Salvador, 2026-10-22): a login with no PlatformRole sees
nothing, a Django superuser included. org_scope enforces that; this module
adds nothing to it.
"""

from pipeline_core.models import Household, HouseholdMembership, Opportunity, Person
from sales_app.org_scope import REDACTED_FIELD, visible_opportunities


def scoped_opportunities(user, qs=None):
    """org_scope.visible_opportunities() over Opportunity rows."""
    base = Opportunity.objects.all() if qs is None else qs
    return visible_opportunities(user, base)


def nameable_opportunities(user):
    """The opportunities whose borrower this user may see by name."""
    scoped = scoped_opportunities(user)
    if scoped.redact_borrower:
        return scoped.qs.filter(**{REDACTED_FIELD: False})
    return scoped.qs


def visible_households(user, qs=None):
    base = Household.objects.all() if qs is None else qs
    return base.filter(pk__in=nameable_opportunities(user).values("household_id"))


def visible_client_ids(user):
    """legacy users.user_id of every active member of a nameable household."""
    people = HouseholdMembership.objects.filter(
        left_at__isnull=True,
        household_id__in=nameable_opportunities(user).values("household_id"),
    ).values("person_id")
    return Person.objects.filter(
        pk__in=people, legacy_user_id__isnull=False
    ).values_list("legacy_user_id", flat=True)


def visible_clients(user, qs=None):
    from sales_app.models import Users

    base = Users.objects.all() if qs is None else qs
    return base.filter(user_id__in=visible_client_ids(user))
