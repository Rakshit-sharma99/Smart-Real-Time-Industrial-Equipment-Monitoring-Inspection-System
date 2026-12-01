"""Django application configuration for the notifications app."""
# Every Django app has an AppConfig class. Django uses this one because "notifications" is listed in
# INSTALLED_APPS (config/settings.py). This app needs no start-up code, so there is no ready() method.

# AppConfig: the base class Django uses to describe an installed app.
from django.apps import AppConfig


# Configuration object for the notifications app; Django creates it once at startup.
class NotificationsConfig(AppConfig):
    """Registers the notifications app with Django."""

    # Primary keys of this app's models are 64-bit auto-increment integers (BigAutoField).
    default_auto_field = "django.db.models.BigAutoField"
    # The Python package path of the app; must match the folder name.
    name = "notifications"
