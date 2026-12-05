from django.urls import path

from apps.dashboard.views import (
    DashboardOverviewView,
    ResourceActivityReportView,
)

urlpatterns = [
    path(
        "dashboard/overview/",
        DashboardOverviewView.as_view(),
        name="dashboard-overview",
    ),
    path(
        "dashboard/resource-activity/",
        ResourceActivityReportView.as_view(),
        name="dashboard-resource-activity",
    ),
]
