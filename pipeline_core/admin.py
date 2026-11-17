from django.contrib import admin

from pipeline_core.models import Opportunity, StageEvent, StageStallLimit


@admin.register(Opportunity)
class OpportunityAdmin(admin.ModelAdmin):
    """Stage fields are read-only: record_stage_event() derives them (GV-03)."""

    list_display = (
        "public_id",
        "current_stage",
        "product",
        "owner",
        "broker_company",
        "lender",
    )
    list_filter = ("current_stage", "product")
    readonly_fields = (
        "public_id",
        "current_stage",
        "stage_entered_at",
        "submitted_to_lender_at",
        "closed_reason",
    )
    raw_id_fields = ("household", "property", "primary_person")


@admin.register(StageEvent)
class StageEventAdmin(admin.ModelAdmin):
    """Append-only: viewable, never editable or deletable."""

    list_display = ("opportunity", "stage", "source", "occurred_at", "received_at")
    list_filter = ("stage",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(StageStallLimit)
class StageStallLimitAdmin(admin.ModelAdmin):
    """GV-10's admin screen: per-stage stall limits, per lender or for all."""

    list_display = ("stage", "lender", "days", "business_days", "updated_at")
    list_filter = ("stage", "lender")
