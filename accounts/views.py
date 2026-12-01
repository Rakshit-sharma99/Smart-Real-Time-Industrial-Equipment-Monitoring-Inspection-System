"""Authentication, self-service profile, and manager staff-management views."""
# The views behind accounts/urls.py:
#   LoginView                       -> /accounts/login/ (with protection against password guessing)
#   profile / password_change       -> a staff member's own settings pages
#   staff_list / staff_create /
#   staff_edit / staff_password     -> manager-only pages to manage staff of their restaurant
# request.restaurant used below is set on every request by core/middleware.py (RestaurantMiddleware).

# settings: read LOGIN_MAX_FAILED_ATTEMPTS and LOGIN_LOCKOUT_SECONDS (defined in config/settings.py).
from django.conf import settings
# messages: one-time "flash" messages shown on the next page (e.g. "Password was reset.").
from django.contrib import messages
# auth_views: Django's built-in LoginView and PasswordChangeView, which we extend below.
from django.contrib.auth import views as auth_views
# User: the built-in user model; staff_of() queries it.
from django.contrib.auth.models import User
# SuccessMessageMixin: adds `success_message` as a flash message after a form view succeeds.
from django.contrib.messages.views import SuccessMessageMixin
# cache: Django's cache (local memory, see CACHES in settings). Stores the failed-login counters.
from django.core.cache import cache
# get_object_or_404: fetch a row or return 404, so another restaurant's ids look like they don't exist.
# redirect: send the browser to another URL (by URL name). render: build an HTML response from a template.
from django.shortcuts import get_object_or_404, redirect, render
# reverse_lazy: turns a URL name into a path, but only when first used (class attributes are
# evaluated at import time, before the URL configuration is loaded).
from django.urls import reverse_lazy
# UpdateView: generic class-based view that shows a form for an object and saves it on POST.
from django.views.generic import UpdateView

# Access-control decorators from core/permissions.py. manager_required: only Managers linked to a
# restaurant; staff_required: any of the three roles linked to a restaurant. Others get 403
# (or are sent to the login page if not logged in).
from core.permissions import manager_required, staff_required

# Our forms (accounts/forms.py).
from .forms import (LoginForm, ProfileForm, StaffCreateForm, StaffUpdateForm, StyledPasswordChangeForm,
                    StyledSetPasswordForm)


# URL: accounts:login. Extends Django's LoginView, which shows the form on GET, checks the
# username/password on POST, logs the user in and redirects (to LOGIN_REDIRECT_URL or ?next=).
class LoginView(auth_views.LoginView):
    """
    Django's login, plus brute-force protection: after LOGIN_MAX_FAILED_ATTEMPTS
    wrong passwords for one username from one IP address, further attempts are
    refused for LOGIN_LOCKOUT_SECONDS.
    """

    template_name = "registration/login.html"
    # Use our Bootstrap-styled form instead of the plain AuthenticationForm.
    authentication_form = LoginForm
    # A user who is already logged in and opens the login page is redirected instead of seeing the form.
    redirect_authenticated_user = True

    # @staticmethod: does not need self; called as self.attempts_key(request).
    # Returns a string like "login-failures:127.0.0.1:anna" used as the cache key.
    @staticmethod
    def attempts_key(request):
        """Build the cache key tracking failed logins per client IP and username."""
        # Normalise the typed username (trim spaces, lowercase) and cap it at 150 characters,
        # Django's maximum username length, so the key stays short.
        username = request.POST.get("username", "").strip().lower()[:150]
        # REMOTE_ADDR is the client's IP address as seen by the server.
        return f"login-failures:{request.META.get('REMOTE_ADDR', '')}:{username}"

    # True when this IP + username already has too many failures (counter missing -> 0).
    def _is_locked_out(self, request):
        """Return True once failed login attempts reach LOGIN_MAX_FAILED_ATTEMPTS."""
        return cache.get(self.attempts_key(request), 0) >= settings.LOGIN_MAX_FAILED_ATTEMPTS

    # Runs when the login form is submitted (HTTP POST).
    def post(self, request, *args, **kwargs):
        # Check the lockout BEFORE the password: while locked out, the password is not tested at all,
        # so even a correct guess cannot get in.
        if self._is_locked_out(request):
            # Show an empty login form (AuthenticationForm takes the request as its first argument,
            # no data) with locked_out=True so the template shows the "too many attempts" message.
            context = self.get_context_data(form=self.get_form_class()(request), locked_out=True)
            # HTTP 429 = "Too Many Requests".
            return self.render_to_response(context, status=429)
        # Not locked out: normal Django login handling (validates and calls form_valid / form_invalid).
        return super().post(request, *args, **kwargs)

    # Called by Django when the username/password is wrong.
    def form_invalid(self, form):
        key = self.attempts_key(self.request)
        # cache.add only sets the key if it does not exist yet: start the counter at 0 with an expiry of
        # LOGIN_LOCKOUT_SECONDS. An existing counter is left alone.
        cache.add(key, 0, settings.LOGIN_LOCKOUT_SECONDS)
        # Add one failed attempt.
        cache.incr(key)
        # Re-show the form with Django's "Please enter a correct username and password" error.
        return super().form_invalid(form)

    # Called by Django when the login is correct.
    def form_valid(self, form):
        # Successful login: reset the failure counter for this IP + username.
        cache.delete(self.attempts_key(self.request))
        # Django logs the user in (creates the session) and redirects.
        return super().form_valid(form)


