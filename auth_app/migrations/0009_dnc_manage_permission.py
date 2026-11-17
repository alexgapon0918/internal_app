# EXSTNGIMPL-265 item 3. AlterModelOptions is a state-only operation -- it
# emits no DDL. The auth_permission row for can_manage_dnc is created by the
# post_migrate -> create_permissions signal, and it must land in the
# `django-internal-users` database, not `goodloan`. See the comment in
# auth_app/models.py.

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("auth_app", "0008_investor_search_permission"),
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
                )
            },
        ),
    ]
