"""
Test runner for sales_app.

Two things the stock DiscoverRunner cannot do on its own:

1. Build a test database from nothing. Five sales_app models are
   ``managed = False`` and several migrations are raw SQL against their tables
   (0005 does ``ALTER TABLE financial_status ...``), so a plain ``migrate`` on
   an empty database fails with ``relation "financial_status" does not exist``.
   While the runner sets the databases up, a ``pre_migrate`` hook creates those
   tables first -- the same thing ``manage.py create_unmanaged_tables`` does by
   hand -- so ``manage.py test`` works on a brand-new Postgres with no
   bootstrap step. It only ever does this on a local host (127.0.0.1, a Docker
   container, a CI service container); on any other host it does nothing.

2. Keep the database between runs by default (``keepdb``), so a local run does
   not rebuild every migration each time. Set ``CI_FRESH_DB=1`` to build a
   fresh database and destroy it afterwards instead; CI does this, against a
   throwaway ``postgres:16`` service container.
"""

import os

from django.db import connections
from django.db.models.signals import pre_migrate
from django.test.runner import DiscoverRunner

_DISPATCH_UID = "sales_app.test_runner.create_unmanaged_tables"


def _create_unmanaged_tables(sender, using, **kwargs):
    if sender.label != "sales_app":
        return
    from sales_app.management.commands.create_unmanaged_tables import (
        create_unmanaged_tables,
        is_local,
    )

    connection = connections[using]
    if is_local(connection):
        create_unmanaged_tables(connection)


def fresh_db_requested():
    return os.environ.get("CI_FRESH_DB") == "1"


class PreserveDBTestRunner(DiscoverRunner):
    """keepdb by default; a fresh database when CI_FRESH_DB=1."""

    def __init__(self, *args, **kwargs):
        if not fresh_db_requested():
            kwargs["keepdb"] = True
        super().__init__(*args, **kwargs)

    def setup_databases(self, **kwargs):
        pre_migrate.connect(_create_unmanaged_tables, dispatch_uid=_DISPATCH_UID)
        try:
            return super().setup_databases(**kwargs)
        finally:
            pre_migrate.disconnect(dispatch_uid=_DISPATCH_UID)


# Every product has a base_rates row in production (the Base Rates page sets
# them). The data migrations seed only some of them (dscr, conventional,
# purchase, heloc, cashout_general), and a TransactionTestCase's flush wipes
# even those. Until 2026-10-19 that did not matter: a product with no row was
# silently priced at 6.75%. It is now a missing input -- the quote is
# unavailable (services.get_base_rate) -- so the suite seeds a row for every
# product, as production has, wherever one is missing. Tests about a missing
# base rate delete the row they need gone.
TEST_BASE_RATE = "0.06750"


def seed_test_base_rates(**kwargs):
    from decimal import Decimal

    from django.db import DatabaseError

    from sales_app.models import BaseRate

    try:
        for client_type, _label in BaseRate.LEVEL_CHOICES:
            BaseRate.objects.get_or_create(
                client_type=client_type, defaults={"base_rate": Decimal(TEST_BASE_RATE)}
            )
    except DatabaseError:
        pass  # the table is not there yet (mid-migrate); post_migrate runs again


class SeedBaseRatesMixin:
    def setup_databases(self, **kwargs):
        from django.db.models.signals import post_migrate

        # A flush (TransactionTestCase teardown) re-emits post_migrate.
        post_migrate.connect(seed_test_base_rates, dispatch_uid="seed_test_base_rates")
        result = super().setup_databases(**kwargs)
        seed_test_base_rates()
        return result


class PreserveDBTestRunner(SeedBaseRatesMixin, PreserveDBTestRunner):  # noqa: F811
    """PreserveDBTestRunner, with every product's base rate seeded."""
