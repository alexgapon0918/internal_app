"""Seed isa_test_db for the bulk-paste browser tests.

Creates a FinancialStatus for client 154, three saved revolving
SoftPullEntry rows and one installment row the paste never mentions, then
mints a pre-verified session for `prefitest` (skipping 2FA).

Prints SESSION=<key> for the Playwright drivers to consume. Run it fresh
before each test so every run starts from a known row count. See README.md.
"""
import os
import sys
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
from importlib import import_module

from sales_app import signals as sa_signals
from sales_app.models import FinancialStatus, SoftPullEntry

# The savings receiver aborts the transaction on this minimal DB.
post_save.disconnect(
    sa_signals.financial_status_refresh_cached_savings, sender=FinancialStatus
)

USER_ID = 154

# managed = False models: Django never creates these, and migrate reports
# "no migrations to apply" while the tables are genuinely absent.
for m in apps.get_app_config("sales_app").get_models(include_auto_created=True):
    if not m._meta.managed and m._meta.db_table not in connection.introspection.table_names():
        with connection.schema_editor() as se:
            se.create_model(m)

SoftPullEntry.objects.filter(user_id=USER_ID).delete()
FinancialStatus.objects.filter(user_id=USER_ID).delete()

fs = FinancialStatus.objects.create(
    user_id=USER_ID,
    created_at="2026-07-30",
    new_term_with_goodloan=360,
    level=1,
    # calculate_ltv divides by home price with no zero guard, so the soft-pull
    # page 500s unless these carry real values.
    home_market_value=400000,
    purchase_price=400000,
    mortgage_overall_balance=200000,
    mortgage_monthly_payment=1500,
    mortgage_current_rate=6.5,
    mortgage_term_length=360,
)

# Three saved revolving rows, as a prior Pre-Fi pull would have left them.
for lender, bal, pmt, token in [
    ("LENDER ALPHA", 1000, 50, "tok-alpha"),
    ("LENDER BRAVO", 2000, 60, "tok-bravo"),
    ("LENDER CHARLIE", 3000, 70, "tok-charlie"),
]:
    SoftPullEntry.objects.create(
        user_id=USER_ID,
        user_fin_id=fs.financial_status_id,
        category="revolving",
        lender=lender,
        balance_amount=bal,
        payment_amount=pmt,
        flag_for_including=True,
        source="prefi",
        client_token=token,
    )

# An installment row the paste never mentions. A revolving-only paste must
# leave it alone -- the replace has to be category-scoped, not global.
SoftPullEntry.objects.create(
    user_id=USER_ID,
    user_fin_id=fs.financial_status_id,
    category="installment",
    lender="UNTOUCHED INSTALLMENT",
    balance_amount=5000,
    payment_amount=100,
    flag_for_including=True,
    source="prefi",
    client_token="tok-installment",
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

revolving = SoftPullEntry.objects.filter(user_id=USER_ID, category="revolving")
print(f"SESSION={s.session_key}")
print(f"SEEDED_ROWS={revolving.count()}")
print("SEEDED_TOTAL=" + str(sum(r.balance_amount for r in revolving)))
