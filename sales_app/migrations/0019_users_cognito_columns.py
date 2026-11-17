# Hand-written. Adds two columns the Users MODEL has always declared but that
# NO migration ever created.
#
# `Users` is managed=False, so Django never syncs `users` -- it neither creates
# the table nor alters it. `cognito_sub` and `cognito_username` were added to
# sales_app/models.py without any accompanying DDL, so every database holding a
# `users` table drifted independently and nothing detected it:
#
#   production            HAS both columns   (added by hand at some point)
#   the CI test database  had NEITHER
#
# That stayed invisible until 2026-08-06, when CI went from running one test
# module to twenty-one. Any test that writes a Users row then died with
#   ProgrammingError: column "users.cognito_sub" does not exist
# -- 163 errors, and the failure was in the ENVIRONMENT, not the code.
#
# RunSQL rather than AddField, because AddField would also mutate migration
# state for a managed=False model and make Django believe it owns a table it
# does not. This only reconciles the DDL.
#
# IF NOT EXISTS makes it idempotent, which is what lets one migration fix every
# environment: it creates the columns where they are missing and is a no-op on
# production, which already has them.
#
# Irreversible on purpose. Dropping these columns would destroy real Cognito
# identifiers on production, and no rollback of this feature needs that.

from django.db import migrations

FORWARD = """
ALTER TABLE users ADD COLUMN IF NOT EXISTS cognito_sub      varchar(255) NULL;
ALTER TABLE users ADD COLUMN IF NOT EXISTS cognito_username varchar(255) NULL;
"""


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0018_adverse_credit"),
    ]

    operations = [
        migrations.RunSQL(
            sql=FORWARD,
            reverse_sql=migrations.RunSQL.noop,
        ),
    ]
