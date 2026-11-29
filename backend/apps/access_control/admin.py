from django.contrib import admin
from django.db.models import Q
from django.utils import timezone

from apps.access_control.models import (
    AccessGroup,
    AccessGroupMembership,
    AccessGrant,
    AuditLog,
    SubscriptionPlanResource,
)


class GrantValidityFilter(admin.SimpleListFilter):
    title = "Grant validity"
    parameter_name = "validity"

    def lookups(self, request, model_admin):
        return (
            ("active", "Currently active"),
            ("expired", "Expired"),
            ("scheduled", "Scheduled"),
        )

    def queryset(self, request, queryset):
        now = timezone.now()

        if self.value() == "active":
            return queryset.filter(
                Q(valid_from__isnull=True) | Q(valid_from__lte=now),
                Q(valid_until__isnull=True) | Q(valid_until__gt=now),
            )

        if self.value() == "expired":
            return queryset.filter(valid_until__lte=now)

        if self.value() == "scheduled":
            return queryset.filter(valid_from__gt=now)

        return queryset


@admin.register(AccessGroup)
class AccessGroupAdmin(admin.ModelAdmin):
    list_display = ("name", "is_active", "created_at")
    list_filter = ("is_active", "created_at")
    search_fields = ("name", "description")
    ordering = ("name",)
    list_per_page = 25


@admin.register(AccessGroupMembership)
class AccessGroupMembershipAdmin(admin.ModelAdmin):
    list_display = ("group", "user", "joined_at")
    list_filter = ("group", "joined_at")
    search_fields = (
        "group__name",
        "user__username",
        "user__email",
        "user__display_name",
    )
    list_select_related = ("group", "user")
    ordering = ("-joined_at",)
    list_per_page = 25


@admin.register(AccessGrant)
class AccessGrantAdmin(admin.ModelAdmin):
    list_display = (
        "resource",
        "collection",
        "user",
        "group",
        "operation",
        "valid_from",
        "valid_until",
        "created_by",
        "created_at",
    )
    list_filter = ("operation", GrantValidityFilter, "created_at")
    search_fields = (
        "resource__title",
        "collection__name",
        "user__username",
        "user__email",
        "user__display_name",
        "group__name",
        "created_by__username",
    )
    list_select_related = (
        "resource",
        "collection",
        "user",
        "group",
        "created_by",
    )
    readonly_fields = ("created_at",)
    ordering = ("-created_at",)
    date_hierarchy = "created_at"
    list_per_page = 25


@admin.register(SubscriptionPlanResource)
class SubscriptionPlanResourceAdmin(admin.ModelAdmin):
    list_display = ("plan", "resource", "operation")
    list_filter = ("operation", "plan")
    search_fields = ("plan__name", "resource__title")
    list_select_related = ("plan", "resource")
    list_per_page = 25


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = (
        "created_at",
        "actor",
        "action",
        "target_type",
        "target_id",
        "target_label",
        "result",
        "source",
    )
    list_filter = (
        "action",
        "target_type",
        "result",
        "source",
        "created_at",
    )
    search_fields = (
        "actor__username",
        "actor__email",
        "action",
        "target_type",
        "target_id",
        "target_label",
    )
    list_select_related = ("actor",)
    readonly_fields = (
        "actor",
        "action",
        "target_type",
        "target_id",
        "target_label",
        "result",
        "source",
        "details",
        "created_at",
    )
    ordering = ("-created_at", "-id")
    date_hierarchy = "created_at"
    list_per_page = 50

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
