# EXSTNGIMPL-191: Conventional client level (6) and base_rates row for conventional

from decimal import Decimal

from django.db import migrations


def seed_conventional_base_rate(apps, schema_editor):
    BaseRate = apps.get_model("sales_app", "BaseRate")
    BaseRate.objects.update_or_create(
        client_type="conventional",
        defaults={"base_rate": Decimal("0.06750")},
    )


def remove_conventional_base_rate(apps, schema_editor):
    BaseRate = apps.get_model("sales_app", "BaseRate")
    BaseRate.objects.filter(client_type="conventional").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0008_dscr_client_type"),
    ]

    operations = [
        migrations.RunPython(seed_conventional_base_rate, remove_conventional_base_rate),
    ]
