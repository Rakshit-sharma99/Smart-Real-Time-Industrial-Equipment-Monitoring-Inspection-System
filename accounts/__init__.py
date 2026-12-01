"""Staff authentication, roles, and profile management for RestaurantSpy."""
# This file marks the "accounts" folder as a Python package so Django can import it as an app.
# The app holds: StaffProfile + Role (models.py), the auto-create-profile signal (signals.py),
# login/profile/password forms and views, and the manager's "Staff" pages.
# It is listed in INSTALLED_APPS in config/settings.py.