# URL: accounts:password_change (wrapped with staff_required at the bottom of this file).
# Django's PasswordChangeView saves the new password and keeps the user logged in (it updates the
# session's auth hash so changing the password does not log you out).
class PasswordChangeView(SuccessMessageMixin, auth_views.PasswordChangeView):
    """Self-service password update for the currently signed-in staff user."""

    template_name = "accounts/password_change.html"
    form_class = StyledPasswordChangeForm
    # After success, go back to the profile page.
    success_url = reverse_lazy("accounts:profile")
    # Flash message added by SuccessMessageMixin.
    success_message = "Your password was changed."
    # Extra template variables: page title and which settings tab is highlighted.
    extra_context = {"page_title": "Change password", "settings_tab": "password"}


# URL: accounts:profile (wrapped with staff_required below). UpdateView shows ProfileForm filled with
# the object's data on GET and saves it on POST, then redirects to success_url.
class ProfileView(SuccessMessageMixin, UpdateView):
    """Self-service profile editor for the currently signed-in staff user."""

    template_name = "accounts/profile.html"
    form_class = ProfileForm
    success_url = reverse_lazy("accounts:profile")
    success_message = "Profile saved."
    extra_context = {"page_title": "My profile", "settings_tab": "profile"}

    # UpdateView normally loads the object using a pk from the URL. Here the object is always the
    # logged-in user, so nobody can edit another person's profile by changing the URL.
    def get_object(self, queryset=None):
        return self.request.user


# --- Staff management (managers, own restaurant only) ------------------------------------------


# Helper used by all staff views below. Returns a QuerySet of users whose profile.restaurant is this
# restaurant. Restaurant scoping: a manager can only ever see/edit staff of their own restaurant.
# select_related("profile") joins the profile table in the same SQL query, so reading
# user.profile in the template does not run one extra query per user (avoids the "N+1" problem).
def staff_of(restaurant):
    """Return users linked to `restaurant`, eagerly loading their StaffProfile."""
    return User.objects.filter(profile__restaurant=restaurant).select_related("profile")


# URL: accounts:staff_list (GET /accounts/staff/). Manager only (decorator raises 403 for others).
# Returns the staff list page.
@manager_required
def staff_list(request):
    """List all staff accounts belonging to the active restaurant."""
    # Sort by role, then first name, then username.
    staff = staff_of(request.restaurant).order_by("profile__role", "first_name", "username")
    return render(request, "accounts/staff_list.html", {"staff": staff, "page_title": "Staff"})


# URL: accounts:staff_create (/accounts/staff/new/), "Add staff member" button. Manager only.
# GET shows an empty form; POST validates, creates the user and redirects to the staff list.
@manager_required
def staff_create(request):
    """Create a new staff user assigned to the manager's active restaurant."""
    # `request.POST or None`: on GET this passes None, giving an unbound (empty, not validated) form.
    # restaurant comes from the server (request.restaurant), never from the submitted form.
    form = StaffCreateForm(request.POST or None, restaurant=request.restaurant)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        messages.success(request, f"{user.username} added as {user.profile.get_role_display()}.")
        # Redirect after a successful POST (Post/Redirect/Get) so refreshing the page does not resubmit.
        return redirect("accounts:staff_list")
    # GET, or POST with errors: show the form again (with error messages if any).
    return render(request, "accounts/staff_form.html", {"form": form, "page_title": "Add staff member"})


# URL: accounts:staff_edit (/accounts/staff/<pk>/edit/). Manager only.
@manager_required
def staff_edit(request, pk):
    """Update role, contact info, or active status for a staff member."""
    # Look the user up ONLY among this restaurant's staff: an id from another restaurant gives 404.
    member = get_object_or_404(staff_of(request.restaurant), pk=pk)
    # instance=member: the ModelForm edits this existing user. acting_user lets the form stop a manager
    # from deactivating or demoting themselves.
    form = StaffUpdateForm(request.POST or None, instance=member, acting_user=request.user)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"{member.username} updated.")
        return redirect("accounts:staff_list")
    return render(request, "accounts/staff_form.html", {"form": form, "member": member, "page_title": f"Edit {member.username}"})


# URL: accounts:staff_password (/accounts/staff/<pk>/password/). Manager only.
# Lets a manager set a new password for a staff member who forgot theirs.
@manager_required
def staff_password(request, pk):
    """Reset a staff member's password without requiring their previous password."""
    # Same restaurant scoping as staff_edit.
    member = get_object_or_404(staff_of(request.restaurant), pk=pk)
    # SetPasswordForm takes the user whose password is being set as its first argument.
    form = StyledSetPasswordForm(member, request.POST or None)
    if request.method == "POST" and form.is_valid():
        # Saves the new password (hashed). Sessions the member already has stop being valid, because
        # Django ties each session to a hash of the user's password.
        form.save()
        messages.success(request, f"Password for {member.username} was reset.")
        return redirect("accounts:staff_list")
    return render(
        request,
        "accounts/staff_password.html",
        {"form": form, "member": member, "page_title": f"Reset password: {member.username}"},
    )


# Class-based views are turned into functions with .as_view() and then wrapped with the
# staff_required decorator, so only logged-in staff (any role) with a restaurant can open them.
# accounts/urls.py uses these two names.
profile = staff_required(ProfileView.as_view())
password_change = staff_required(PasswordChangeView.as_view())
