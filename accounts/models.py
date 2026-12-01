"""Data models for staff roles and per-user restaurant profiles."""
# Django's built-in User only has login data (username, password, name, email, is_active).
# This file adds a StaffProfile table that stores the app-specific data for each user:
# their Role and the Restaurant they work for. core/permissions.py reads these to decide what
# each person may do, and core/middleware.py uses them to set request.role and request.restaurant.

# settings: used for settings.AUTH_USER_MODEL, the recommended way to point at the user model.
from django.conf import settings
# models: Django's ORM base classes and field types.
from django.db import models


# TextChoices: a Django enum. Each member has a stored value ("MANAGER") and a human label ("Manager").
# Used as choices for StaffProfile.role and imported by forms, permissions and services across the app.
class Role(models.TextChoices):
    """Supported staff roles used for server-side access control."""

    # Format: NAME = "value stored in the database", "label shown to users"
    MANAGER = "MANAGER", "Manager"
    WAITER = "WAITER", "Waiter"
    RECEPTIONIST = "RECEPTIONIST", "Receptionist"


# One row per user. Created automatically by the post_save signal in signals.py.
class StaffProfile(models.Model):
    """Extra data for a Django user: role and restaurant. Created automatically by a signal."""

    # OneToOneField: each user has exactly one profile. CASCADE: deleting the user deletes the profile.
    # related_name="profile" lets code write user.profile to reach this row.
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="profile",
    )
    # PROTECT avoids silently deleting staff profiles if a restaurant still exists in history.
    # In practice: a Restaurant cannot be deleted while any profile still points to it
    # (Django raises ProtectedError). The model is given as the string "tables.Restaurant"
    # to avoid importing the tables app here.
    # null=True / blank=True: a user may have no restaurant yet (e.g. a new superuser); such a user is
    # refused by check_staff() in core/permissions.py. related_name="staff" gives restaurant.staff.
    restaurant = models.ForeignKey(
        "tables.Restaurant",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="staff",
    )
    # Stored as text such as "WAITER"; choices limits it to the three roles; new users default to Waiter.
    role = models.CharField(max_length=20, choices=Role.choices, default=Role.WAITER)
    # A manager (owner) can run more restaurants: they switch between them on the Cameras page.
    # ManyToManyField: Django creates a separate join table for it. blank=True: optional in forms.
    # related_name="+" means no reverse accessor is created on Restaurant (avoids clashing with "staff").
    # verbose_name is the label shown in the admin and forms.
    other_restaurants = models.ManyToManyField(
        "tables.Restaurant",
        blank=True,
        related_name="+",
        verbose_name="Also manages",
    )
    # Optional contact number. blank=True allows an empty string (no null needed for text fields).
    phone = models.CharField(max_length=20, blank=True)

    class Meta:
        # Default order for queries on this model: alphabetical by the linked user's username.
        ordering = ["user__username"]
        indexes = [
            # Database index on (restaurant, role) to speed up "staff of restaurant X with role Y" lookups,
            # e.g. notifications.services.staff_with_roles().
            models.Index(fields=["restaurant", "role"], name="staff_restaurant_role"),
        ]

    # Text shown for this object in the admin and shell, e.g. "anna (Waiter)".
    def __str__(self):
        return f"{self.user.username} ({self.get_role_display()})"
