from django.db import migrations, models
import django.db.models.deletion

class Migration(migrations.Migration):
    initial = True

    dependencies = []

operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[],
            state_operations=[
                migrations.CreateModel(
                    name="FinancialMetrics",
                    fields=[
                        ("metrics_id", models.AutoField(primary_key=True, serialize=False)),
                        ("created_date", models.DateField()),
                        ("open_accounts_count", models.IntegerField(blank=True, null=True)),
                        ("user", models.ForeignKey(
                            on_delete=django.db.models.deletion.CASCADE,
                            to="sales_app.users",
                            db_column="user_id",
                        )),
                    ],
                    options={
                        "managed": False,
                        "db_table": "financial_metrics",
                        "app_label": "sales_app",
                    },
                ),
                migrations.AddConstraint(
                    model_name="financialmetrics",
                    constraint=models.UniqueConstraint(
                        fields=["user"], name="uniq_fin_metrics_user"
                    ),
                ),
            ],
        ),
    ]
