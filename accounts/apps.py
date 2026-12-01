"""Django application configuration for the accounts app."""
# Every Django app has an AppConfig class. Django finds this one because "accounts" is in
# INSTALLED_APPS. Its main job here is to connect the signal in signals.py when Django starts.

# AppConfig: the base class Django uses to describe and set up an installed app.
from django.apps import AppConfig


# Configuration object for the accounts app; Django creates it once at startup.
class AccountsConfig(AppConfig):
    """Configures the accounts app and registers its signal handlers."""

    # Primary keys of this app's models are 64-bit auto-increment integers (BigAutoField).
    default_auto_field = "django.db.models.BigAutoField"
    # The Python package path of the app; must match the folder name.
    name = "accounts"

    # Django calls ready() once, after all apps and models are loaded.
    # Importing signals.py here runs its @receiver decorator, which connects the post_save handler.
    # It is imported inside ready() (not at the top) because models are not ready at import time.
    def ready(self):
        """Import signal receivers once the app registry is populated."""
        from . import signals  # noqa: F401  (connects the profile signal)
