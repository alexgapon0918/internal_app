# ISA-10: opaque sign-in links for mailers. See PortalLinkToken and
# sales_app/portal_links.py.
#
# A new table this application owns, so a plain CreateModel. Nothing reads it
# until a mail run mints links, and the sign-in side (lambdas go_lander_auth)
# reads it directly, so its DB role needs SELECT and UPDATE(used_at) on it.
#
# Hand-applied to production; deploy never runs migrate. Until it is, the two
# mailer commands fail at their first insert rather than printing a link.

import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0062_quick_register_counsel_cleared"),
    ]

    operations = [
        migrations.CreateModel(
            name="PortalLinkToken",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                (
                    "token_hash",
                    models.CharField(
                        help_text="Hex sha256 of the token printed on the mailer. Never the token itself.",
                        max_length=64,
                        unique=True,
                    ),
                ),
                ("user_id", models.IntegerField(help_text="FK to users.user_id")),
                (
                    "purpose",
                    models.CharField(
                        choices=[("signin", "Start OTP sign-in")],
                        default="signin",
                        max_length=20,
                    ),
                ),
                (
                    "batch",
                    models.CharField(
                        blank=True,
                        default="",
                        help_text="Mail run that minted this token, so a whole run can be revoked at once.",
                        max_length=100,
                    ),
                ),
                (
                    "created_by",
                    models.CharField(blank=True, default="", max_length=150),
                ),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("expires_at", models.DateTimeField()),
                ("used_at", models.DateTimeField(blank=True, null=True)),
                ("revoked_at", models.DateTimeField(blank=True, null=True)),
            ],
            options={
                "db_table": "portal_link_tokens",
                "managed": True,
                "indexes": [
                    models.Index(fields=["user_id"], name="idx_portal_link_user"),
                    models.Index(fields=["batch"], name="idx_portal_link_batch"),
                ],
            },
        ),
    ]
