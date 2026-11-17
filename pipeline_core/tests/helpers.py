"""Builders for pipeline_core tests. Made-up people only."""

from datetime import date
from itertools import count

from django.contrib.auth import get_user_model
from django.utils import timezone

from pipeline_core.models import Household, HouseholdMembership, Person
from pipeline_core.services import open_opportunity
from pipeline_core.stages import Source

_seq = count(1)


def make_user(username=None, **extra):
    username = username or f"user{next(_seq)}"
    return get_user_model().objects.create_user(username=username, **extra)


def make_role(role, username=None, **fields):
    """An InternalUser with a sales_app PlatformRole."""
    from sales_app.models import PlatformRole

    user = make_user(username)
    PlatformRole.objects.create(
        user_id=user.pk, username=user.username, role=role, **fields
    )
    return user


def make_rep(broker_company, username=None, **fields):
    """A loan officer: InternalUser + BrokerRep + PlatformRole rep."""
    from sales_app.models import BrokerRep, PlatformRole

    user = make_role(PlatformRole.REP, username)
    fields.setdefault("nmls_id", f"T{user.pk}")
    fields.setdefault("licensed_states", ["FL"])
    rep = BrokerRep.objects.create(
        user_id=user.pk,
        username=user.username,
        broker_company=broker_company,
        **fields,
    )
    return user, rep


def make_ae(lender, *companies):
    from sales_app.models import AccountExecutive, AEAssignment, PlatformRole

    user = make_role(PlatformRole.AE)
    ae = AccountExecutive.objects.create(
        user_id=user.pk, username=user.username, lender=lender
    )
    for company in companies:
        AEAssignment.objects.create(account_executive=ae, broker_company=company)
    return user


def make_client(state="FL", level=3, fs=True, **fs_fields):
    """A legacy users row, and optionally its financial_status row."""
    from sales_app.models import FinancialStatus, Users

    n = next(_seq)
    client = Users.objects.create(
        first_name="Test",
        last_name=f"Client {n}",
        email=f"pipeline-test-{n}@example.com",
        state=state,
    )
    if fs:
        FinancialStatus.objects.create(
            user_id=client.user_id,
            created_at=fs_fields.pop("created_at", date(2026, 1, 15)),
            new_term_with_goodloan=360,
            level=level,
            **fs_fields,
        )
    return client


def make_opportunity(
    owner=None, broker_company=None, lender=None, product=None, at=None
):
    """A household of one with an opportunity at Opportunity created."""
    client = make_client()
    person = Person.objects.create(legacy_user_id=client.user_id)
    household = Household.objects.create()
    HouseholdMembership.objects.create(
        household=household,
        person=person,
        role="primary",
        source=HouseholdMembership.Source.SINGLETON,
    )
    return open_opportunity(
        household=household,
        primary_person=person,
        owner=owner,
        broker_company=broker_company,
        lender=lender,
        product=product,
        source=Source.SALES_APP,
        event_id=f"test:created:{next(_seq)}",
        occurred_at=at or timezone.now(),
    )
