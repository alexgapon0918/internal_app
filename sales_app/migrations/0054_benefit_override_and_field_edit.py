import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0053_heloc_base_rate"),
    ]

    operations = [
        migrations.CreateModel(
            name="SoftPullBenefitOverride",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("user_id", models.IntegerField(help_text="FK to users.user_id")),
                (
                    "benefit_key",
                    models.CharField(
                        choices=[
                            ("term_reduction", "Time Savings"),
                            ("payment_reduction", "Payment Reduction"),
                            ("rate_reduction", "Rate Reduction"),
                            ("tax_difference", "Tax Difference"),
                        ],
                        max_length=32,
                    ),
                ),
                ("value", models.DecimalField(decimal_places=2, max_digits=14)),
                ("set_by", models.CharField(max_length=150)),
                ("set_at", models.DateTimeField(default=django.utils.timezone.now)),
            ],
            options={
                "db_table": "soft_pull_benefit_overrides",
                "managed": True,
                "constraints": [
                    models.UniqueConstraint(
                        fields=("user_id", "benefit_key"),
                        name="uniq_benefit_override_user_key",
                    )
                ],
            },
        ),
        migrations.CreateModel(
            name="ClientFieldEdit",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("user_id", models.IntegerField(help_text="FK to users.user_id")),
                (
                    "financial_status_id",
                    models.IntegerField(
                        blank=True,
                        help_text="The financial_status row written, when the field lives there.",
                        null=True,
                    ),
                ),
                ("field_key", models.CharField(max_length=64)),
                ("old_value", models.TextField(blank=True, default="")),
                ("new_value", models.TextField(blank=True, default="")),
                ("note", models.TextField(blank=True, default="")),
                ("screen", models.CharField(default="soft_pull", max_length=32)),
                ("edited_by", models.CharField(max_length=150)),
                ("edited_at", models.DateTimeField(default=django.utils.timezone.now)),
            ],
            options={
                "db_table": "client_field_edits",
                "managed": True,
                "indexes": [
                    models.Index(
                        fields=["user_id", "edited_at"], name="idx_field_edit_user_at"
                    )
                ],
            },
        ),
    ]
