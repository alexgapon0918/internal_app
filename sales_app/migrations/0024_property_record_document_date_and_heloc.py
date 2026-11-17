"""Three more columns on property_records.

TRIMMED BY HAND. `makemigrations` also proposed creating FhaCalculation and
altering baserate.client_type: both are pre-existing drift between models.py
and the real database, not changes this branch makes, and applying either
would rewrite tables this ticket has no business touching. Only the three
AddField operations below were kept -- see the repo's standing note that
makemigrations re-proposes these every time and they must be trimmed, not
migrated.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0023_property_records"),
    ]

    operations = [
        migrations.AddField(
            model_name="propertyrecord",
            name="document_date",
            field=models.CharField(blank=True, max_length=32, null=True),
        ),
        migrations.AddField(
            model_name="propertyrecord",
            name="heloc_amount",
            field=models.DecimalField(
                blank=True, decimal_places=2, max_digits=15, null=True
            ),
        ),
        migrations.AddField(
            model_name="propertyrecord",
            name="heloc_lender_name",
            field=models.CharField(blank=True, max_length=255, null=True),
        ),
    ]
