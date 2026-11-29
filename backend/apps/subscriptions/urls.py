from django.urls import path

from .views import (
    SubscriptionPlanListView,
    MySubscriptionListView,
    CancelSubscriptionView,
    AdminSubscriptionPlanListCreateView,
    AdminSubscriptionPlanDetailView,
    AdminPlanCollectionListCreateView,
    AdminPlanCollectionDeleteView,
    AdminPlanResourceListCreateView,
    AdminPlanResourceDeleteView,
    AdminSubscriptionListCreateView,
    AdminSubscriptionActionView,
)

urlpatterns = [
    path(
        "subscription-plans/",
        SubscriptionPlanListView.as_view(),
        name="subscription-plan-list",
    ),
    path(
        "my-subscriptions/",
        MySubscriptionListView.as_view(),
        name="my-subscription-list",
    ),
    path(
        "my-subscriptions/<int:subscription_id>/cancel/",
        CancelSubscriptionView.as_view(),
        name="subscription-cancel",
    ),
    path(
        "admin/subscription-plans/",
        AdminSubscriptionPlanListCreateView.as_view(),
        name="admin-subscription-plan-list",
    ),
    path(
        "admin/subscription-plans/<int:pk>/",
        AdminSubscriptionPlanDetailView.as_view(),
        name="admin-subscription-plan-detail",
    ),
    path(
        "admin/subscription-plan-resources/",
        AdminPlanResourceListCreateView.as_view(),
        name="admin-subscription-plan-resource-list",
    ),
    path(
        "admin/subscription-plan-resources/<int:pk>/",
        AdminPlanResourceDeleteView.as_view(),
        name="admin-subscription-plan-resource-delete",
    ),
    path(
        "admin/subscriptions/",
        AdminSubscriptionListCreateView.as_view(),
        name="admin-subscription-list",
    ),
    path(
        "admin/subscriptions/<int:subscription_id>/<str:action>/",
        AdminSubscriptionActionView.as_view(),
        name="admin-subscription-action",
    ),
    path("admin/subscription-plan-collections/", AdminPlanCollectionListCreateView.as_view(), name="admin-subscription-plan-collection-list"),
    path("admin/subscription-plan-collections/<int:pk>/", AdminPlanCollectionDeleteView.as_view(), name="admin-subscription-plan-collection-delete"),
]
