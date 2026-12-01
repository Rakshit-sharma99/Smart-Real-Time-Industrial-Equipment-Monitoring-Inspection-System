"""Authentication, self-service profile, and manager staff-administration forms."""
# All forms used by accounts/views.py live here:
#   LoginForm                  -> login page
#   StyledPasswordChangeForm   -> a user changes their own password (needs the old one)
#   StyledSetPasswordForm      -> a manager resets a staff member's password (no old one needed)
#   ProfileForm                -> a user edits their own name, email and phone
#   StaffCreateForm            -> a manager adds a new staff member to their restaurant
#   StaffUpdateForm            -> a manager edits a staff member's role, details and active status
# Name/email/is_active live on Django's User; role/phone/restaurant live on StaffProfile, so several
# forms save to both models.

# forms: Django's form library (Form, ModelForm, CharField, ChoiceField, validation errors).
from django import forms
# Django's built-in auth forms. We reuse them so password checking, hashing and validation are done
# by Django, not by our own code: AuthenticationForm (login), PasswordChangeForm (old + new password),
# SetPasswordForm (new password only) and UserCreationForm (username + two password fields).
from django.contrib.auth.forms import AuthenticationForm, PasswordChangeForm, SetPasswordForm, UserCreationForm
# User: the built-in user model; the ModelForms below edit User fields.
from django.contrib.auth.models import User

# BootstrapFormMixin (core/forms.py): adds Bootstrap CSS classes to every widget and marks fields with
# errors as "is-invalid", so templates can simply render {{ form }} fields.
from core.forms import BootstrapFormMixin

# Role: the Manager / Waiter / Receptionist choices (accounts/models.py), used for the role dropdown.
from .models import Role


# Helper used by the forms' save() methods. Sets fields on the user's StaffProfile and saves them.
# user.profile works because StaffProfile.user has related_name="profile"; the profile already exists
# because the post_save signal (signals.py) creates one for every new user.
def _update_profile(user, **fields):
    """Persist one or more StaffProfile attributes for `user`."""
    profile = user.profile
    # Set each given attribute, e.g. fields = {"phone": "...", "role": "WAITER"}.
    for attr, value in fields.items():
        setattr(profile, attr, value)
    # update_fields: only these columns are written in the UPDATE query (list(fields) = the dict's keys).
    profile.save(update_fields=list(fields))


# Login form used by LoginView (views.py). All behaviour (checking username/password, refusing
# inactive users) comes from Django's AuthenticationForm; the mixin only adds Bootstrap styling.
# Mixin first in the bases so its __init__ runs around the parent's (Python's method resolution order).
class LoginForm(BootstrapFormMixin, AuthenticationForm):
    """Bootstrap-styled login form."""


# Used by PasswordChangeView (views.py, URL accounts:password_change). Django's form checks the old
# password is correct, the two new passwords match, and runs AUTH_PASSWORD_VALIDATORS from settings.
class StyledPasswordChangeForm(BootstrapFormMixin, PasswordChangeForm):
    """Bootstrap-styled self-service password change form."""


# Used by the staff_password view: a manager sets a new password for a staff member.
# SetPasswordForm does not ask for the old password; it still checks the two new ones match
# and runs the password validators.
class StyledSetPasswordForm(BootstrapFormMixin, SetPasswordForm):
    """Bootstrap-styled manager password reset form."""


# ModelForm for the "My profile" page (ProfileView in views.py). It edits the User's own fields
# and adds an extra "phone" field that is stored on StaffProfile instead.
class ProfileForm(BootstrapFormMixin, forms.ModelForm):
    """Allows a signed-in staff member to update their name, email, and phone."""

    # Extra, non-model field. required=False so phone can be left empty (the model field is blank=True).
    # max_length=20 matches StaffProfile.phone.
    phone = forms.CharField(max_length=20, required=False)

    # Meta tells the ModelForm which model and which fields to build form fields from.
    class Meta:
        model = User
        # Only these User fields can be edited here; username, password, is_active etc. cannot.
        fields = ["first_name", "last_name", "email"]

    # Runs when the form is created. self.instance is the User being edited (set by UpdateView).
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Pre-fill the phone box with the current value from the profile, since it is not a User field.
        self.fields["phone"].initial = self.instance.profile.phone

    # Called by UpdateView after is_valid(). Saves the User fields, then the phone on the profile.
    def save(self, commit=True):
        # ModelForm.save writes first_name/last_name/email to the User row (if commit=True).
        user = super().save(commit=commit)
        if commit:
            # cleaned_data holds the validated form values.
            _update_profile(user, phone=self.cleaned_data["phone"])
        return user


