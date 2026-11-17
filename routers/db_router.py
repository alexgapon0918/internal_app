class AuthRouter:
    route_app_labels = {
        "auth",
        "auth_app",
        "admin",
        "contenttypes",
        "sessions",
        "otp_static",
        "otp_totp",
        "two_factor",
    }

    def db_for_read(self, model, **hints):
        if model._meta.app_label in self.route_app_labels:
            return "for_auth"
        return "default"

    def db_for_write(self, model, **hints):
        if model._meta.app_label in self.route_app_labels:
            return "for_auth"
        return "default"

    def allow_relation(self, obj1, obj2, **hints):
        if (
            obj1._meta.app_label in self.route_app_labels
            or obj2._meta.app_label in self.route_app_labels
        ):
            return True
        return None

    def allow_migrate(self, db, app_label, model_name=None, **hints):
        if app_label in self.route_app_labels:
            return db == "for_auth"
        # Everything else -- in practice sales_app -- lives in `default`.
        #
        # This used to `return False` for any non-auth app on `default`, under
        # a comment about keeping auth apps out of that database. The branch
        # above already does that, so the only thing the rule actually blocked
        # was sales_app migrating into its own database: `sqlmigrate` rendered
        # "(no-op)" and `migrate` marked migrations applied while creating
        # nothing. Silent, and invisible to tests, which disable routers.
        return db == "default"
