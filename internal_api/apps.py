from django.apps import AppConfig


class InternalApiConfig(AppConfig):
    """The internal JSON API the Expo/Electron rep app reads (ADR 0008).

    Its own app so its URLs stay apart from sales_app's pages and from the God
    View models. It has no models and no migrations: client data, workflow
    data and every figure live in sales_app, and rep tokens are signed, not
    stored (see auth.py).
    """

    default_auto_field = "django.db.models.BigAutoField"
    name = "internal_api"
    label = "internal_api"
