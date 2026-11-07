"""
Parties waiting at the door, and when each one can sit down.

The host shouldn't guess wait times. For every table the app estimates when it will be free:

  * Free now                -> 0 min
  * Needs cleaning          -> the usual reset time, minus how long it has already been dirty
  * Guests eating           -> how long a group usually stays, minus how long these guests have been
                               seated (never less than a couple of minutes), plus the reset time
  * Reserved / blocked, or a booking would clash -> not offered

"Usually" is learnt from this restaurant's own last 30 days of table history (median time guests
stayed and median time a table stood with dishes before it was ready again, as the camera and staff
recorded them), so it adapts to the place; with no history yet it uses the restaurant's settings. Waiting parties are matched in order
of arrival, each to the table that frees up first among those big enough (smallest fitting table
when several are equal), so the quotes don't promise the same table twice.
"""
import math
from dataclasses import dataclass
from datetime import timedelta
from statistics import median

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from core import realtime
from tables import services as table_services
from tables.models import TableStatus

from . import services as bookings
from .models import Reservation, WaitlistEntry

HISTORY_DAYS = 30
MIN_REMAINING = 2       # an eating group is never predicted to leave in less than this (minutes)
DEFAULT_RESET = 8       # minutes to clear and reset a table when there is no history yet
_CLEARING_STATUSES = (
    TableStatus.VACANT_NEEDS_CLEARING,
    TableStatus.CLEANING_REQUIRED,
    TableStatus.CLEANING_IN_PROGRESS,
)


@dataclass
class TableForecast:
    """Predicted time until a table becomes ready for the next waiting party."""

    table: object
    minutes: int          # until free and clean
    reason: str           # "free now", "seated 48 min (usually 70)", "being cleaned"


def typical_minutes(restaurant, now=None):
    """(sitting length, reset time) in minutes over the last 30 days, from the table history (what the
    camera and staff recorded: guests seated to leaving, and dishes left to table ready again); the
    restaurant's settings until there are 5 of each."""
    from reports.analytics import clearing_times, minutes_between, occupied_intervals

    now = now or timezone.now()
    since = now - timedelta(days=HISTORY_DAYS)
    sittings = [minutes_between(a, b) for a, b in occupied_intervals(restaurant, since, now) if b < now]
    resets = clearing_times(restaurant, since, now)
    sitting = median(sittings) if len(sittings) >= 5 else restaurant.reservation_minutes
    reset = median(resets) if len(resets) >= 5 else DEFAULT_RESET
    return max(1, math.ceil(sitting)), max(1, math.ceil(reset))


def forecast_tables(restaurant, now=None):
    """Every usable table with its predicted minutes until free, soonest first."""
    now = now or timezone.now()
    sitting, reset = typical_minutes(restaurant, now)
    tables = table_services.with_status(table_services.live_tables(restaurant).filter(is_active=True), now)
    forecasts = []
    for table in tables:
        status = table.status
        if status == TableStatus.READY:
            minutes, reason = 0, "free now"
        elif status in _CLEARING_STATUSES:
            dirty_for = (now - table.dirty_since).total_seconds() / 60 if table.dirty_since else 0
            minutes = max(1, round(reset - dirty_for))
            reason = "being cleaned" if status == TableStatus.CLEANING_IN_PROGRESS else "needs cleaning"
        elif status == TableStatus.OCCUPIED and table.occupied_since:
            seated_for = (now - table.occupied_since).total_seconds() / 60
            minutes = max(MIN_REMAINING, round(sitting - seated_for)) + reset
            reason = f"seated {int(seated_for)} min (groups usually stay {sitting})"
        else:
            continue  # reserved, blocked, or unknown
        start = now + timedelta(minutes=minutes)
        if bookings.conflicts(table, start, start + timedelta(minutes=sitting)).exists():
            continue  # a booking needs this table before a walk-in could finish
        forecasts.append(TableForecast(table, minutes, reason))
    forecasts.sort(key=lambda f: (f.minutes, f.table.capacity, f.table.number))
    return forecasts


def plan(restaurant, now=None):
    """
    The queue with a predicted table and wait for each waiting party (in arrival order), plus the
    table forecasts. [{"entry", "forecast" (or None if no table is big enough), "minutes"}], forecasts.
    """
    now = now or timezone.now()
    forecasts = forecast_tables(restaurant, now)
    remaining = list(forecasts)
    queue = []
    for entry in WaitlistEntry.objects.filter(restaurant=restaurant, status=WaitlistEntry.Status.WAITING):
        fitting = [f for f in remaining if f.table.capacity >= entry.party_size]
        best = min(fitting, key=lambda f: (f.minutes, f.table.capacity, f.table.number)) if fitting else None
        if best is not None:
            remaining.remove(best)
        queue.append({"entry": entry, "forecast": best, "minutes": best.minutes if best else None})
    return queue, forecasts


def publish(restaurant):
    """Broadcast waitlist updates to live floor and reservation subscribers."""
    realtime.publish("waitlist.changed", restaurant_id=restaurant.pk, topics=["reservations"], everyone=True, data={})


def add(restaurant, *, party_size, user, customer_name="", phone=""):
    """Put a party on the list and remember the wait quoted to them."""
    with transaction.atomic():
        entry = WaitlistEntry.objects.create(restaurant=restaurant, party_size=party_size, created_by=user,
                                             customer_name=customer_name.strip(), phone=phone.strip())
        queue, _ = plan(restaurant)
        quoted = next((row["minutes"] for row in queue if row["entry"].pk == entry.pk), None)
        entry.quoted_minutes = quoted
        entry.save(update_fields=["quoted_minutes"])
    publish(restaurant)
    return entry


def seat(entry, table, *, user):
    """Seat a waiting party at a free table (as a walk-in)."""
    if entry.status != WaitlistEntry.Status.WAITING:
        raise ValidationError("This party is no longer waiting.")
    if table.capacity < entry.party_size:
        raise ValidationError(f"{table.label} has {table.capacity} seats; the party is {entry.party_size}.")
    with transaction.atomic():
        reservation = bookings.seat_walk_in(restaurant=entry.restaurant, table=table, party_size=entry.party_size,
                                            customer_name=entry.name, phone=entry.phone, created_by=user)
        entry.status, entry.table, entry.reservation = WaitlistEntry.Status.SEATED, table, reservation
        entry.finished_at = timezone.now()
        entry.save(update_fields=["status", "table", "reservation", "finished_at"])
    publish(entry.restaurant)
    return entry


def left(entry):
    """The party gave up and left (kept for the reports: how many walked out, after how long)."""
    if entry.status == WaitlistEntry.Status.WAITING:
        entry.status, entry.finished_at = WaitlistEntry.Status.LEFT, timezone.now()
        entry.save(update_fields=["status", "finished_at"])
        publish(entry.restaurant)
    return entry
