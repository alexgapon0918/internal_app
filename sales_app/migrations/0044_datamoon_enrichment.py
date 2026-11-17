from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0043_elementix_prospect_promotion"),
    ]

    # Hand-written. `makemigrations` also wants a state-only
    # CreateModel(FhaCalculation, managed=False) for pre-existing drift
    # unrelated to this work -- 0043 refused to carry it for the same reason
    # and that refusal is why `makemigrations --check` is already dirty here.
    # This migration is applied to production BY HAND, so it must describe
    # only what it actually does.

    operations = [
        migrations.CreateModel(
            name="DataMoonEnrichment",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                (
                    "user_id",
                    models.IntegerField(help_text="FK to users.user_id"),
                ),
                ("looked_up_at", models.DateTimeField(auto_now_add=True)),
                (
                    "looked_up_by",
                    models.CharField(
                        help_text=(
                            "Username of the rep who ran the lookup. A STRING, not a "
                            "ForeignKey -- internal_user lives in the "
                            "django-internal-users database, so Postgres cannot "
                            "enforce a FK to it from goodloan."
                        ),
                        max_length=254,
                    ),
                ),
                (
                    "outcome",
                    models.CharField(
                        choices=[
                            ("matched", "Matched"),
                            ("no_match", "No match"),
                            ("identity_rejected", "Identity rejected"),
                        ],
                        max_length=20,
                    ),
                ),
                (
                    "fields",
                    models.JSONField(
                        blank=True,
                        default=dict,
                        help_text=(
                            "Exactly what mapping.enrichment_fields() returned. "
                            "Allowlisted only."
                        ),
                    ),
                ),
                (
                    "dnc",
                    models.JSONField(
                        blank=True,
                        default=list,
                        help_text="Numbers the vendor flags Do-Not-Call.",
                    ),
                ),
                (
                    "matched_first_name",
                    models.CharField(
                        blank=True,
                        default="",
                        help_text=(
                            "The first name the vendor returned. Recorded to audit "
                            "the identity guard; never shown to a rep."
                        ),
                        max_length=100,
                    ),
                ),
            ],
            options={
                "db_table": "datamoon_enrichments",
                "managed": True,
            },
        ),
        migrations.AddIndex(
            model_name="datamoonenrichment",
            index=models.Index(
                fields=["user_id", "-looked_up_at"], name="idx_datamoon_user_recent"
            ),
        ),
    ]
