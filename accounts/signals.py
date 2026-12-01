"""Signal receivers that keep StaffProfile rows synchronized with User creation."""
# A Django "signal" lets code react to an event elsewhere. Here: whenever a User row is saved,
# make sure it has a StaffProfile. This file is imported in AccountsConfig.ready() (apps.py),
# which is what connects the receiver. It runs for every way a user is created: the Staff page,
# the admin, or `python manage.py createsuperuser`.

# settings.AUTH_USER_MODEL: the user model ("auth.User"), used as the signal's sender.
from django.conf import settings
# post_save: a built-in signal Django sends right after a model's save() writes to the database.
from django.db.models.signals import post_save
# receiver: decorator that connects a function to a signal.
from django.dispatch import receiver

# Role for the default role, StaffProfile to create the row.
from .models import Role, StaffProfile


# Connects this function to post_save, but only for saves of the user model (sender=...).
# Django calls it with: sender (the model class), instance (the User saved), created (True if this
# save was an INSERT of a new row), plus extra keyword arguments collected in **kwargs.
@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def create_profile_for_new_user(sender, instance, created, **kwargs):
    """Every user gets a staff profile. Superusers start as Manager, everyone else as Waiter."""
    # Ignore ordinary updates of an existing user (e.g. changing their email).
    if not created:
        return
    default_role = Role.MANAGER if instance.is_superuser else Role.WAITER
    # get_or_create: creates the profile only if none exists, so it is safe if one was already made.
    # "defaults" are only used when creating. The restaurant is left empty; StaffCreateForm sets it after.
    StaffProfile.objects.get_or_create(user=instance, defaults={"role": default_role})
