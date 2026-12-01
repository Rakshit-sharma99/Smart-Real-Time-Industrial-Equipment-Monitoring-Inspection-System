"""URL routes for staff authentication, profile management, and manager staff admin."""
# Maps URLs to views for the accounts app. config/urls.py includes this file under "accounts/",
# so e.g. "login/" here becomes /accounts/login/. Templates and views refer to these by name,
# e.g. {% url 'accounts:login' %} or redirect("accounts:staff_list").

# auth_views: Django's built-in auth views; we use its LogoutView directly.
from django.contrib.auth import views as auth_views
# path(): defines one URL pattern -> view, with an optional name for reverse lookups.
from django.urls import path

# Our views (accounts/views.py).
from . import views

# Namespace: URL names are used as "accounts:<name>", so they cannot clash with other apps' names.
app_name = "accounts"

# Sign-in, sign-out and the user's own settings pages (open to any logged-in staff member).
_AUTH_PATTERNS = [
    # .as_view() turns a class-based view into a function Django can call.
    path("login/", views.LoginView.as_view(), name="login"),
    # Django's LogoutView only accepts POST, so a link or image tag cannot log you out.
    # After logout Django redirects to LOGOUT_REDIRECT_URL (accounts:login, in settings).
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    # profile and password_change are already-wrapped views (staff_required + as_view) from views.py.
    path("profile/", views.profile, name="profile"),
    path("password/", views.password_change, name="password_change"),
]

# Manager-only staff administration. <int:pk> captures a whole number from the URL and passes it
# to the view as the "pk" argument (the User's id).
_STAFF_PATTERNS = [
    path("staff/", views.staff_list, name="staff_list"),
    path("staff/new/", views.staff_create, name="staff_create"),
    path("staff/<int:pk>/edit/", views.staff_edit, name="staff_edit"),
    path("staff/<int:pk>/password/", views.staff_password, name="staff_password"),
]

# Django reads the variable named urlpatterns; here it is simply both lists joined together.
urlpatterns = _AUTH_PATTERNS + _STAFF_PATTERNS
