# EXSTNGIMPL-260: Purchase client level (7) and base_rates row for purchase

from decimal import Decimal

from django.db import migrations


def seed_purchase_base_rate(apps, schema_editor):
    BaseRate = apps.get_model("sales_app", "BaseRate")
    BaseRate.objects.update_or_create(
        client_type="purchase",
        defaults={"base_rate": Decimal("0.06750")},
    )


def remove_purchase_base_rate(apps, schema_editor):
    BaseRate = apps.get_model("sales_app", "BaseRate")
    BaseRate.objects.filter(client_type="purchase").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0009_conventional_client_type"),
    ]

    operations = [
        migrations.RunPython(seed_purchase_base_rate, remove_purchase_base_rate),
    ]
