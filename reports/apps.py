# App configuration for the "reports" app. Django reads this class when "reports" is listed in
# INSTALLED_APPS (config/settings.py), which is what lets the app's urls, views and templates be used.

# AppConfig is Django's base class for describing an installed app.
from django.apps import AppConfig


# ReportsConfig tells Django the settings for this app; Django creates it automatically at startup.
class ReportsConfig(AppConfig):
    # Type of automatic primary key for any model in this app (64-bit integer). The reports app has
    # no models of its own (it only reads other apps' data), so this is just the project default.
    default_auto_field = "django.db.models.BigAutoField"
    # The Python package name of the app (the folder "reports").
    name = "reports"
