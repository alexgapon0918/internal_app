# portal_settings: on/off switches flipped in /admin/ without a deploy. First
# switch: borrower_dscr_dashboard (EXSTNGIMPL-399).
#
# Hand-applied to production; deploy never runs migrate. Order does not
# matter: PortalSetting.is_on() treats a missing table as "off", so the code
# can ship first and the borrower DSCR page simply stays hidden until this
# runs and the row is switched on.
#
#   CREATE TABLE portal_settings (
#       key varchar(64) PRIMARY KEY,
#       enabled boolean NOT NULL,
#       note varchar(255) NOT NULL,
#       updated_by varchar(150) NOT NULL,
#       updated_at timestamp with time zone NOT NULL
#   );
#
# Then record it as applied, so a later migrate does not try again:
#
#   INSERT INTO django_migrations (app, name, applied)
#       VALUES ('sales_app', '0088_portal_settings', now());

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0087_softpullentry_opened_year_force_payoff"),
    ]

    operations = [
        migrations.CreateModel(
            name="PortalSetting",
            fields=[
                (
                    "key",
                    models.CharField(max_length=64, primary_key=True, serialize=False),
                ),
                ("enabled", models.BooleanField(default=False)),
                ("note", models.CharField(blank=True, default="", max_length=255)),
                (
                    "updated_by",
                    models.CharField(blank=True, default="", max_length=150),
                ),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "db_table": "portal_settings",
                "managed": True,
            },
        ),
    ]
