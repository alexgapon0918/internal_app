"""The elementix_prospect capture table.

RENUMBERED 0023 -> 0027 on 2026-08-19. This branch was cut from `main`, which
never received the EXSTNGIMPL-315 migrations -- those went to `beanstalk`, and
`beanstalk` is what deploys. Both branches therefore grew a 0023 on top of
0022, and merging them gave Django two leaf nodes: "Conflicting migrations
detected; multiple leaf nodes in the migration graph", which breaks `migrate`
and `showmigrations` outright rather than merely looking untidy.

REWRITTEN 2026-08-20, before ever being applied anywhere. `created_by` was a
ForeignKey to AUTH_USER_MODEL, which rendered as

    ALTER TABLE "elementix_prospects" ADD CONSTRAINT ...
        FOREIGN KEY ("created_by_id") REFERENCES "internal_user" ("id")

and `internal_user` is not in this database. `default` is `goodloan`; the auth
apps are routed to `django-internal-users`, a separate database on the same
server, and PostgreSQL cannot enforce a foreign key across the two. Applying
it to production would have failed with `relation "internal_user" does not
exist`. The suite never caught it because TESTING points both aliases at one
database and empties DATABASE_ROUTERS.

`created_by` is now a username string, matching
`prefi_prequalifications.requested_by` and `household_members.linked_by`.
Rewriting rather than adding an AlterField is safe: this migration has never
been applied anywhere -- verified against production on 2026-08-20, where the
last applied sales_app migration is 0026 and `elementix_prospects` does not
exist.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0026_field_provenance_row_scope"),
    ]

    operations = [
        migrations.CreateModel(
            name="ElementixProspect",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                (
                    "elementix_person_id",
                    models.CharField(
                        help_text="Elementix person UUID. The idempotency key for capture.",
                        max_length=64,
                        unique=True,
                    ),
                ),
                ("name", models.CharField(max_length=200)),
                ("state", models.CharField(blank=True, max_length=2, null=True)),
                (
                    "current_exposure",
                    models.DecimalField(
                        blank=True,
                        decimal_places=2,
                        help_text="Unsatisfied loan total at capture time, per Elementix.",
                        max_digits=14,
                        null=True,
                    ),
                ),
                ("mortgage_count", models.IntegerField(blank=True, null=True)),
                ("ownership_count", models.IntegerField(blank=True, null=True)),
                (
                    "entity_names",
                    models.JSONField(
                        default=list,
                        help_text="Linked entity names as at capture time.",
                    ),
                ),
                (
                    "contact_unlocked",
                    models.BooleanField(
                        default=False,
                        help_text="Stays False. Unlocking costs a credit and this vendor supplies no DNC, TCPA or line-type data, so it is a compliance decision rather than a button. No code here sets this True.",
                    ),
                ),
                (
                    "created_by",
                    models.CharField(
                        help_text="Username of the rep who captured this investor.",
                        max_length=254,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={
                "db_table": "elementix_prospects",
                "managed": True,
                "indexes": [
                    models.Index(fields=["created_at"], name="idx_elx_prospect_created")
                ],
            },
        ),
    ]
