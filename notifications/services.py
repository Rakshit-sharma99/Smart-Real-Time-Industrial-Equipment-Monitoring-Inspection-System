"""In-app notifications. Saved in the database and pushed to the recipient in real time."""
# The "service layer" for notifications: the only place that creates or marks Notification rows.
# Other apps call it, e.g. tables/services.py and tasks/services.py call notify() / notify_roles()
# when a table needs cleaning, a task is assigned, a reservation is made, and so on.
# After saving, notify() asks core/realtime.py to push a WebSocket event to each recipient's browser.

# timedelta: a length of time; used for the 30-minute REPEAT_WINDOW.
from datetime import timedelta

# User: the built-in user model; staff_with_roles() queries it.
from django.contrib.auth.models import User
# Q: lets us build OR conditions in a filter (normal filter arguments are combined with AND).
from django.db.models import Q
# timezone.now(): current time, timezone-aware; used to find recent alerts.
from django.utils import timezone

# Role: Manager / Waiter / Receptionist, from accounts/models.py.
from accounts.models import Role

# realtime: the WebSocket event bus (core/realtime.py). publish() sends after the DB transaction commits.
from core import realtime

# Notification: the model this service creates and updates.
from .models import Notification


# Returns a QuerySet of active users who should receive alerts for `restaurant` with one of `roles`.
# Called by notify_roles() below, and directly by tables/services.py and tasks/services.py.
def staff_with_roles(restaurant, *roles):
    """
    Active staff of one restaurant with any of the given roles. Managers who also run this
    restaurant ("Also manages" on their profile) count as its managers too.
    """
    # Condition 1: the user's main restaurant is this one.
    works_here = Q(profile__restaurant=restaurant)
    # Condition 2: a Manager who has this restaurant in "Also manages" (the other_restaurants M2M).
    also_manages = Q(profile__role=Role.MANAGER, profile__other_restaurants=restaurant)
    # (works_here OR also_manages) AND account active AND role is one of `roles`.
    # distinct() removes duplicate users that the many-to-many join can produce.
    return User.objects.filter(works_here | also_manages, is_active=True, profile__role__in=roles).distinct()


# Automatic alerts about a table's state ("T6 needs cleaning", "T2 is ready"). A camera can flip a
# table back and forth; one unread alert per table is enough, so the same alert is not repeated while
# the person still has it unread (for up to REPEAT_WINDOW).
# A set of the two Kind values that get this duplicate protection.
TABLE_STATE_KINDS = {Notification.Kind.CLEANING_NEEDED, Notification.Kind.TABLE_READY}
REPEAT_WINDOW = timedelta(minutes=30)


# Called only by notify(). `users` is a dict {user_pk: user}. Removes users who already have the same
# unread table-state alert from the last 30 minutes, and returns the (possibly smaller) dict.
# The * in the signature makes kind and title keyword-only arguments.
def _filter_recent_table_alerts(users, *, kind, title):
    """Drop recipients who already have an unread table-state alert with this title."""
    # Nothing to do if there are no users, or if this kind of alert is not a table-state alert.
    if not users or kind not in TABLE_STATE_KINDS:
        return users
    # One query: recipient ids that already have an unread alert with the same kind and title,
    # created within the last REPEAT_WINDOW. (Iterating a dict gives its keys, so `users` = the pks.)
    # values_list(..., flat=True) returns plain ids instead of model objects.
    already_notified = Notification.objects.filter(
        recipient_id__in=users,
        kind=kind,
        title=title,
        is_read=False,
        created_at__gte=timezone.now() - REPEAT_WINDOW,
    ).values_list("recipient_id", flat=True)
    # Remove those users from the dict (pop with a default does not fail if the key is missing).
    for pk in set(already_notified):
        users.pop(pk, None)
    return users


# Main entry point, called by other apps' services. Creates one Notification per recipient and
# queues a real-time "notification" event for them. Returns the list of created rows ([] if none).
# restaurant/kind/title/message/link must be passed by name (keyword-only, after the *).
def notify(recipients, *, restaurant, kind, title, message="", link=""):
    """Create one notification per recipient and push it to each of them after commit."""
    # Build {pk: user}, skipping None and deactivated users. Using a dict also removes duplicates
    # (e.g. a manager who is also the task's assignee is only notified once).
    users = {user.pk: user for user in recipients if user is not None and user.is_active}
    # Don't repeat the same table-state alert to someone who has not read the last one yet.
    users = _filter_recent_table_alerts(users, kind=kind, title=title)
    if not users:
        return []
    # bulk_create inserts all rows with a single INSERT query instead of one query per user.
    # (It does not call each object's save() method or send save signals.)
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
    # Queue a WebSocket event to each recipient's personal "user-<id>" group. realtime.publish uses
    # transaction.on_commit, so it is only sent if the database transaction succeeds. The browser
    # then re-fetches its "notifications" fragments (the bell menu).
    realtime.publish(
        "notification",
        restaurant_id=restaurant.pk,
        topics=["notifications"],
        user_ids=list(users),
        data={"kind": kind, "title": title, "message": message, "link": link},
    )
    return rows


# Shortcut: notify every active staff member of `restaurant` whose role is in `roles`.
# **kwargs passes kind=, title=, message=, link= straight through to notify().
def notify_roles(restaurant, roles, **kwargs):
    """Send a notification to every active staff member of `restaurant` in `roles`."""
    return notify(staff_with_roles(restaurant, *roles), restaurant=restaurant, **kwargs)


# Used by the API view NotificationReadApiView to return the new unread count. Returns an int.
def unread_count(user):
    """Return the count of unread notifications for `user`."""
    # .count() runs SELECT COUNT(*) in the database instead of loading the rows.
    return Notification.objects.filter(recipient=user, is_read=False).count()


# Called by the views open_notification, mark_all_read and NotificationReadApiView.
def mark_read(user, ids=None):
    """Mark the user's notifications as read (all of them, or only `ids`). Returns how many changed."""
    # Always filtered by recipient=user, so a user can never mark someone else's notifications.
    unread = Notification.objects.filter(recipient=user, is_read=False)
    if ids is not None:
        unread = unread.filter(pk__in=ids)
    # .update() runs one SQL UPDATE and returns the number of rows changed.
    return unread.update(is_read=True)
