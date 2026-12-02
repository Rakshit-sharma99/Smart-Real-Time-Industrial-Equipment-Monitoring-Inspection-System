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
# waitlist.py: the door queue (WaitlistEntry). views.waitlist_add / waitlist_seat / waitlist_left call
# add(), seat() and left(); core/floor.py calls plan() to show the queue and "next free tables" on the Floor.
# Seating a party reuses services.seat_walk_in, so a queued party becomes a normal walk-in booking.

# math.ceil rounds the typical minutes up to whole minutes.
import math
# @dataclass generates __init__ etc. for the small TableForecast record class.
from dataclasses import dataclass
# timedelta for "30 days ago" and "now + N minutes".
from datetime import timedelta
# median() of past sitting/reset times (less affected by unusual values than the mean).
from statistics import median

# ValidationError for "party no longer waiting" / "table too small" messages shown by the views.
from django.core.exceptions import ValidationError
# transaction.atomic() keeps related writes together.
from django.db import transaction
# timezone.now() for the current time.
from django.utils import timezone

# realtime.publish() sends the WebSocket event after commit.
from core import realtime
# live_tables() and with_status() give each table's current displayed status and timers.
from tables import services as table_services
# The displayed table statuses (READY, OCCUPIED, CLEANING_REQUIRED, ...).
from tables.models import TableStatus

# Booking services (imported as "bookings"): conflicts() and seat_walk_in().
from . import services as bookings
# Reservation is imported here though only WaitlistEntry is used directly in this file.
from .models import Reservation, WaitlistEntry

# How many days of history to learn the typical times from.
HISTORY_DAYS = 30
MIN_REMAINING = 2       # an eating group is never predicted to leave in less than this (minutes)
DEFAULT_RESET = 8       # minutes to clear and reset a table when there is no history yet
# Table statuses that mean "empty but must be cleared/cleaned before the next party".
_CLEARING_STATUSES = (
    TableStatus.VACANT_NEEDS_CLEARING,
    TableStatus.CLEANING_REQUIRED,
    TableStatus.CLEANING_IN_PROGRESS,
)


# A simple data holder (no database table): one table and its predicted wait. @dataclass writes the
# __init__(table, minutes, reason) for us. Templates use .table, .minutes and .reason.
@dataclass
class TableForecast:
    """Predicted time until a table becomes ready for the next waiting party."""

    table: object
    minutes: int          # until free and clean
    reason: str           # "free now", "seated 48 min (usually 70)", "being cleaned"


# Returns a tuple (sitting minutes, reset minutes) learned from history; called by forecast_tables().
def typical_minutes(restaurant, now=None):
    """(sitting length, reset time) in minutes over the last 30 days, from the table history (what the
    camera and staff recorded: guests seated to leaving, and dishes left to table ready again); the
    restaurant's settings until there are 5 of each."""
    # Local import (inside the function): the reports app's helpers are only loaded when this runs.
    from reports.analytics import clearing_times, minutes_between, occupied_intervals

    now = now or timezone.now()
    since = now - timedelta(days=HISTORY_DAYS)
    # Length of each finished sitting (b < now skips a sitting that is still going on).
    sittings = [minutes_between(a, b) for a, b in occupied_intervals(restaurant, since, now) if b < now]
    # How long each table stood dirty before it was ready again.
    resets = clearing_times(restaurant, since, now)
    # Use the median only with at least 5 samples; otherwise fall back to the restaurant's booking length
    # and DEFAULT_RESET.
    sitting = median(sittings) if len(sittings) >= 5 else restaurant.reservation_minutes
    reset = median(resets) if len(resets) >= 5 else DEFAULT_RESET
    # Round up to whole minutes and never return less than 1.
    return max(1, math.ceil(sitting)), max(1, math.ceil(reset))


# Predicts, for every active table, how many minutes until it can take a new party. Returns a list of
# TableForecast, soonest first. Called by plan().
def forecast_tables(restaurant, now=None):
    """Every usable table with its predicted minutes until free, soonest first."""
    now = now or timezone.now()
    sitting, reset = typical_minutes(restaurant, now)
    # This restaurant's active tables with their current status, timers (occupied_since, dirty_since) attached.
    tables = table_services.with_status(
        table_services.on_floor(table_services.live_tables(restaurant).filter(is_active=True), restaurant), now)
    forecasts = []
    for table in tables:
        status = table.status
        # Empty and clean: available immediately.
        if status == TableStatus.READY:
            minutes, reason = 0, "free now"
        # Needs clearing/cleaning: typical reset time minus how long it has already been dirty (at least 1).
        elif status in _CLEARING_STATUSES:
            dirty_for = (now - table.dirty_since).total_seconds() / 60 if table.dirty_since else 0
            minutes = max(1, round(reset - dirty_for))
            reason = "being cleaned" if status == TableStatus.CLEANING_IN_PROGRESS else "needs cleaning"
        # Guests eating: typical stay minus time already seated (at least MIN_REMAINING), then add reset time.
        elif status == TableStatus.OCCUPIED and table.occupied_since:
            seated_for = (now - table.occupied_since).total_seconds() / 60
            minutes = max(MIN_REMAINING, round(sitting - seated_for)) + reset
            reason = f"seated {int(seated_for)} min (groups usually stay {sitting})"
        else:
            continue  # reserved, blocked, or unknown
        # Would a walk-in sitting there (from when it frees up, for a typical stay) clash with a booking?
        start = now + timedelta(minutes=minutes)
        if bookings.conflicts(table, start, start + timedelta(minutes=sitting)).exists():
            continue  # a booking needs this table before a walk-in could finish
        forecasts.append(TableForecast(table, minutes, reason))
    # Soonest first; ties broken by smaller table, then table number.
    forecasts.sort(key=lambda f: (f.minutes, f.table.capacity, f.table.number))
    return forecasts


