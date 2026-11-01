"""URL routes for staff authentication, profile management, and manager staff admin."""
from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

app_name = "accounts"

_AUTH_PATTERNS = [
    path("login/", views.LoginView.as_view(), name="login"),
    # Django's LogoutView only accepts POST, so a link or image tag cannot log you out.
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("profile/", views.profile, name="profile"),
    path("password/", views.password_change, name="password_change"),
]

_STAFF_PATTERNS = [
    path("staff/", views.staff_list, name="staff_list"),
    path("staff/new/", views.staff_create, name="staff_create"),
    path("staff/<int:pk>/edit/", views.staff_edit, name="staff_edit"),
    path("staff/<int:pk>/password/", views.staff_password, name="staff_password"),
]

urlpatterns = _AUTH_PATTERNS + _STAFF_PATTERNS
