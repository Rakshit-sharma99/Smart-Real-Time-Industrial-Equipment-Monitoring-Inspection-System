"""In-app alerts and real-time notification delivery for RestaurantSpy."""
# This file marks the "notifications" folder as a Python package so Django can import it as an app.
# The app stores one Notification row per staff member (models.py), creates and pushes them
# (services.py, called from tables/ and tasks/ services) and shows the bell menu and inbox (views.py).
# It is listed in INSTALLED_APPS in config/settings.py.
