import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0051_financial_status_heloc_payment"),
    ]

    operations = [
        migrations.CreateModel(
            name="TitleCheckResolution",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("user_id", models.IntegerField(help_text="FK to users.user_id")),
                (
                    "financial_status_id",
                    models.IntegerField(
                        blank=True,
                        help_text="The financial_status row the check read.",
                        null=True,
                    ),
                ),
                ("check_key", models.CharField(max_length=64)),
                ("fingerprint", models.CharField(max_length=16)),
                (
                    "action",
                    models.CharField(
                        choices=[
                            ("use_title", "Used the title value"),
                            ("keep_file", "Kept the file value"),
                            ("acknowledged", "Acknowledged"),
                        ],
                        max_length=20,
                    ),
                ),
                ("title_value", models.TextField(blank=True, default="")),
                ("file_value", models.TextField(blank=True, default="")),
                ("note", models.TextField(blank=True, default="")),
                ("resolved_by", models.CharField(max_length=150)),
                ("resolved_at", models.DateTimeField(default=django.utils.timezone.now)),
            ],
            options={
                "db_table": "title_check_resolutions",
                "managed": True,
                "indexes": [
                    models.Index(
                        fields=["user_id", "check_key"], name="idx_title_check_user_key"
                    )
                ],
            },
        ),
    ]
