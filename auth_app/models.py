from django.contrib.auth.models import AbstractUser
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver


class InternalUser(AbstractUser):
    department = models.CharField(max_length=100, blank=True, null=True)
    phone_number = models.CharField(max_length=20, blank=True, null=True)

    class Meta:
        db_table = "internal_user"
        app_label = "auth_app"
        permissions = (
            (
                "can_access_bulk_pdf_generation",
                "Can access bulk PDF generation interface",
            ),
            (
                "can_delete_client",
                "Can delete client records from the user detail page",
            ),
            # Investor Search (EXSTNGIMPL-322 AC 1). Declared HERE and not on
            # ElementixProspect because auth_permission lives only in the
            # `django-internal-users` database; sales_app migrates against
            # `goodloan`, where that table does not exist, so
            # create_permissions would have nowhere to write the row and the
            # permission would simply never exist in production. Under TESTING
            # both aliases point at one database with routers disabled, so the
            # mistake passes the whole suite -- see test_elementix_permissions.
            (
                "can_access_investor_search",
                "Can use Investor Search and see captured investors",
            ),
            # DNC removal (EXSTNGIMPL-265 item 3). Here for the same reason as
            # the line above. Deliberately NOT can_delete_client: deleting a
            # client and un-blacklisting a person are not equivalent risks --
            # the second reopens a TCPA-protected human to calling -- and they
            # must not share one switch.
            (
                "can_manage_dnc",
                "Can view the Do Not Call list and remove people from it",
            ),
            # The Base Rates page. Here for the same reason as the lines above.
            # The client page's rate box reprices one file and needs nothing;
            # this one reprices every client of a product.
            (
                "can_manage_base_rates",
                "Can change the product base rates that price every client",
            ),
            # The Dev group's switch: a "See the math" toggle beside each
            # computed figure on the client page (sales_app/show_the_math.py).
            # Here for the same reason as the lines above.
            (
                "can_see_the_math",
                "Can see the math behind each figure on the client page",
            ),
        )


class UserAccessLog(models.Model):
    GOD_VIEW = "GV_VIEW"
    EVENT_CHOICES = [
        ("LOGIN", "Login"),
        ("LOGOUT", "Logout"),
        # GV-11: every God View read through the internal API.
        (GOD_VIEW, "God View read"),
    ]

    event = models.CharField(max_length=10, choices=EVENT_CHOICES)
    user = models.ForeignKey(InternalUser, on_delete=models.CASCADE)
    path = models.CharField(max_length=255)
    ip_address = models.GenericIPAddressField()
    user_agent = models.CharField(max_length=255)
    timestamp = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.user.username} - {self.event} at {self.timestamp}"


class UserFavoriteClient(models.Model):
    """
    Model to track which clients are favorited by which internal users.
    This allows each sales rep to have their own list of favorite clients.
    """

    user = models.ForeignKey(
        InternalUser,
        on_delete=models.CASCADE,
        help_text="The internal user who favorited the client",
    )
    client_id = models.IntegerField(
        help_text="The ID of the client from the Users table"
    )
    created_at = models.DateTimeField(
        auto_now_add=True, help_text="When the client was favorited"
    )

    class Meta:
        db_table = "user_favorite_client"
        app_label = "auth_app"
        unique_together = [["user", "client_id"]]
        indexes = [
            models.Index(fields=["user"], name="idx_favorite_user"),
            models.Index(fields=["client_id"], name="idx_favorite_client"),
        ]

    def __str__(self):
        return f"{self.user.username} favorited client {self.client_id}"


@receiver(post_delete, sender="sales_app.Users")
def cleanup_favorite_records(sender, instance, **kwargs):
    """
    Clean up favorite records when a client (Users) is deleted from the sales_app.
    This ensures the user_favorite_client table stays clean.
    """
    try:
        # Delete all favorite records for this client
        deleted_count = UserFavoriteClient.objects.filter(
            client_id=instance.user_id
        ).delete()[0]
        if deleted_count > 0:
            print(
                f"Cleaned up {deleted_count} favorite record(s) for deleted client {instance.user_id}"
            )
    except Exception as e:
        print(f"Error cleaning up favorite records for client {instance.user_id}: {e}")
