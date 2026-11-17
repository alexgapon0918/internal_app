# The heloc base_rates row, priced at 12% for the fixed home-equity loan.
#
# Level 4 is sold as a fixed-rate, 30-year home-equity loan behind the client's
# first mortgage. Salvador set the terms on 2026-10-15: 12% fixed with no
# LLPAs, 80% combined LTV, 6% closing costs.
#
# Production has had no heloc row (see 0038's header), so get_base_rate logged
# an error for every HELOC client and priced them at DEFAULT_BASE_RATE, 6.75%,
# and the profile's base-rate form had no instance to bind.
#
# update_or_create, NOT get_or_create as 0038 used: this migration exists to
# set the price, so a stray row at another rate must not survive it.
#
# NOTE for whoever deploys: the deploy pipeline never runs `migrate`. Until
# this is applied by hand, HELOC clients keep pricing at 6.75%.

from decimal import Decimal

from django.db import migrations

CLIENT_TYPE = "heloc"
HELOC_BASE_RATE = Decimal("0.12000")


def set_heloc_base_rate(apps, schema_editor):
    BaseRate = apps.get_model("sales_app", "BaseRate")
    BaseRate.objects.update_or_create(
        client_type=CLIENT_TYPE, defaults={"base_rate": HELOC_BASE_RATE}
    )


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0052_title_check_resolution"),
    ]

    operations = [
        # Reversing leaves the row: it predates nothing, and deleting it would
        # send HELOC clients back to the silent 6.75% fallback.
        migrations.RunPython(set_heloc_base_rate, migrations.RunPython.noop),
    ]
