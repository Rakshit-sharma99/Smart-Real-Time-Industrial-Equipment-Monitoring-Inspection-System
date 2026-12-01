# URL routes for the notification pages. config/urls.py includes this file under "notifications/",
# so "" here is /notifications/. Templates refer to them by name, e.g. {% url 'notifications:open' n.pk %}.
# (The JSON API views are routed separately in config/api_urls.py under /api/v1/notifications/.)

# path(): defines one URL pattern -> view, with a name for reverse lookups.
from django.urls import path

# Our views (notifications/views.py).
from . import views

# Namespace: names are used as "notifications:<name>".
app_name = "notifications"

urlpatterns = [
    # Full inbox page.
    path("", views.notification_list, name="list"),
    # HTML fragment for the bell dropdown, re-fetched by static/js/live.js when an event arrives.
    path("menu/", views.menu_fragment, name="menu"),
    # "Mark all as read" button (POST only).
    path("read-all/", views.mark_all_read, name="mark_all_read"),
    # Clicking one notification (POST only); <int:pk> passes the notification id to the view.
    path("<int:pk>/open/", views.open_notification, name="open"),
]
