# Reconcile users.primary_user_id, which exists on production but in no
# migration -- so a fresh database (CI, a new laptop) does not have it.
#
# THE GAP. The pipeline marks merged duplicate people by setting
# users.primary_user_id on the stale row. The column is deliberately NOT on the
# Users model: _user_positional_data builds a positional data[] contract that
# adding a field would shift. 0020_reconcile_unmanaged_tables only adds columns
# the *model* declares, so unlike cognito_sub this one can never self-heal
# there -- it needs its own migration.
#
# It stayed invisible because every long-lived database already had the column,
# hand-patched. It surfaced on PR #299: screen_pop filters `primary_user_id IS
# NULL` to avoid popping the stale half of a merged pair, and all 15 of its
# tests errored on a fresh CI database with:
#
#   django.db.utils.ProgrammingError: column "primary_user_id" does not exist
#
# WHY THIS IS SAFE ON PRODUCTION. Verified read-only 2026-08-25: prod already
# has the column (integer, nullable, 1,131 rows set) and the FK
# users_primary_user_id_fkey. Both statements are therefore no-ops there. On
# PostgreSQL 11+ ADD COLUMN without a default is metadata-only -- no table
# rewrite and no long lock on 225k rows.
#
# The FK is included rather than just the bare column so a fresh database
# matches production's ON DELETE SET NULL behaviour; without it, deleting a
# client behaves differently in tests than it does in prod.
#
# RunSQL rather than AddField: Users is managed=False and AddField would mutate
# migration state, making Django believe it owns the table. Same reasoning as
# 0020.
#
# Irreversible on purpose -- dropping the column would destroy the only record
# of which prospects are merged duplicates.

from django.db import migrations


FORWARD = r"""
ALTER TABLE users ADD COLUMN IF NOT EXISTS "primary_user_id" integer NULL;

-- Postgres has no ADD CONSTRAINT IF NOT EXISTS, hence the guard.
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conrelid = 'users'::regclass
      AND conname = 'users_primary_user_id_fkey'
  ) THEN
    ALTER TABLE users
      ADD CONSTRAINT users_primary_user_id_fkey
      FOREIGN KEY (primary_user_id) REFERENCES users(user_id)
      ON DELETE SET NULL;
  END IF;
END $$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("sales_app", "0029_users_phone_index"),
    ]

    operations = [
        migrations.RunSQL(sql=FORWARD, reverse_sql=migrations.RunSQL.noop),
    ]