# Used by the staff_create view (URL accounts:staff_create, manager only).
# UserCreationForm already provides username + password1 + password2 with matching and strength checks,
# and hashes the password on save. We add role and phone, which go onto the StaffProfile.
class StaffCreateForm(BootstrapFormMixin, UserCreationForm):
    """Creates a new staff user and links their StaffProfile to the active restaurant."""

    # Dropdown of the three roles; Waiter is pre-selected.
    role = forms.ChoiceField(choices=Role.choices, initial=Role.WAITER)
    phone = forms.CharField(max_length=20, required=False)

    # Inherit UserCreationForm.Meta (keeps its settings, e.g. username field class) and add our fields.
    class Meta(UserCreationForm.Meta):
        model = User
        fields = ["username", "first_name", "last_name", "email"]

    # restaurant is a keyword-only argument passed by the view (request.restaurant). It is NOT a form
    # field, so a manager cannot choose another restaurant by editing the HTML: new staff always join
    # the manager's active restaurant.
    def __init__(self, *args, restaurant=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.restaurant = restaurant

    def save(self, commit=True):
        # Creates the User row with a hashed password. Saving the User fires the post_save signal,
        # which creates the StaffProfile (as Waiter, or Manager for a superuser).
        user = super().save(commit=commit)
        if commit:
            # Now overwrite the profile with the chosen role, phone, and the manager's restaurant.
            _update_profile(
                user,
                role=self.cleaned_data["role"],
                phone=self.cleaned_data["phone"],
                restaurant=self.restaurant,
            )
        return user


# Used by the staff_edit view (URL accounts:staff_edit, manager only).
# Edits User fields (name, email, is_active) plus role and phone on the profile.
class StaffUpdateForm(BootstrapFormMixin, forms.ModelForm):
    """A manager edits a staff member. Managers cannot lock themselves out."""

    role = forms.ChoiceField(choices=Role.choices)
    phone = forms.CharField(max_length=20, required=False)

    class Meta:
        model = User
        # is_active: unticking it stops the user logging in (Django refuses inactive users),
        # without deleting their account or history.
        fields = ["first_name", "last_name", "email", "is_active"]
        # Friendlier label for the checkbox.
        labels = {"is_active": "Account active (can log in)"}

    # acting_user = the manager who is logged in (request.user), passed by the view. Needed by clean().
    def __init__(self, *args, acting_user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.acting_user = acting_user
        # Pre-fill role and phone from the profile of the staff member being edited.
        self.fields["role"].initial = self.instance.profile.role
        self.fields["phone"].initial = self.instance.profile.phone

    # clean() is Django's hook for validation that involves several fields; it runs inside is_valid().
    def clean(self):
        cleaned = super().clean()
        # Only applies when the manager is editing their OWN account (same primary key).
        if self.acting_user is not None and self.instance.pk == self.acting_user.pk:
            # Stop a manager deactivating themselves (they could no longer log in).
            if not cleaned.get("is_active", True):
                self.add_error("is_active", "You cannot deactivate your own account.")
            # Stop a manager demoting themselves (they would lose access to these staff pages).
            if cleaned.get("role") != Role.MANAGER:
                self.add_error("role", "You cannot remove your own Manager role.")
        # add_error attaches the message to that field and makes is_valid() return False.
        return cleaned

    def save(self, commit=True):
        # Save the User fields (name, email, is_active).
        user = super().save(commit=commit)
        if commit:
            # Save role and phone on the profile. The restaurant is not changed here.
            _update_profile(
                user,
                role=self.cleaned_data["role"],
                phone=self.cleaned_data["phone"],
            )
        return user
