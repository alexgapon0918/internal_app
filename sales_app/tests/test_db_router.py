"""AuthRouter must not block sales_app's own migrations.

Written after `sqlmigrate sales_app 0023` rendered "(no-op)" against
production: allow_migrate returned False for every non-auth app on the
default database, so `migrate` would have recorded 0023 and 0024 as applied
while creating none of the three tables. The failure is silent -- Django
reports success -- and invisible to the rest of the suite, because settings
set DATABASE_ROUTERS = [] under TESTING. So the router is exercised directly
here rather than through a migration.
"""

from django.apps import apps
from django.test import SimpleTestCase

from routers.db_router import AuthRouter


class NoCrossDatabaseRelationTests(SimpleTestCase):
    """sales_app tables may not hold a database-level FK to an auth table.

    `default` is the `goodloan` database; every app in route_app_labels lives
    in `django-internal-users`, a SEPARATE database on the same server.
    PostgreSQL cannot enforce a foreign key across two databases, so such a
    field renders as `REFERENCES internal_user (...)` in a migration that then
    fails on production with `relation "internal_user" does not exist`.

    The suite cannot catch this by running the migration: under TESTING,
    `default` and `for_auth` are the SAME database and DATABASE_ROUTERS is
    empty, so the constraint resolves happily and the migration passes. The
    model metadata is therefore checked directly.

    Found 2026-08-20, when `0027_elementix_prospect` -- 220 tests green, CI
    green -- could not be applied to production at all. Record the acting
    staff member the way the rest of this schema already does: a username
    string, as in `prefi_prequalifications.requested_by` and
    `household_members.linked_by`.
    """

    def test_no_sales_app_model_relates_to_an_auth_database_model(self):
        offenders = []
        for model in apps.get_app_config("sales_app").get_models():
            for field in model._meta.get_fields():
                remote = getattr(field, "remote_field", None)
                if not remote or not getattr(field, "concrete", False):
                    continue
                if not getattr(field, "db_constraint", True):
                    continue  # no database-level constraint, so no cross-db FK
                target = remote.model
                if target._meta.app_label in AuthRouter.route_app_labels:
                    offenders.append(
                        f"{model._meta.object_name}.{field.name} -> "
                        f"{target._meta.app_label}.{target._meta.object_name}"
                    )
        self.assertEqual(
            offenders,
            [],
            "These fields create a foreign key into the auth database, which "
            "cannot be applied to production: " + ", ".join(offenders),
        )


class AllowMigrateTests(SimpleTestCase):
    def setUp(self):
        self.router = AuthRouter()

    def test_sales_app_may_migrate_on_the_default_database(self):
        """The regression. False here makes every sales_app migration a no-op."""
        self.assertTrue(self.router.allow_migrate("default", "sales_app"))

    def test_sales_app_may_not_migrate_on_the_auth_database(self):
        self.assertFalse(self.router.allow_migrate("for_auth", "sales_app"))

    def test_auth_apps_migrate_only_on_the_auth_database(self):
        for app_label in sorted(AuthRouter.route_app_labels):
            self.assertTrue(self.router.allow_migrate("for_auth", app_label), app_label)
            self.assertFalse(self.router.allow_migrate("default", app_label), app_label)
