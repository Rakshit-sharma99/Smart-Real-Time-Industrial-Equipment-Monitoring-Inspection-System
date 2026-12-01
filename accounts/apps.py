"""Django application configuration for the accounts app."""
from django.apps import AppConfig


class AccountsConfig(AppConfig):
    """Configures the accounts app and registers its signal handlers."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "accounts"

    def ready(self):
        """Import signal receivers once the app registry is populated."""
        from . import signals  # noqa: F401  (connects the profile signal)
