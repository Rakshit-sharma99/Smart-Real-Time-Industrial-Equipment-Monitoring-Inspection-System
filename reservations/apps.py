"""Django application configuration for the reservations app."""
from django.apps import AppConfig


class ReservationsConfig(AppConfig):
    """Registers the reservations app with Django."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "reservations"
