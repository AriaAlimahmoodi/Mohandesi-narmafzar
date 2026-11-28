
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import User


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
