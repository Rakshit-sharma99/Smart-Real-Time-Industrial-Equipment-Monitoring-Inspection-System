"""Authentication, self-service profile, and manager staff-administration forms."""
from django import forms
from django.contrib.auth.forms import AuthenticationForm, PasswordChangeForm, SetPasswordForm, UserCreationForm
from django.contrib.auth.models import User

from core.forms import BootstrapFormMixin

from .models import Role


def _update_profile(user, **fields):
    """Persist one or more StaffProfile attributes for `user`."""
    profile = user.profile
    for attr, value in fields.items():
        setattr(profile, attr, value)
    profile.save(update_fields=list(fields))


class LoginForm(BootstrapFormMixin, AuthenticationForm):
    """Bootstrap-styled login form."""


class StyledPasswordChangeForm(BootstrapFormMixin, PasswordChangeForm):
    """Bootstrap-styled self-service password change form."""


class StyledSetPasswordForm(BootstrapFormMixin, SetPasswordForm):
    """Bootstrap-styled manager password reset form."""


class ProfileForm(BootstrapFormMixin, forms.ModelForm):
    """Allows a signed-in staff member to update their name, email, and phone."""

    phone = forms.CharField(max_length=20, required=False)

    class Meta:
        model = User
        fields = ["first_name", "last_name", "email"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["phone"].initial = self.instance.profile.phone

    def save(self, commit=True):
        user = super().save(commit=commit)
        if commit:
            _update_profile(user, phone=self.cleaned_data["phone"])
        return user


class StaffCreateForm(BootstrapFormMixin, UserCreationForm):
    """Creates a new staff user and links their StaffProfile to the active restaurant."""

    role = forms.ChoiceField(choices=Role.choices, initial=Role.WAITER)
    phone = forms.CharField(max_length=20, required=False)

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ["username", "first_name", "last_name", "email"]

    def __init__(self, *args, restaurant=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.restaurant = restaurant

    def save(self, commit=True):
        user = super().save(commit=commit)
        if commit:
            _update_profile(
                user,
                role=self.cleaned_data["role"],
                phone=self.cleaned_data["phone"],
                restaurant=self.restaurant,
            )
        return user


class StaffUpdateForm(BootstrapFormMixin, forms.ModelForm):
    """A manager edits a staff member. Managers cannot lock themselves out."""

    role = forms.ChoiceField(choices=Role.choices)
    phone = forms.CharField(max_length=20, required=False)

    class Meta:
        model = User
        fields = ["first_name", "last_name", "email", "is_active"]
        labels = {"is_active": "Account active (can log in)"}

    def __init__(self, *args, acting_user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.acting_user = acting_user
        self.fields["role"].initial = self.instance.profile.role
        self.fields["phone"].initial = self.instance.profile.phone

    def clean(self):
        cleaned = super().clean()
        if self.acting_user is not None and self.instance.pk == self.acting_user.pk:
            if not cleaned.get("is_active", True):
                self.add_error("is_active", "You cannot deactivate your own account.")
            if cleaned.get("role") != Role.MANAGER:
                self.add_error("role", "You cannot remove your own Manager role.")
        return cleaned

    def save(self, commit=True):
        user = super().save(commit=commit)
        if commit:
            _update_profile(
                user,
                role=self.cleaned_data["role"],
                phone=self.cleaned_data["phone"],
            )
        return user
