"""Seed isa_test_db with a household covering all four ownership-chip states.

Creates users 9200 (John, primary) and 9201 (Jane, spouse), a linked
household, and four rows: borrower-only, spouse-only, a mortgage on both
reports, and an authorized-user card. Prints SESSION=<key> and URL=<path>.

See README.md for the dev-server command and the isa_test_db warnings.
"""
import os
import sys
from decimal import Decimal

import django

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO_ROOT)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "sales_app.settings")
django.setup()

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection
from django.db.models.signals import post_save
from django.utils import timezone
from importlib import import_module

from sales_app import signals as sa_signals
from sales_app.models import (
    FinancialStatus,
    Household,
    HouseholdMember,
    SoftPullEntry,
    Users,
)

# The savings receiver aborts the transaction on this minimal DB.
post_save.disconnect(
    sa_signals.financial_status_refresh_cached_savings, sender=FinancialStatus
)

IDS = (9200, 9201)

# managed = False models: Django never creates these, and migrate reports
# "no migrations to apply" while the tables are genuinely absent.
for m in apps.get_app_config("sales_app").get_models(include_auto_created=True):
    if not m._meta.managed and m._meta.db_table not in connection.introspection.table_names():
        with connection.schema_editor() as se:
            se.create_model(m)

SoftPullEntry.objects.filter(user_id__in=IDS).delete()
HouseholdMember.objects.filter(user_id__in=IDS).delete()
Household.objects.filter(members__isnull=True).delete()
FinancialStatus.objects.filter(user_id__in=IDS).delete()
Users.objects.filter(user_id__in=IDS).delete()

fin = {}
for user_id, first in ((9200, "John"), (9201, "Jane")):
    Users.objects.create(user_id=user_id, first_name=first, last_name="Smith")
    fs = FinancialStatus.objects.create(
        user_id=user_id,
        created_at="2026-07-30",
        new_term_with_goodloan=360,
        level=1,
        # calculate_ltv divides by home price with no zero guard, so the page
        # 500s unless these carry real values.
        home_market_value=400000,
        purchase_price=400000,
        mortgage_overall_balance=200000,
        mortgage_monthly_payment=1500,
        mortgage_current_rate=6.5,
        mortgage_term_length=360,
    )
    fin[user_id] = fs.financial_status_id

household = Household.objects.create()
for user_id, role in ((9200, "primary"), (9201, "spouse")):
    HouseholdMember.objects.create(
        household=household,
        user_id=user_id,
        role=role,
        link_source="manual_seed",
        linked_at=timezone.now(),
    )


def spe(user_id, category, lender, bal, pmt, **kw):
    SoftPullEntry.objects.create(
        user_id=user_id,
        user_fin_id=fin[user_id],
        category=category,
        lender=lender,
        balance_amount=Decimal(bal),
        payment_amount=Decimal(pmt),
        flag_for_including=True,
        source="prefi",
        **kw,
    )


# BORROWER: only on John's report
spe(9200, "revolving", "DISCOVER CARD", "9981.00", "200.00")
# SPOUSE: only on Jane's report
spe(9201, "revolving", "CITICARDS CBNA", "37881.00", "3479.00")
# JOINT: same mortgage on both reports, merged and counted once. Deliberately
# unequal balances -- the pulls happen days apart, and the "each report" line
# exists to show a rep that disagreement.
spe(9200, "mortgage", "LOANCARE SERVICING C", "302302.00", "2310.00")
spe(9201, "mortgage", "LOANCARE SERVICING C", "298450.00", "2310.00")
# SPOUSE + AUTH USER
spe(
    9201,
    "revolving",
    "APPLE CARD - GS BANK",
    "6664.00",
    "200.00",
    account_responsibility="A",
)

user = get_user_model().objects.get(username="prefitest")
engine = import_module(settings.SESSION_ENGINE)
s = engine.SessionStore()
s["_auth_user_id"] = str(user.pk)
s["_auth_user_backend"] = "django.contrib.auth.backends.ModelBackend"
s["_auth_user_hash"] = user.get_session_auth_hash()
device = user.totpdevice_set.filter(confirmed=True).first()
s["otp_device_id"] = f"{device.__class__.__module__}.{device.__class__.__name__}/{device.id}"
s.create()

print(f"SESSION={s.session_key}")
print(f"URL=/household/{household.id}/")
