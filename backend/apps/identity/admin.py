from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import User
from apps.access_control.audit import record_audit_event
from apps.access_control.models import AuditLog


@admin.register(User)
class LibraryUserAdmin(UserAdmin):

    fieldsets = UserAdmin.fieldsets + (
        (
            "Library role",
            {
                "fields": ("role", "display_name"),
            },
        ),
    )

    add_fieldsets = UserAdmin.add_fieldsets + (
        (
            "Library role",
            {
                "fields": ("role", "display_name"),
            },
        ),
    )

    list_display = (
        "username",
        "email",
        "display_name",
        "role",
        "is_active",
        "is_staff",
        "is_superuser",
        "date_joined",
    )

    list_filter = (
        "role",
        "is_active",
        "is_staff",
        "is_superuser",
    )

    search_fields = (
        "username",
        "email",
        "first_name",
        "last_name",
        "display_name",
    )

    ordering = ("username",)
    list_per_page = 25

    def save_model(self, request, obj, form, change):
        previous_role = None
        previous_is_active = None

        if change:
            previous_values = (
                User.objects
                .filter(pk=obj.pk)
                .values("role", "is_active")
                .first()
            )

            if previous_values is not None:
                previous_role = previous_values["role"]
                previous_is_active = previous_values["is_active"]

        super().save_model(request, obj, form, change)

        if previous_role is not None and previous_role != obj.role:
            record_audit_event(
                actor=request.user,
                action="USER_ROLE_CHANGED",
                target_type="User",
                target_id=obj.pk,
                target_label=obj.display_name or obj.username,
                source=AuditLog.Source.ADMIN,
                details={
                    "previous_role": previous_role,
                    "new_role": obj.role,
                },
            )

        if (
            previous_is_active is not None
            and previous_is_active != obj.is_active
        ):
            record_audit_event(
                actor=request.user,
                action="USER_STATUS_CHANGED",
                target_type="User",
                target_id=obj.pk,
                target_label=obj.display_name or obj.username,
                source=AuditLog.Source.ADMIN,
                details={
                    "previous_is_active": previous_is_active,
                    "new_is_active": obj.is_active,
                },
            )
