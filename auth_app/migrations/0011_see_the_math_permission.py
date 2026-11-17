# The "See the math" permission and the Dev group that holds it. AlterModelOptions
# is state-only, as in 0009/0010. Unlike those, the group needs the permission
# row NOW, before post_migrate's create_permissions runs, so RunPython makes it
# (create_permissions later skips a codename that already exists). Admins give
# someone the toggle by adding them to "Dev" in Django admin.

from django.db import migrations

DEV_GROUP = "Dev"
CODENAME = "can_see_the_math"


def create_dev_group(apps, schema_editor):
    db = schema_editor.connection.alias
    ContentType = apps.get_model("contenttypes", "ContentType")
    Permission = apps.get_model("auth", "Permission")
    Group = apps.get_model("auth", "Group")
    content_type, _ = ContentType.objects.using(db).get_or_create(
        app_label="auth_app", model="internaluser"
    )
    permission, _ = Permission.objects.using(db).get_or_create(
        codename=CODENAME,
        content_type=content_type,
        defaults={"name": "Can see the math behind each figure on the client page"},
    )
    group, _ = Group.objects.using(db).get_or_create(name=DEV_GROUP)
    group.permissions.add(permission)


def remove_dev_group(apps, schema_editor):
    db = schema_editor.connection.alias
    apps.get_model("auth", "Group").objects.using(db).filter(name=DEV_GROUP).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("auth_app", "0010_base_rates_permission"),
        ("auth", "0012_alter_user_first_name_max_length"),
        ("contenttypes", "0002_remove_content_type_name"),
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
                    (
                        "can_see_the_math",
                        "Can see the math behind each figure on the client page",
                    ),
                )
            },
        ),
        migrations.RunPython(create_dev_group, remove_dev_group),
    ]
