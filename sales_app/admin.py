"""Admin registrations for sales_app.

Deliberately minimal. Most models here are ``managed = False`` and belong to
the calculations pipeline; exposing them for editing would let a portal user
write rows the pipeline believes it owns. Only tables this application owns
outright are registered.
"""

from django import forms
from django.contrib import admin

from .models import (
    AccountExecutive,
    AEAssignment,
    BrokerCompany,
    BrokerRep,
    Campaign,
    CampaignScore,
    CampaignTarget,
    ChannelLabelLog,
    ClientConsentBasis,
    ClosedLoan,
    ElementixProspect,
    Lender,
    LoanImport,
    LoanImportMapping,
    OutreachAction,
    PlatformRole,
    PortalSetting,
    ProductionProfile,
    RankFeedback,
    RoutingWeightChange,
    SoftPullConsentTask,
    US_STATES,
)


@admin.register(ElementixProspect)
class ElementixProspectAdmin(admin.ModelAdmin):
    """Read-only. Captures come from the Elementix flow, never by hand --
    a hand-typed row would have no vendor person id to reconcile against."""

    list_display = (
        "name",
        "state",
        "current_exposure",
        "mortgage_count",
        "ownership_count",
        "contact_unlocked",
        "created_at",
        "created_by",
    )
    list_filter = ("state", "contact_unlocked", "created_at")
    search_fields = ("name", "elementix_person_id")
    ordering = ("-created_at",)
    readonly_fields = tuple(f.name for f in ElementixProspect._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


# GV-02 (EXSTNGIMPL-481): org and role tables this application owns. Editable
# so an admin can add a lender, a rep or a role without a deploy.


@admin.register(Lender)
class LenderAdmin(admin.ModelAdmin):
    list_display = ("name", "nmls_id", "active", "created_at")
    search_fields = ("name", "nmls_id")


@admin.register(BrokerCompany)
class BrokerCompanyAdmin(admin.ModelAdmin):
    list_display = ("name", "nmls_id", "active", "created_at")
    search_fields = ("name", "nmls_id")


class BrokerRepForm(forms.ModelForm):
    """OB-3: licensed states as a checklist instead of raw JSON."""

    licensed_states = forms.MultipleChoiceField(
        choices=[(code, name) for code, name in US_STATES if code],
        widget=forms.CheckboxSelectMultiple,
        required=False,
    )

    class Meta:
        model = BrokerRep
        fields = "__all__"


@admin.register(BrokerRep)
class BrokerRepAdmin(admin.ModelAdmin):
    form = BrokerRepForm
    list_display = (
        "display_name",
        "username",
        "nmls_id",
        "states",
        "channel_type",
        "channel_source",
        "channel_confidence",
        "broker_company",
        "active",
    )
    list_filter = ("broker_company", "active")
    search_fields = ("username", "full_name", "nmls_id")

    @admin.display(description="Licensed states")
    def states(self, obj):
        return ", ".join(obj.licensed_states)


@admin.register(AccountExecutive)
class AccountExecutiveAdmin(admin.ModelAdmin):
    list_display = ("__str__", "username", "lender")
    search_fields = ("username", "full_name")


@admin.register(AEAssignment)
class AEAssignmentAdmin(admin.ModelAdmin):
    list_display = ("account_executive", "broker_company", "assigned_at")
    list_filter = ("broker_company",)


@admin.register(PlatformRole)
class PlatformRoleAdmin(admin.ModelAdmin):
    list_display = ("username", "role", "broker_company", "lender", "updated_at")
    list_filter = ("role", "broker_company", "lender")
    search_fields = ("username",)


# BR-1 (EXSTNGIMPL-516): broker-routing tables.


@admin.register(ClosedLoan)
class ClosedLoanAdmin(admin.ModelAdmin):
    # BR-2: filter "Broker rep: Empty" is the review queue of unmatched rows.
    list_display = (
        "source_loan_id",
        "broker_company",
        "broker_rep",
        "product",
        "amount",
        "state",
        "outcome",
        "funded_on",
    )
    list_filter = (
        ("broker_rep", admin.EmptyFieldListFilter),
        "broker_company",
        "product",
        "outcome",
        "state",
    )
    search_fields = ("source_loan_id", "rep_nmls_id")
    actions = ["rematch"]

    @admin.action(description="Match queued rows to loan officers by NMLS ID")
    def rematch(self, request, queryset):
        from sales_app.routing.importer import rematch_review_queue

        matched = sum(
            rematch_review_queue(company)
            for company in BrokerCompany.objects.filter(
                pk__in=queryset.values("broker_company_id")
            )
        )
        self.message_user(request, f"{matched} queued row(s) matched.")


@admin.register(Campaign)
class CampaignAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "broker_company",
        "product",
        "status",
        "start_date",
        "end_date",
    )
    list_filter = ("status", "product", "broker_company")


@admin.register(CampaignTarget)
class CampaignTargetAdmin(admin.ModelAdmin):
    list_display = ("campaign", "broker_rep", "broker_company", "group", "created_at")
    list_filter = ("group", "campaign")


