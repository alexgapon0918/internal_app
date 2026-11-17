# The Base Rates page's permission. Same mechanics as 0009: AlterModelOptions
# is state-only, and the auth_permission row for can_manage_base_rates is
# created by the post_migrate -> create_permissions signal in the
# `django-internal-users` database. See the comment in auth_app/models.py.

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("auth_app", "0009_dnc_manage_permission"),
    ]

    operations = [
        migrations.AlterModelOptions(
            name="internaluser",
            options={
                "permissions": (
                    (
                        "can_access_bulk_pdf_generation",
                        "Can access bulk PDF generation interface",
                    ),
                    (
                        "can_delete_client",
                        "Can delete client records from the user detail page",
                    ),
                    (
                        "can_access_investor_search",
                        "Can use Investor Search and see captured investors",
                    ),
                    (
                        "can_manage_dnc",
                        "Can view the Do Not Call list and remove people from it",
                    ),
                    (
                        "can_manage_base_rates",
                        "Can change the product base rates that price every client",
                    ),
                )
            },
        ),
    ]
