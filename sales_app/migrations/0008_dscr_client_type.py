# EXSTNGIMPL-180: DSCR client level (5) and base_rates row for dscr

from decimal import Decimal

from django.db import migrations


def seed_dscr_base_rate(apps, schema_editor):
    BaseRate = apps.get_model("sales_app", "BaseRate")
    BaseRate.objects.update_or_create(
        client_type="dscr",
        defaults={"base_rate": Decimal("0.06750")},
    )


def remove_dscr_base_rate(apps, schema_editor):
    BaseRate = apps.get_model("sales_app", "BaseRate")
    BaseRate.objects.filter(client_type="dscr").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0007_add_disability_verified"),
    ]

    operations = [
        migrations.RunPython(seed_dscr_base_rate, remove_dscr_base_rate),
    ]
