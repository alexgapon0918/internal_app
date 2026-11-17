"""
URL configuration for sales_app project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from django.shortcuts import redirect
from two_factor.urls import urlpatterns as tf_urls

from . import consent_ledger, master_mismo, views
from .routing import api as routing_api

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include(tf_urls)),
    # The rep app's internal JSON API (ADR 0008 in the app repo), its own app.
    # Django falls through an include that does not match, so routes under
    # internal/ declared below (the dashboard quote) still resolve.
    path("internal/", include("internal_api.urls")),
    # path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("home/", lambda request: redirect("user_list"), name="home_redirect"),
    path("", views.user_list, name="user_list"),
    # EXSTNGIMPL-321 saved views. No "apply" route: a view stores the drawer's
    # querystring, so applying it is a link to the list with that query.
    path("client-views/save/", views.save_client_view, name="save_client_view"),
    path(
        "client-views/<int:view_id>/share/",
        views.share_client_view,
        name="share_client_view",
    ),
    path(
        "client-views/<int:view_id>/pin/", views.pin_client_view, name="pin_client_view"
    ),
    path(
        "client-views/<int:view_id>/unpin/",
        views.unpin_client_view,
        name="unpin_client_view",
    ),
    path(
        "client-views/<int:view_id>/delete/",
        views.delete_client_view,
        name="delete_client_view",
    ),
    path("user/<int:user_id>/", views.user_detail, name="user_detail"),
    path("user/<int:user_id>/delete/", views.delete_client, name="delete_client"),
    path(
        "user/<int:user_id>/simplified_pdf/",
        views.generate_simple_qr_pdf,
        name="generate_simple_qr_pdf",
    ),
    path("user/<int:user_id>/edit/", views.user_edit, name="user_edit"),
    path(
        "user/<int:user_id>/title-check/resolve/",
        views.resolve_title_check,
        name="resolve_title_check",
    ),
    path(
        "user/<int:user_id>/edit/save/",
        views.save_user_edit_view,
        name="save_user_edit",
    ),
    path("user/<int:user_id>/pdf/", views.generate_pdf, name="generate_pdf"),
    path(
        "user/<int:user_id>/pdf_book/",
        views.generate_pdf_book,
        name="generate_pdf_book",
    ),
    path(
        "user/<int:user_id>/pdf_book/download/",
        views.download_pdf_book,
        name="download_pdf_book",
    ),
    path(
        "user/<int:user_id>/pdf_short_book/",
        views.generate_pdf_short_book,
        name="generate_pdf_short_book",
    ),
    path(
        "user/<int:user_id>/pdf_short_book/download/",
        views.download_pdf_short_book,
        name="download_pdf_short_book",
    ),
    path(
        "user/<int:user_id>/pdf_dscr_book/",
        views.generate_pdf_dscr_book,
        name="generate_pdf_dscr_book",
    ),
    path(
        "user/<int:user_id>/pdf_dscr_book/download/",
        views.download_pdf_dscr_book,
        name="download_pdf_dscr_book",
    ),
    path(
        "user/<int:user_id>/pdf_spread_big/",
        views.generate_pdf_spread_big,
        name="generate_pdf_spread_big",
    ),
    path(
        "user/<int:user_id>/pdf_spread_big/download/",
        views.download_pdf_spread_big,
        name="download_pdf_spread_big",
    ),
    path(
        "user/<int:user_id>/pdf_spread_small/",
        views.generate_pdf_spread_small,
        name="generate_pdf_spread_small",
    ),
    path(
        "user/<int:user_id>/pdf_spread_small/download/",
        views.download_pdf_spread_small,
        name="download_pdf_spread_small",
    ),
    path(
        "user/<int:user_id>/image_spread/",
        views.generate_image_spread,
        name="generate_image_spread",
    ),
    path(
        "user/<int:user_id>/image_spread/download/",
        views.download_image_spread,
        name="download_image_spread",
    ),
    path(
        "user/<int:user_id>/one_pagers/",
        views.generate_one_pagers,
        name="generate_one_pagers",
    ),
    path(
        "user/<int:user_id>/one_pagers/download/",
        views.download_one_pagers,
        name="download_one_pagers",
    ),
    path(
        "user/<int:user_id>/rebuttals/",
        views.generate_rebuttals,
        name="generate_rebuttals",
    ),
    path(
        "user/<int:user_id>/download_rebuttals/",
        views.download_rebuttals_pdf,
        name="download_rebuttals_pdf",
    ),
    path(
        "user/<int:user_id>/second_letter/",
        views.generate_second_letter,
        name="generate_second_letter",
    ),
    path(
        "user/<int:user_id>/second_letter/download/",
        views.download_second_letter,
        name="download_second_letter",
    ),
    path(
        "user/<int:user_id>/third_letter/",
        views.generate_third_letter,
        name="generate_third_letter",
    ),
    path(
        "user/<int:user_id>/third_letter/download/",
        views.download_third_letter,
        name="download_third_letter",
    ),
    path(
        "user/<int:user_id>/fourth_letter/",
        views.generate_fourth_letter,
        name="generate_fourth_letter",
    ),
    path(
        "user/<int:user_id>/fourth_letter/download/",
        views.download_fourth_letter,
        name="download_fourth_letter",
    ),
    path(
        "user/<int:user_id>/fifth_letter/",
        views.generate_fifth_letter,
        name="generate_fifth_letter",
    ),
    path(
        "user/<int:user_id>/fifth_letter/download/",
        views.download_fifth_letter,
        name="download_fifth_letter",
    ),
    path(
        "user/<int:user_id>/first_envelope/",
        views.generate_first_envelope,
        name="generate_first_envelope",
    ),
    path(
        "user/<int:user_id>/first_envelope/download/",
        views.download_first_envelope,
        name="download_first_envelope",
    ),
    path(
        "user/<int:user_id>/second_envelope/",
        views.generate_second_envelope,
        name="generate_second_envelope",
    ),
    path(
        "user/<int:user_id>/second_envelope/download/",
        views.download_second_envelope,
        name="download_second_envelope",
    ),
    path(
        "user/<int:user_id>/third_envelope/",
        views.generate_third_envelope,
        name="generate_third_envelope",
    ),
    path(
        "user/<int:user_id>/third_envelope/download/",
        views.download_third_envelope,
        name="download_third_envelope",
    ),
    path(
        "user/<int:user_id>/fourth_envelope/",
        views.generate_fourth_envelope,
        name="generate_fourth_envelope",
    ),
    path(
        "user/<int:user_id>/fourth_envelope/download/",
        views.download_fourth_envelope,
        name="download_fourth_envelope",
    ),
    path(
        "user/<int:user_id>/fifth_envelope/",
        views.generate_fifth_envelope,
        name="generate_fifth_envelope",
    ),
    path(
        "user/<int:user_id>/fifth_envelope/download/",
        views.download_fifth_envelope,
        name="download_fifth_envelope",
    ),
    path("user/<int:user_id>/email/", views.generate_email_view, name="generate_email"),
    path(
        "user/<int:user_id>/book_email/",
        views.generate_book_email_view,
        name="generate_book_email",
    ),
    path("user/<int:user_id>/soft_pull/", views.soft_pull_view, name="soft_pull_view"),
    path(
        "user/<int:user_id>/soft_pull/save/",
        views.save_soft_pull_entry,
        name="save_soft_pull_entry",
    ),
    path(
        "user/<int:user_id>/soft_pull/preview-benefits/",
        views.preview_soft_pull_benefits,
        name="preview_soft_pull_benefits",
    ),
    path(
        "user/<int:user_id>/soft_pull/prefi/",
        views.prefi_prequalify,
        name="prefi_prequalify",
    ),
    path(
        "user/<int:user_id>/soft_pull/prefi/household/",
        views.prefi_household_pull,
        name="prefi_household_pull",
    ),
    # EXSTNGIMPL-326: client-triggered pull from the customer dashboard, called
    # by the softPullRefresh lambda. Shared-secret authenticated rather than
    # @login_required -- the caller is a service, not a rep with a session.
    path(
        "user/<int:user_id>/soft_pull/client_refresh/",
        views.client_soft_pull_refresh,
        name="client_soft_pull_refresh",
    ),
    # WEB-03: the signup Lambda stores each lead's consent records here.
    # Service-token auth (LEAD_CONSENT_SECRET), not @login_required.
    path(
        "consent/lead/",
        consent_ledger.lead_consent_intake,
        name="lead_consent_intake",
    ),
    # God View stage capture (GV-04/05/06): the dashboard Lambda, the CAM and
    # arive-proxy post stage events here. See pipeline_core/views.py.
    path("pipeline/events/", include("pipeline_core.urls")),
    # EXSTNGIMPL-356: Add spouse. Nested under soft_pull on purpose -- the
    # button lives on the soft-pull page and nowhere else, and the URL saying
    # so is what keeps it from being wired onto the client record page later.
    path(
        "user/<int:user_id>/soft_pull/add_spouse/",
        views.add_spouse,
        name="add_spouse",
    ),
    # "Pay off this one too" on an other-property lien (2026-10-26).
    path(
        "user/<int:user_id>/soft_pull/force_payoff/",
        views.force_soft_pull_payoff,
        name="force_soft_pull_payoff",
    ),
    path(
        "user/<int:user_id>/properties/rent/",
        views.save_property_rent,
        name="save_property_rent",
    ),
    path(
        "user/<int:user_id>/properties/titles/",
        views.pull_other_property_titles,
        name="pull_other_property_titles",
    ),
    # EXSTNGIMPL-299. Next to soft_pull_view, gated on is_dscr_level() -- a
    # non-DSCR client is redirected to their soft-pull page, not 404'd.
    path(
        "user/<int:user_id>/dscr_dashboard/",
        views.dscr_dashboard_view,
        name="dscr_dashboard_view",
    ),
    path(
        "user/<int:user_id>/dscr_dashboard/fico/",
        views.save_dscr_fico,
        name="save_dscr_fico",
    ),
    path(
        "user/<int:user_id>/dscr_dashboard/debts/",
        views.save_dscr_debts,
        name="save_dscr_debts",
    ),
    path(
        "user/<int:user_id>/dscr_dashboard/property/",
        views.save_dscr_property,
        name="save_dscr_property",
    ),
    path("household/<int:household_id>/", views.household_view, name="household_view"),
    path(
        "household/<int:household_id>/unlink/",
        views.household_unlink,
        name="household_unlink",
    ),
    path(
        "household/<int:household_id>/property/",
        views.household_property_save,
        name="household_property_save",
    ),
    path(
        "household/<int:household_id>/debt/",
        views.household_debt_save,
        name="household_debt_save",
    ),
    path(
        "household/<int:household_id>/member/<int:user_id>/details/",
        views.household_member_details_save,
        name="household_member_details_save",
    ),
    path(
        "user/<int:user_id>/toggle-favorite/",
        views.toggle_favorite_client,
        name="toggle_favorite_client",
    ),
    path(
        "user/<int:user_id>/datamoon-enrich/",
        views.datamoon_enrich,
        name="datamoon_enrich",
    ),
    path("health/", views.health_check, name="health_check"),
    path("health", views.health_check, name="health_check2"),
    path("screen-pop/", views.screen_pop, name="screen_pop"),
    path(
        "enriched-data/<int:user_id>/",
        views.enriched_data_view,
        name="enriched_data_view",
    ),
    path(
        "property-detail/<int:user_id>/",
        views.property_detail_view,
        name="property_detail_view",
    ),
    path(
        "property-timeline/<int:user_id>/",
        views.property_timeline_view,
        name="property_timeline_view",
    ),
    path(
        "property-timeline/<int:user_id>/refresh/",
        views.property_timeline_refresh,
        name="property_timeline_refresh",
    ),
    path("add-new-client", views.add_new_client_view, name="add_new_client"),
    path("save-new-client", views.save_new_client_view, name="save_new_client"),
    path("quick-register/", views.quick_register, name="quick_register"),
    path(
        "quick-register/zip-lookup/",
        views.quick_register_zip_lookup,
        name="quick_register_zip_lookup",
    ),
    path(
        "bulk-pdf-generation/",
        views.bulk_pdf_generation_view,
        name="bulk_pdf_generation",
    ),
    path(
        "bulk-pdf-generation-s3/",
        views.handle_bulk_pdf_generation_s3,
        name="bulk_pdf_generation_s3",
    ),
    path(
        "bulk-pdf-generation-status/<str:job_id>/",
        views.bulk_pdf_generation_status,
        name="bulk_pdf_generation_status",
    ),
    # Elementix investor search (prototype). Read-only, spends no credits.
    path("elementix/", views.elementix_search_view, name="elementix_search"),
    path("review-queue/", views.review_queue_view, name="review_queue"),
    path(
        "elementix/captured/",
        views.elementix_prospects_view,
        name="elementix_prospects",
    ),
    path(
        "elementix/person/<str:person_id>/",
        views.elementix_person_view,
        name="elementix_person",
    ),
    path(
        "elementix/person/<str:person_id>/create-record/",
        views.elementix_create_prospect,
        name="elementix_create_prospect",
    ),
    path(
        "elementix/captured/<int:prospect_id>/promote/",
        views.elementix_promote_prospect,
        name="elementix_promote_prospect",
    ),
    path(
        "elementix/client/<int:user_id>/",
        views.elementix_client_record,
        name="elementix_client_record",
    ),
    # EXSTNGIMPL-265 item 3 -- the DNC blacklist screen. Gated on
    # auth_app.can_manage_dnc, not on can_delete_client.
    path("dnc/", views.dnc_list_view, name="dnc_list"),
    path("dnc/<int:row_id>/remove/", views.dnc_remove, name="dnc_remove"),
    path("dnc/<int:row_id>/restore/", views.dnc_restore, name="dnc_restore"),
    # The product base rates. Gated on auth_app.can_manage_base_rates: the
    # client page's rate box reprices one file, this reprices every client.
    path("base-rates/", views.base_rates_view, name="base_rates"),
    # EXSTNGIMPL-265 item 1. Unauthenticated by design -- GHL cannot log in.
    # Guarded by a shared secret in the X-GoodLoan-Webhook-Secret header, and
    # it fails closed when that secret is not configured. GHL must be pointed
    # at this URL by hand; nothing arrives until Salvador does that.
    path("webhooks/ghl/dnd/", views.ghl_dnd_webhook, name="ghl_dnd_webhook"),
    # Broker routing API for V3 (EXSTNGIMPL-523/525/526). Service-token auth
    # (ROUTING_ENGINE_SECRET) plus the acting user; see sales_app/routing/api.py.
    path(
        "internal/routing/campaigns/", routing_api.campaigns, name="routing_campaigns"
    ),
    path(
        "internal/routing/campaigns/<int:campaign_id>/",
        routing_api.campaign_detail,
        name="routing_campaign_detail",
    ),
    path(
        "internal/routing/campaigns/<int:campaign_id>/ranking/",
        routing_api.campaign_ranking,
        name="routing_campaign_ranking",
    ),
    path(
        "internal/routing/campaigns/<int:campaign_id>/assign/",
        routing_api.campaign_assign,
        name="routing_campaign_assign",
    ),
    path(
        "internal/routing/campaigns/<int:campaign_id>/export/",
        routing_api.campaign_export,
        name="routing_campaign_export",
    ),
    path(
        "internal/routing/campaigns/<int:campaign_id>/drafts/",
        routing_api.campaign_drafts,
        name="routing_campaign_drafts",
    ),
    path(
        "internal/routing/campaigns/<int:campaign_id>/actions/",
        routing_api.campaign_actions,
        name="routing_campaign_actions",
    ),
    path(
        "internal/routing/campaigns/<int:campaign_id>/scoreboard/",
        routing_api.campaign_scoreboard,
        name="routing_campaign_scoreboard",
    ),
    path(
        "internal/routing/campaigns/<int:campaign_id>/feedback/",
        routing_api.campaign_feedback,
        name="routing_campaign_feedback",
    ),
    path(
        "internal/routing/campaigns/<int:campaign_id>/fair-lending/sign-off/",
        routing_api.campaign_sign_off,
        name="routing_campaign_sign_off",
    ),
    path(
        "internal/clients/<int:user_id>/master-mismo/",
        master_mismo.master_mismo_api,
        name="master_mismo",
    ),
    path(
        "internal/routing/reps/<int:rep_id>/profile/",
        routing_api.rep_profile,
        name="routing_rep_profile",
    ),
    path(
        "internal/routing/reps/<int:rep_id>/channel/",
        routing_api.rep_channel,
        name="routing_rep_channel",
    ),
    path(
        "internal/routing/my-assignments/",
        routing_api.my_assignments,
        name="routing_my_assignments",
    ),
    path(
        "internal/routing/weight-review/",
        routing_api.weight_review,
        name="routing_weight_review",
    ),
    path(
        "internal/routing/weights/", routing_api.apply_weights, name="routing_weights"
    ),
]

if settings.DEBUG:
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)
