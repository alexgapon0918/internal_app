# =========================================================================
# PLACEHOLDER — COUNSEL WORDING REQUIRED.
#
# Seeds lead_consent_texts with the three DRAFT texts the front ends render
# today, so their records can be stored and checked. Every row is
# approved=False. None of them can authorize a dashboard soft pull (that path
# requires approved=True, unless ALLOW_UNAPPROVED_CONSENT_TEXT is set in a test
# environment). Lead consents are recorded against them as shown, approved or
# not -- the record proves what the consumer saw.
#
# When counsel's wording arrives: add it as a NEW version (new migration or
# admin insert) with its own hash, approve it with LeadConsentText.approve(),
# and ship the front ends with that version. Never edit these rows; the
# triggers in 0057 refuse it.
#
# Templates are byte-for-byte the front-end strings; seed_texts() fails the
# migration if a copy drifted.
# =========================================================================

from django.db import migrations

# The rows live in sales_app/consent_texts.py so tests can re-seed them after a
# TransactionTestCase flush (the CI database is kept between runs).
from sales_app.consent_texts import PLACEHOLDER_TEXTS, seed_texts


def seed(apps, schema_editor):
    seed_texts(apps.get_model("sales_app", "LeadConsentText"), PLACEHOLDER_TEXTS)


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0057_consent_ledger"),
    ]

    operations = [
        # No reverse: the rows are append-only (0057's trigger refuses
        # DELETE), and reversing 0057 drops the table anyway.
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
