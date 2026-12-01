"""Django application configuration for the reservations app."""
# apps.py: Django reads this AppConfig when it starts up and finds "reservations" in INSTALLED_APPS.
# It tells Django the app's name and which primary-key type new models get by default.

# AppConfig is Django's base class for describing an installed app.
from django.apps import AppConfig


# The configuration class for this app; Django picks it up automatically (it is the only AppConfig here).
class ReservationsConfig(AppConfig):
    """Registers the reservations app with Django."""

    # Models without an explicit primary key get a 64-bit auto-increment "id" (BigAutoField).
    default_auto_field = "django.db.models.BigAutoField"
    # The Python import path of the app; must match the folder name and the INSTALLED_APPS entry.
    name = "reservations"
