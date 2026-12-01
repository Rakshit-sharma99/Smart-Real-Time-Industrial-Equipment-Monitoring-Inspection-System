"""Django admin configuration extending User with inline StaffProfile details."""
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.models import User

from .models import StaffProfile


class StaffProfileInline(admin.StackedInline):
    """Inline editor for StaffProfile inside the User change form."""

    model = StaffProfile
    can_delete = False
    filter_horizontal = ("other_restaurants",)


class UserWithProfileAdmin(UserAdmin):
    """User admin displaying each staff member's role and primary restaurant."""

    inlines = [StaffProfileInline]
    list_display = ("username", "first_name", "last_name", "role", "restaurant", "is_active", "is_superuser")

    @admin.display(description="Role")
    def role(self, user):
        profile = getattr(user, "profile", None)
        return profile.get_role_display() if profile is not None else "-"

    @admin.display(description="Restaurant")
    def restaurant(self, user):
        profile = getattr(user, "profile", None)
        return getattr(profile, "restaurant", None) or "-"


admin.site.unregister(User)
admin.site.register(User, UserWithProfileAdmin)


@admin.register(StaffProfile)
class StaffProfileAdmin(admin.ModelAdmin):
    """Standalone admin view for filtering and searching staff profiles."""

    list_display = ("user", "role", "restaurant", "phone")
    list_filter = ("role", "restaurant")
    search_fields = ("user__username", "user__first_name", "user__last_name", "phone")
    filter_horizontal = ("other_restaurants",)