@admin.register(OutreachAction)
class OutreachActionAdmin(admin.ModelAdmin):
    list_display = ("campaign", "broker_rep", "action", "actor_username", "created_at")
    list_filter = ("action", "campaign")
    readonly_fields = tuple(f.name for f in OutreachAction._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


# BR-2 (EXSTNGIMPL-517): tape uploads. Adding a LoanImport here uploads and
# imports a file; borrower PII columns are dropped before anything is stored.


@admin.register(LoanImportMapping)
class LoanImportMappingAdmin(admin.ModelAdmin):
    list_display = ("name", "broker_company", "updated_at")


class LoanImportUploadForm(forms.ModelForm):
    tape = forms.FileField(
        help_text="CSV or XLSX. Borrower name, SSN, DOB, street address, phone "
        "and email columns are dropped before storage."
    )
    extra_columns = forms.JSONField(
        required=False,
        help_text='Optional overrides of the saved mapping, {"field": "Header"}.',
    )

    class Meta:
        model = LoanImport
        fields = ("broker_company", "mapping")

    def clean(self):
        from sales_app.routing.importer import TapeError, prepare, read_table

        cleaned = super().clean()
        tape = cleaned.get("tape")
        if tape:
            columns = dict(cleaned["mapping"].columns) if cleaned.get("mapping") else {}
            columns.update(cleaned.get("extra_columns") or {})
            try:
                header, rows = read_table(tape.read(), tape.name)
                self.prepared = prepare(header, rows, columns)
            except TapeError as exc:
                raise forms.ValidationError(str(exc)) from exc
        return cleaned


@admin.register(LoanImport)
class LoanImportAdmin(admin.ModelAdmin):
    list_display = (
        "created_at",
        "broker_company",
        "file_name",
        "rows_accepted",
        "rows_rejected",
        "rows_unmatched",
        "window_start",
        "window_end",
        "uploaded_by_username",
    )
    list_filter = ("broker_company",)

    def get_form(self, request, obj=None, **kwargs):
        if obj is None:
            kwargs["form"] = LoanImportUploadForm
        return super().get_form(request, obj, **kwargs)

    def get_readonly_fields(self, request, obj=None):
        return [f.name for f in LoanImport._meta.fields] if obj else []

    def has_change_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        from sales_app.routing.importer import import_tape

        import_tape(
            form.prepared,
            obj.broker_company,
            file_name=form.cleaned_data["tape"].name,
            mapping=obj.mapping,
            user=request.user,
            loan_import=obj,
        )


@admin.register(ProductionProfile)
class ProductionProfileAdmin(admin.ModelAdmin):
    """BR-3: read-only; profiles are rebuilt by every import."""

    list_display = ("broker_rep", "product", "as_of", "broker_company")
    list_filter = ("broker_company", "product")
    readonly_fields = tuple(f.name for f in ProductionProfile._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(CampaignScore)
class CampaignScoreAdmin(admin.ModelAdmin):
    """BR-5: stored dimension scores; read-only (rebuilt by score_campaign)."""

    list_display = ("campaign", "broker_rep", "building", "computed_at")
    list_filter = ("campaign", "building")
    readonly_fields = tuple(f.name for f in CampaignScore._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(ChannelLabelLog)
class ChannelLabelLogAdmin(admin.ModelAdmin):
    """BR-6: every channel label change, read-only."""

    list_display = (
        "created_at",
        "broker_rep",
        "old_type",
        "new_type",
        "new_source",
        "actor_username",
    )
    list_filter = ("new_source", "new_type")
    readonly_fields = tuple(f.name for f in ChannelLabelLog._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(RankFeedback)
class RankFeedbackAdmin(admin.ModelAdmin):
    """BR-12: "rank wrong" marks and overrides, read-only."""

    list_display = (
        "created_at",
        "campaign",
        "broker_rep",
        "kind",
        "reason",
        "actor_username",
    )
    list_filter = ("kind", "reason", "campaign")
    readonly_fields = tuple(f.name for f in RankFeedback._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(RoutingWeightChange)
class RoutingWeightChangeAdmin(admin.ModelAdmin):
    """BR-12: applied weight changes; applied through routing.feedback.apply_weights."""

    list_display = ("applied_at", "applied_by_username", "note")
    readonly_fields = tuple(f.name for f in RoutingWeightChange._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(ClientConsentBasis)
class ClientConsentBasisAdmin(admin.ModelAdmin):
    """Where a client is marked Portfolio or Opted-in lead (auto_soft_pull)."""

    list_display = ("user_id", "basis", "consent_version", "consent_date", "set_by")
    list_filter = ("basis",)
    search_fields = ("user_id",)
    readonly_fields = ("set_by", "updated_at")

    def save_model(self, request, obj, form, change):
        obj.set_by = request.user.get_username()[:150]
        super().save_model(request, obj, form, change)


@admin.register(SoftPullConsentTask)
class SoftPullConsentTaskAdmin(admin.ModelAdmin):
    list_display = ("user_id", "reason", "owner_username", "created_at", "resolved_at")
    list_filter = ("reason", "resolved_at")
    search_fields = ("user_id", "owner_username")


# EXSTNGIMPL-399: switches an admin flips without a deploy. The first is the
# borrower DSCR dashboard; a missing row (or table) reads as off.
@admin.register(PortalSetting)
class PortalSettingAdmin(admin.ModelAdmin):
    list_display = ("key", "enabled", "updated_by", "updated_at")
    readonly_fields = ("updated_by", "updated_at")

    def save_model(self, request, obj, form, change):
        obj.updated_by = request.user.get_username()
        super().save_model(request, obj, form, change)
