"""Create the ``managed = False`` tables on a local development database.

Five sales_app models are ``managed = False`` (``users``, ``financial_status``,
``cpi_data``, ``financial_metrics``, ``fha_calculations``). In production those
tables are owned by the data pipeline, not by Django, so ``migrate`` never
creates them and reports "No migrations to apply" while they are genuinely
absent.

That matters on a fresh local database for two reasons:

* several migrations are raw ``RunSQL`` against those tables (0005 does
  ``ALTER TABLE financial_status ADD COLUMN IF NOT EXISTS campaign_date``), so
  ``migrate`` fails outright with ``relation "financial_status" does not
  exist`` unless the tables are created first;
* the soft-pull page 500s as soon as a client has a ``FinancialStatus`` if
  ``fha_calculations`` / ``cpi_data`` are missing.

Run this BEFORE ``migrate`` on a new database. It is idempotent - existing
tables are left alone - and the migrations that touch these tables all use
``IF NOT EXISTS``, so creating them from the current model state is safe.

The test runner (``sales_app/test_runner.py``) calls
:func:`create_unmanaged_tables` itself, just before it migrates a new test
database, so ``manage.py test`` needs no separate bootstrap step.
"""

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db import connections

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0", "host.docker.internal", ""}


def is_local(connection):
    """True when the connection's HOST is this machine (or a local container)."""
    return (connection.settings_dict.get("HOST") or "").strip() in LOCAL_HOSTS


def create_unmanaged_tables(connection, dry_run=False):
    """Create every missing ``managed = False`` sales_app table on ``connection``.

    Returns ``(created, skipped)`` table names. Refuses a non-local host: on
    any shared database these tables belong to the data pipeline, and creating
    them by hand there would diverge from the real schema.
    """
    if not is_local(connection):
        host = connection.settings_dict.get("HOST")
        raise CommandError(
            f"Refusing to run against non-local host {host!r}. These tables are "
            f"owned by the data pipeline on any shared database; creating them "
            f"by hand there would diverge from the real schema."
        )

    existing = set(connection.introspection.table_names())
    unmanaged = [
        m
        for m in apps.get_app_config("sales_app").get_models(include_auto_created=True)
        if not m._meta.managed
    ]

    # Create referenced tables before the tables that point at them, so
    # foreign keys resolve (financial_status -> users).
    unmanaged.sort(key=lambda m: len([f for f in m._meta.fields if f.remote_field]))

    created, skipped = [], []
    for model in unmanaged:
        table = model._meta.db_table
        if table in existing:
            skipped.append(table)
            continue
        if dry_run:
            created.append(table)
            continue
        with connection.schema_editor() as schema_editor:
            schema_editor.create_model(model)
        created.append(table)
    return created, skipped


class Command(BaseCommand):
    help = "Create sales_app's managed=False tables (local development databases only)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--database",
            default="default",
            help="Database alias to create the tables in (default: 'default').",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would be created without creating anything.",
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        created, skipped = create_unmanaged_tables(
            connections[options["database"]], dry_run=dry_run
        )

        verb = "Would create" if dry_run else "Created"
        if created:
            self.stdout.write(
                self.style.SUCCESS(f"{verb}: {', '.join(sorted(created))}")
            )
        if skipped:
            self.stdout.write(f"Already present: {', '.join(sorted(skipped))}")
        if not created and not skipped:
            self.stdout.write("No unmanaged models found.")
