
from django.contrib import admin
from django.utils import timezone

from .models import SubscriptionPlan, UserSubscription


class SubscriptionDateFilter(admin.SimpleListFilter):
    title = "Subscription date validity"
    parameter_name = "date_validity"

    def lookups(self, request, model_admin):
        return (
            ("current", "Currently valid"),
            ("expired", "Expired by date"),
            ("scheduled", "Not started yet"),
        )

    def queryset(self, request, queryset):
        now = timezone.now()

        if self.value() == "current":
            return queryset.filter(
                status=UserSubscription.Status.ACTIVE,
                start_date__lte=now,
                end_date__gt=now,
                user__is_active=True,
            )

        if self.value() == "expired":
            return queryset.filter(
                end_date__lte=now,
            )

        if self.value() == "scheduled":
            return queryset.filter(
                status=UserSubscription.Status.ACTIVE,
                start_date__gt=now,
            )

        return queryset


@admin.register(SubscriptionPlan)
class SubscriptionPlanAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "duration_days",
        "price",
        "is_active",
        "created_at",
    )

    list_filter = (
        "is_active",
        "created_at",
    )

    search_fields = (
        "name",
        "description",
    )

    ordering = ("price", "name")
    list_per_page = 25
    date_hierarchy = "created_at"


@admin.register(UserSubscription)
class UserSubscriptionAdmin(admin.ModelAdmin):
    list_display = (
        "user",
        "plan",
        "start_date",
        "end_date",
        "status",
        "is_currently_valid",
    )

    list_filter = (
        "status",
        "plan",
        SubscriptionDateFilter,
    )

    search_fields = (
        "user__username",
        "user__email",
        "user__display_name",
        "plan__name",
    )

    list_select_related = (
        "user",
        "plan",
    )

    readonly_fields = (
        "created_at",
    )

    ordering = ("-created_at",)
    list_per_page = 25
    date_hierarchy = "start_date"

    @admin.display(
        boolean=True,
        description="Currently valid",
    )
    def is_currently_valid(self, obj):
        return obj.is_valid
