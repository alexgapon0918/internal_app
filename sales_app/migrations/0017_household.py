# Household linking for spouse client files.
#
# NOTE: AuthRouter.allow_migrate returns False for sales_app on the "default"
# database (routers/db_router.py:31), so manage.py migrate applies this in the
# TEST database only -- settings.py:179 clears DATABASE_ROUTERS under test.
# Production needs the equivalent SQL applied by hand, exactly as migrations
# 0014 and 0015 were. See the plan's Task 6 Step 6.

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("sales_app", "0016_consolidate_student_loans"),
    ]

    operations = [
        migrations.CreateModel(
            name="Household",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={"db_table": "households", "managed": True},
        ),
        migrations.CreateModel(
            name="HouseholdMember",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("user_id", models.IntegerField(help_text="FK to users.user_id")),
                ("role", models.CharField(choices=[("primary", "Primary"), ("spouse", "Spouse")], max_length=10)),
                ("link_source", models.CharField(choices=[("auto_address_spouse_name", "Matched on address and spouse name"), ("manual", "Linked by a rep")], max_length=30)),
                ("linked_by", models.CharField(blank=True, help_text="Rep who linked them. Null when matched automatically.", max_length=254, null=True)),
                ("linked_at", models.DateTimeField(auto_now_add=True)),
                ("unlinked_at", models.DateTimeField(blank=True, null=True)),
                ("unlinked_by", models.CharField(blank=True, max_length=254, null=True)),
                ("household", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="members", to="sales_app.household")),
            ],
            options={"db_table": "household_members", "managed": True},
        ),
        migrations.AddIndex(
            model_name="householdmember",
            index=models.Index(fields=["household"], name="idx_hhmember_household"),
        ),
        migrations.AddIndex(
            model_name="householdmember",
            index=models.Index(fields=["user_id"], name="idx_hhmember_user"),
        ),
        migrations.AddConstraint(
            model_name="householdmember",
            constraint=models.UniqueConstraint(
                condition=models.Q(("unlinked_at__isnull", True)),
                fields=("user_id",),
                name="uniq_active_household_member",
            ),
        ),
    ]
