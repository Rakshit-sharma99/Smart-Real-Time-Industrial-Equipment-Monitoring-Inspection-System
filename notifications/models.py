"""Data model for per-recipient in-app staff notifications."""
# Defines the Notification table: one row per alert per staff member (if 3 managers are alerted, 3 rows).
# Rows are created by notifications/services.py (called from tables/ and tasks/ services), listed by
# notifications/views.py, and counted for the bell badge by core/context_processors.py.

# settings: for settings.AUTH_USER_MODEL, the recommended way to refer to the user model.
from django.conf import settings
# models: Django's ORM base classes and field types.
from django.db import models
# timezone: timezone.now gives the current time as a timezone-aware datetime (USE_TZ).
from django.utils import timezone

# Restaurant: every notification belongs to one restaurant (tables/models.py).
from tables.models import Restaurant


# One in-app alert for one staff member, shown in the bell dropdown and on the Notifications page.
class Notification(models.Model):
    """Persistent alert shown in the notification bell and inbox for one staff member."""

    # A TextChoices enum nested inside the model, used as Notification.Kind.TABLE_READY etc.
    # Format: NAME = "value stored in the database", "human-readable label".
    class Kind(models.TextChoices):
        """Event categories emitted across inspections, tasks, bookings, and floor state."""

        INSPECTION = "INSPECTION", "Inspection completed"
        CLEANING_NEEDED = "CLEANING_NEEDED", "Table needs cleaning"
        TASK_ASSIGNED = "TASK_ASSIGNED", "Task assigned"
        TASK_REASSIGNED = "TASK_REASSIGNED", "Task reassigned"
        TASK_PRIORITY = "TASK_PRIORITY", "Task priority changed"
        TASK_COMPLETED = "TASK_COMPLETED", "Task completed"
        TASK_OVERDUE = "TASK_OVERDUE", "Task overdue"
        RESERVATION_CREATED = "RESERVATION_CREATED", "Reservation created"
        RESERVATION_CANCELLED = "RESERVATION_CANCELLED", "Reservation cancelled"
        RESERVATION_CONFIRMED = "RESERVATION_CONFIRMED", "Reservation confirmed"
        TABLE_READY = "TABLE_READY", "Table ready"
        BOOKING_AFFECTED = "BOOKING_AFFECTED", "Booking affected by a table change"
        # Added later; see migration 0002_waiter_response.
        WAITER_NEEDED = "WAITER_NEEDED", "Guests waiting for a waiter"

    # Who receives this alert. CASCADE: deleting a user deletes their notifications.
    # related_name="notifications" gives user.notifications.all().
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notifications",
    )
    # Which restaurant the alert is about. CASCADE: deleting a restaurant deletes its notifications.
    restaurant = models.ForeignKey(
        Restaurant,
        on_delete=models.CASCADE,
        related_name="notifications",
    )
    # The event type; max_length=25 fits the longest values (21 characters, e.g. "RESERVATION_CANCELLED").
    kind = models.CharField(max_length=25, choices=Kind.choices)
    # Short headline, e.g. "T6 needs cleaning".
    title = models.CharField(max_length=160)
    # Optional longer text (blank=True allows an empty string).
    message = models.TextField(blank=True)
    # Optional site path to open when the notification is clicked (see open_notification in views.py).
    link = models.CharField(max_length=200, blank=True)
    # Unread until the user opens it or presses "mark all read".
    is_read = models.BooleanField(default=False)
    # default=timezone.now (the function, not its result), so Django calls it for each new row.
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        # Newest first; "-id" breaks ties when two rows have the same timestamp.
        ordering = ["-created_at", "-id"]
        indexes = [
            # Matches the inbox queries: filter by recipient (and is_read), newest first.
            # Makes the bell's unread count and latest-8 list fast even with many rows.
            models.Index(fields=["recipient", "is_read", "-created_at"], name="notification_inbox"),
        ]

    # Text shown in the admin and shell, e.g. "anna - T6 needs cleaning".
    def __str__(self):
        return f"{self.recipient} - {self.title}"
