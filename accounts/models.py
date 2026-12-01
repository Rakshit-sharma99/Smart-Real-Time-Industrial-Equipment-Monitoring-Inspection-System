"""Data models for staff roles and per-user restaurant profiles."""
from django.conf import settings
from django.db import models


class Role(models.TextChoices):
    """Supported staff roles used for server-side access control."""

    MANAGER = "MANAGER", "Manager"
    WAITER = "WAITER", "Waiter"
    RECEPTIONIST = "RECEPTIONIST", "Receptionist"


class StaffProfile(models.Model):
    """Extra data for a Django user: role and restaurant. Created automatically by a signal."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="profile",
    )
    # PROTECT avoids silently deleting staff profiles if a restaurant still exists in history.
    restaurant = models.ForeignKey(
        "tables.Restaurant",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="staff",
    )
    role = models.CharField(max_length=20, choices=Role.choices, default=Role.WAITER)
    # A manager (owner) can run more restaurants: they switch between them on the Cameras page.
    other_restaurants = models.ManyToManyField(
        "tables.Restaurant",
        blank=True,
        related_name="+",
        verbose_name="Also manages",
    )
    phone = models.CharField(max_length=20, blank=True)

    class Meta:
        ordering = ["user__username"]
        indexes = [
            models.Index(fields=["restaurant", "role"], name="staff_restaurant_role"),
        ]

    def __str__(self):
        return f"{self.user.username} ({self.get_role_display()})"
