# Tradeline type + subcategory. See
# docs/superpowers/specs/2026-07-23-prefi-tradeline-taxonomy-design.md
#
# soft_pull_entries is created by raw SQL in 0003 and has NEVER been in
# Django's migration state, which is why 0014 had to hand-delete a spurious
# CreateModel for it. SeparateDatabaseAndState registers the table in state
# without touching the database, so the AddFields below can run normally.
#
# The state CreateModel mirrors soft_pull_entries as it EXISTS in the live DB
# (the 12 columns 0003 created), INCLUDING the five indexes and the check
# constraint that 0003's raw SQL never actually created. With
# database_operations=[] they stay state-only, so Django will believe they
# exist and never create them. That drift predates this migration; it is
# documented in the spec's Out of Scope rather than silently widened here.
#
# NO CHECK constraint on subcategory, deliberately -- unlike category (0013),
# its value space is vendor-defined and open. Enumerating it would make an
# unseen vendor string fail validation, and save_soft_pull_entry drops
# invalid rows silently.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0014_prefi_prequalification"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.CreateModel(
                    name="SoftPullEntry",
                    fields=[
                        ("id", models.BigAutoField(primary_key=True, serialize=False)),
                        ("user_id", models.IntegerField(help_text="FK to users.user_id")),
                        ("user_fin_id", models.IntegerField(blank=True, null=True, help_text="FK to financial_status.financial_status_id")),
                        ("category", models.CharField(max_length=20, choices=[
                            ("mortgage", "Mortgage"),
                            ("second_mortgage", "Second Mortgage"),
                            ("heloc", "HELOC"),
                            ("revolving", "Revolving"),
                            ("installment", "Installment"),
                            ("auto_loan", "Auto Loan"),
                            ("student_loan", "Student Loan"),
                        ])),
                        ("balance_amount", models.DecimalField(blank=True, decimal_places=2, max_digits=15, null=True, help_text="Current balance for this entry (nullable if only payment is known).")),
                        ("payment_amount", models.DecimalField(blank=True, decimal_places=2, max_digits=15, null=True, help_text="Monthly payment amount.")),
                        ("lender", models.CharField(blank=True, max_length=100, null=True)),
                        ("flag_for_including", models.BooleanField(default=True)),
                        ("save_batch_id", models.CharField(blank=True, max_length=50, null=True)),
                        ("created_at", models.DateTimeField(auto_now_add=True)),
                        ("updated_at", models.DateTimeField(auto_now=True)),
                    ],
                    options={
                        "db_table": "soft_pull_entries",
                        "ordering": ["-created_at"],
                        "managed": True,
                    },
                ),
                migrations.AddIndex(model_name="softpullentry", index=models.Index(fields=["user_id"], name="idx_softpull_user")),
                migrations.AddIndex(model_name="softpullentry", index=models.Index(fields=["user_id", "save_batch_id"], name="idx_softpull_user_batch")),
                migrations.AddIndex(model_name="softpullentry", index=models.Index(fields=["save_batch_id"], name="idx_softpull_batch")),
                migrations.AddIndex(model_name="softpullentry", index=models.Index(fields=["category"], name="idx_softpull_category")),
                migrations.AddIndex(model_name="softpullentry", index=models.Index(fields=["created_at"], name="idx_softpull_created")),
                migrations.AddConstraint(
                    model_name="softpullentry",
                    constraint=models.CheckConstraint(
                        condition=(
                            (models.Q(balance_amount__gte=0) | models.Q(balance_amount__isnull=True))
                            & (models.Q(payment_amount__gte=0) | models.Q(payment_amount__isnull=True))
                        ),
                        name="softpull_nonnegative_amounts",
                    ),
                ),
            ],
            database_operations=[],
        ),
        migrations.AddField(
            model_name="softpullentry", name="subcategory",
            field=models.CharField(blank=True, max_length=30, null=True, help_text="Finer Pre-Fi detail category cannot express, e.g. credit_card."),
        ),
        migrations.AddField(
            model_name="softpullentry", name="credit_limit",
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=15, null=True, help_text="Revolving limit; enables utilization."),
        ),
        migrations.AddField(
            model_name="softpullentry", name="account_responsibility",
            field=models.CharField(blank=True, max_length=1, null=True, help_text="I individual / J joint / A authorized user."),
        ),
        migrations.AddField(
            model_name="softpullentry", name="account_mask",
            field=models.CharField(blank=True, max_length=20, null=True, help_text="Masked account number, e.g. X9968. Distinguishes two accounts from one lender."),
        ),
        migrations.AddField(
            model_name="softpullentry", name="source",
            field=models.CharField(blank=True, max_length=20, null=True, help_text="manual, prefi, or prefi_property."),
        ),
        migrations.AddField(
            model_name="softpullentry", name="client_token",
            field=models.CharField(blank=True, max_length=64, null=True, help_text="Stable per-account identity across re-pulls; makes re-pulls idempotent."),
        ),
        migrations.AddField(
            model_name="prefiprequalification", name="fico_range",
            field=models.CharField(blank=True, max_length=20, null=True, help_text='Vendor Score string verbatim, e.g. "680-700".'),
        ),
    ]
