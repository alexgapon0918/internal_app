# Data Validation's automatic writes: a new TitleCheckResolution action,
# "auto_applied" (a 90%+ match with the title, or a birth date filled from
# Personal Records). Choices live in Django only, so this changes no SQL and
# needs nothing applied on production; it keeps makemigrations clean.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0066_client_list_figures"),
    ]

    operations = [
        migrations.AlterField(
            model_name="titlecheckresolution",
            name="action",
            field=models.CharField(
                choices=[
                    ("use_title", "Used the title value"),
                    ("keep_file", "Kept the file value"),
                    ("acknowledged", "Acknowledged"),
                    ("auto_applied", "Updated automatically"),
                ],
                max_length=20,
            ),
        ),
    ]
