"""In-app notifications. Saved in the database and pushed to the recipient in real time."""
from datetime import timedelta

from django.contrib.auth.models import User
from django.db.models import Q
from django.utils import timezone

from accounts.models import Role

from core import realtime

from .models import Notification


def staff_with_roles(restaurant, *roles):
    """
    Active staff of one restaurant with any of the given roles. Managers who also run this
    restaurant ("Also manages" on their profile) count as its managers too.
    """
    works_here = Q(profile__restaurant=restaurant)
    also_manages = Q(profile__role=Role.MANAGER, profile__other_restaurants=restaurant)
    return User.objects.filter(works_here | also_manages, is_active=True, profile__role__in=roles).distinct()


# Automatic alerts about a table's state ("T6 needs cleaning", "T2 is ready"). A camera can flip a
# table back and forth; one unread alert per table is enough, so the same alert is not repeated while
# the person still has it unread (for up to REPEAT_WINDOW).
TABLE_STATE_KINDS = {Notification.Kind.CLEANING_NEEDED, Notification.Kind.TABLE_READY}
REPEAT_WINDOW = timedelta(minutes=30)


def _filter_recent_table_alerts(users, *, kind, title):
    """Drop recipients who already have an unread table-state alert with this title."""
    if not users or kind not in TABLE_STATE_KINDS:
        return users
    already_notified = Notification.objects.filter(
        recipient_id__in=users,
        kind=kind,
        title=title,
        is_read=False,
        created_at__gte=timezone.now() - REPEAT_WINDOW,
    ).values_list("recipient_id", flat=True)
    for pk in set(already_notified):
        users.pop(pk, None)
    return users


def notify(recipients, *, restaurant, kind, title, message="", link=""):
    """Create one notification per recipient and push it to each of them after commit."""
    users = {user.pk: user for user in recipients if user is not None and user.is_active}
    users = _filter_recent_table_alerts(users, kind=kind, title=title)
    if not users:
        return []
    rows = Notification.objects.bulk_create(
        Notification(
            recipient_id=pk,
            restaurant=restaurant,
            kind=kind,
            title=title,
            message=message,
            link=link,
        )
        for pk in users
    )
    realtime.publish(
        "notification",
        restaurant_id=restaurant.pk,
        topics=["notifications"],
        user_ids=list(users),
        data={"kind": kind, "title": title, "message": message, "link": link},
    )
    return rows


def notify_roles(restaurant, roles, **kwargs):
    """Send a notification to every active staff member of `restaurant` in `roles`."""
    return notify(staff_with_roles(restaurant, *roles), restaurant=restaurant, **kwargs)


def unread_count(user):
    """Return the count of unread notifications for `user`."""
    return Notification.objects.filter(recipient=user, is_read=False).count()


def mark_read(user, ids=None):
    """Mark the user's notifications as read (all of them, or only `ids`). Returns how many changed."""
    unread = Notification.objects.filter(recipient=user, is_read=False)
    if ids is not None:
        unread = unread.filter(pk__in=ids)
    return unread.update(is_read=True)
