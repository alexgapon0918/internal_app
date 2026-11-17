from django.apps import AppConfig


class AuthAppConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "auth_app"
    label = "auth_app"

    def ready(self):
        import auth_app.signals  # noqa
        import auth_app.favorite_cache  # noqa