# Matches the waiting parties to tables in arrival order. Returns (queue rows, forecasts). Called by
# core/floor.py to draw the queue (with each "Seat at T5" button) and by add() to work out the quote.
def plan(restaurant, now=None):
    """
    The queue with a predicted table and wait for each waiting party (in arrival order), plus the
    table forecasts. [{"entry", "forecast" (or None if no table is big enough), "minutes"}], forecasts.
    """
    now = now or timezone.now()
    forecasts = forecast_tables(restaurant, now)
    # Copy of the list: tables are removed from it as they are given out, so no table is promised twice.
    remaining = list(forecasts)
    queue = []
    # Only WAITING entries; the model's Meta.ordering gives arrival order (first come, first served).
    for entry in WaitlistEntry.objects.filter(restaurant=restaurant, status=WaitlistEntry.Status.WAITING):
        # Tables still unclaimed that are big enough for this party.
        fitting = [f for f in remaining if f.table.capacity >= entry.party_size]
        # The one that frees up soonest (then the smallest); None if no table is big enough.
        best = min(fitting, key=lambda f: (f.minutes, f.table.capacity, f.table.number)) if fitting else None
        if best is not None:
            remaining.remove(best)
        queue.append({"entry": entry, "forecast": best, "minutes": best.minutes if best else None})
    return queue, forecasts


# Sends a "waitlist.changed" WebSocket event to everyone in the restaurant (everyone=True) on the
# "reservations" topic, so open Floor screens refresh the queue. No data is included.
def publish(restaurant):
    """Broadcast waitlist updates to live floor and reservation subscribers."""
    realtime.publish("waitlist.changed", restaurant_id=restaurant.pk, topics=["reservations"], everyone=True, data={})


# Adds a party to the queue (views.waitlist_add) and stores the wait quoted to them. Returns the entry.
def add(restaurant, *, party_size, user, customer_name="", phone=""):
    """Put a party on the list and remember the wait quoted to them."""
    with transaction.atomic():
        entry = WaitlistEntry.objects.create(restaurant=restaurant, party_size=party_size, created_by=user,
                                             customer_name=customer_name.strip(), phone=phone.strip())
        # Re-plan the whole queue now that the new party is in it, and find this party's row.
        queue, _ = plan(restaurant)
        # next(...) returns the first matching row's minutes, or None if there is no match.
        quoted = next((row["minutes"] for row in queue if row["entry"].pk == entry.pk), None)
        entry.quoted_minutes = quoted
        entry.save(update_fields=["quoted_minutes"])
    publish(restaurant)
    return entry


# The queue's "Seat at T5" button (views.waitlist_seat). Seats the party as a walk-in and marks the entry
# SEATED, linking the table and the new Reservation. Returns the entry.
def seat(entry, table, *, user):
    """Seat a waiting party at a free table (as a walk-in)."""
    # Someone else may already have seated them or marked them as left.
    if entry.status != WaitlistEntry.Status.WAITING:
        raise ValidationError("This party is no longer waiting.")
    # The party must fit at the table.
    if table.capacity < entry.party_size:
        raise ValidationError(f"{table.label} has {table.capacity} seats; the party is {entry.party_size}.")
    # Both the walk-in booking and the queue update are saved together, or not at all.
    with transaction.atomic():
        # Reuses the normal walk-in flow: role check, table must be Ready, booking created and seated.
        reservation = bookings.seat_walk_in(restaurant=entry.restaurant, table=table, party_size=entry.party_size,
                                            customer_name=entry.name, phone=entry.phone, created_by=user)
        # Tuple assignment: sets three fields in one line.
        entry.status, entry.table, entry.reservation = WaitlistEntry.Status.SEATED, table, reservation
        entry.finished_at = timezone.now()
        entry.save(update_fields=["status", "table", "reservation", "finished_at"])
    publish(entry.restaurant)
    return entry


# The queue's "Left" button (views.waitlist_left). The entry is kept (not deleted) so reports can count
# walk-outs. Only a WAITING entry is changed; otherwise nothing happens. Returns the entry.
def left(entry):
    """The party gave up and left (kept for the reports: how many walked out, after how long)."""
    if entry.status == WaitlistEntry.Status.WAITING:
        entry.status, entry.finished_at = WaitlistEntry.Status.LEFT, timezone.now()
        entry.save(update_fields=["status", "finished_at"])
        publish(entry.restaurant)
    return entry
