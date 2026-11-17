# =========================================================================
# PLACEHOLDER — COUNSEL WORDING REQUIRED (counsel question 16).
#
# Seeds lead_consent_texts with the DRAFT rep attestation Quick Register
# renders when QUICK_REGISTER_ATTESTED_CONSENT is on. approved=False: a
# rep-attested pull refuses an unapproved text (unless
# ALLOW_UNAPPROVED_CONSENT_TEXT is set in a test environment), so even with
# the setting on, nothing is pulled until counsel approves wording.
#
# Superseded by 0062 (rep-attest-v1, approved after counsel cleared it). This
# row stays, unapproved and unused: the 0057 triggers refuse edits and deletes.
# =========================================================================

from django.db import migrations

# The row lives in sales_app/consent_texts.py so tests can re-seed it after a
# TransactionTestCase flush (the CI database is kept between runs).
from sales_app.consent_texts import REP_ATTESTATION_DRAFT_TEXTS, seed_texts


def seed(apps, schema_editor):
    seed_texts(
        apps.get_model("sales_app", "LeadConsentText"), REP_ATTESTATION_DRAFT_TEXTS
    )


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0060_quick_register"),
    ]

    operations = [
        # Reverse is a no-op: the row is append-only (0057 triggers), and a
        # consent record may already point at it.
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
