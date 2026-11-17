from django.urls import path

from pipeline_core import views

urlpatterns = [
    path("dashboard-opened/", views.dashboard_opened, name="stage_dashboard_opened"),
    path("cam-opened/", views.cam_opened, name="stage_cam_opened"),
    path(
        "application-submitted/",
        views.application_submitted,
        name="stage_application_submitted",
    ),
]
