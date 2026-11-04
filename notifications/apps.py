"""Django application configuration for the notifications app."""
from django.apps import AppConfig


class NotificationsConfig(AppConfig):
    """Registers the notifications app with Django."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "notifications"
