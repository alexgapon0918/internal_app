"""Mounted at /internal/ by sales_app/urls.py. Trailing slashes throughout:
APPEND_SLASH cannot redirect a PATCH or POST, so callers must send them."""

from django.urls import path

from . import views

urlpatterns = [
    path("token", views.token, name="internal_api_token"),
    path("token/", views.token),
    path("token/refresh/", views.token_refresh, name="internal_api_token_refresh"),
    path("me/", views.me, name="internal_api_me"),
    path("clients/", views.client_list, name="internal_api_clients"),
    path(
        "clients/<int:user_id>/",
        views.client_detail,
        name="internal_api_client",
    ),
    path(
        "clients/<int:user_id>/calculated/",
        views.client_calculated,
        name="internal_api_client_calculated",
    ),
    path(
        "clients/<int:user_id>/dscr/",
        views.client_dscr,
        name="internal_api_client_dscr",
    ),
    path("pipeline/", views.pipeline, name="internal_api_pipeline"),
    path(
        "opportunities/<uuid:opportunity_id>/timeline/",
        views.opportunity_timeline,
        name="internal_api_opportunity_timeline",
    ),
    path("schema/", views.schema, name="internal_api_schema"),
    path("pricing/rate/", views.pricing_rate, name="internal_api_pricing_rate"),
]
