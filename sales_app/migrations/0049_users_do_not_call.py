# EXSTNGIMPL-265 item 1: users.do_not_call, set when GHL reports a DND tag.
#
# RunSQL, not AddField. `Users` is managed=False, so an AddField operation
# mutates migration state while emitting NO DDL -- the column would be missing
# from every database while Django believed it existed. That is exactly how the
# FhaCalculation UFMIP/MIP columns went absent. Same approach as
# 0020_reconcile_unmanaged_tables and 0022_heloc_balance.
#
# IF NOT EXISTS so this is safe to re-run and safe to apply by hand to prod
# ahead of, or behind, the deploy.

from django.db import migrations

FORWARD = """
ALTER TABLE users
    ADD COLUMN IF NOT EXISTS "do_not_call" boolean NOT NULL DEFAULT false;
"""

# Reversible on purpose: this ships a flag, and a bad rollout should be
# undoable without hand-written SQL at the worst moment.
REVERSE = """
ALTER TABLE users DROP COLUMN IF EXISTS "do_not_call";
"""


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0048_va_funding_fee_fields"),
    ]

    operations = [
        migrations.RunSQL(sql=FORWARD, reverse_sql=REVERSE),
    ]
