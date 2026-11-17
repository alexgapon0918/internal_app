from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from django.utils import timezone
from .models import InternalUser, UserAccessLog


class InternalUserAdmin(UserAdmin):
    model = InternalUser
    list_display = [
        "username",
        "email",
        "first_name",
        "last_name",
        "department",
        "is_staff",
    ]
    search_fields = ["username", "email", "first_name", "last_name", "department"]
    list_filter = ["is_staff", "is_superuser", "is_active", "department"]
    fieldsets = UserAdmin.fieldsets + ((None, {"fields": ("department",)}),)


admin.site.register(InternalUser, InternalUserAdmin)


@admin.register(UserAccessLog)
class UserAccessLogAdmin(admin.ModelAdmin):
    list_display = (
        "event",
        "user",
        "path",
        "ip_address",
        "user_agent",
        "timestamp_est",
    )
    list_filter = ("event", "user", "timestamp")
    search_fields = ("user__username", "ip_address", "path", "user_agent")
    ordering = ("-timestamp",)
    readonly_fields = ("event", "user", "path", "ip_address", "user_agent", "timestamp")
    actions = ["delete_selected_logs", "export_as_csv"]

    def timestamp_est(self, obj):
        return timezone.localtime(obj.timestamp).strftime("%b %d, %Y %I:%M %p")

    timestamp_est.short_description = "Time (EST)"

    def delete_selected_logs(self, request, queryset):
        count = queryset.count()
        queryset.delete()
        self.message_user(request, f"Successfully deleted {count} log entries.")

    delete_selected_logs.short_description = "Delete selected logs"

    def export_as_csv(self, request, queryset):
        import csv
        from django.http import HttpResponse

        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = 'attachment; filename="user_access_logs.csv"'

        writer = csv.writer(response)
        writer.writerow(
            ["Event", "User", "Path", "IP Address", "User-Agent", "Time (EST)"]
        )
        for log in queryset:
            writer.writerow(
                [
                    log.event,
                    log.user.username,
                    log.path,
                    log.ip_address,
                    log.user_agent,
                    log.timestamp,
                ]
            )

        return response

    export_as_csv.short_description = "Export selected logs as CSV"
