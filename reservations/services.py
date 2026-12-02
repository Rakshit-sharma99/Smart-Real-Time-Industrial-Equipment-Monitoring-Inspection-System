"""
Reservations: time-based availability, conflict-free booking and the status workflow.

A booking occupies a time slot [start_at, end_at) on one table. Two active
bookings of the same table may never overlap. A future booking does NOT make a
table unavailable now: the table only shows as Reserved during the hold window
(restaurant.reservation_hold_minutes before the start, until the end).

    PENDING -> CONFIRMED -> ARRIVED -> SEATED -> COMPLETED
    PENDING / CONFIRMED / ARRIVED -> CANCELLED
    PENDING / CONFIRMED -> NO_SHOW   (only after the booking time)
"""
# services.py: the "business logic" layer of the reservations app. Views (views.py), the JSON API (api.py),
# the waitlist (waitlist.py) and inspections/services.py all call these functions instead of changing
# Reservation rows directly, so the permission check, the double-booking check, the history row,
# the table-state update, the real-time event and the notifications always happen together.

# timedelta: durations such as "5 minutes" or "90 minutes".
from datetime import timedelta

# PermissionDenied -> HTTP 403 for the wrong role; ValidationError carries user-facing error messages.
from django.core.exceptions import PermissionDenied, ValidationError
# transaction.atomic(): all database writes inside succeed together or are rolled back together.
from django.db import transaction
# reverse() builds a URL from its name, used for the links inside notifications.
from django.urls import reverse
# timezone.now(): the current time, time-zone aware.
from django.utils import timezone

# Role enum (MANAGER / WAITER / RECEPTIONIST) to decide who may manage bookings and who gets notified.
from accounts.models import Role
# realtime.publish() sends a WebSocket event after the transaction commits (core/realtime.py).
from core import realtime
# get_role(user) returns the user's Role (superusers count as Manager).
from core.permissions import get_role
# notify() / notify_roles() create in-app notifications for staff.
from notifications import services as notifications
# Notification.Kind gives the notification types (RESERVATION_CREATED, ...).
from notifications.models import Notification
# Table services: the ONE place where a table's state changes (status_of, change_table_state, ...).
from tables import services as table_services
# Table models and enums: Cleanliness levels, the displayed TableStatus and the table audit log.
from tables.models import Cleanliness, RestaurantTable, TableStatus, TableStatusHistory
# Date/time formatting helpers: when() -> "Today, 8:30 PM", clock() -> "8:30 PM" (used in messages).
from core.templatetags.ui import clock, when

# Our own models.
from .models import Reservation, ReservationHistory

# Short alias so we can write Status.SEATED instead of Reservation.Status.SEATED.
Status = Reservation.Status
# Roles allowed to create and change bookings (waiters are not, and they never see customer details).
BOOKING_ROLES = (Role.MANAGER, Role.RECEPTIONIST)
# A booking may start this little in the past (clocks, typing) and still be accepted.
GRACE = timedelta(minutes=5)

# The status workflow as a set of allowed (from, to) pairs. change_status() refuses any pair not listed,
# e.g. COMPLETED -> SEATED or CANCELLED -> CONFIRMED. A set makes "is this pair allowed?" a fast lookup.
TRANSITIONS = {
    (Status.PENDING, Status.CONFIRMED),
    (Status.PENDING, Status.ARRIVED),
    (Status.CONFIRMED, Status.ARRIVED),
    (Status.PENDING, Status.SEATED),
    (Status.CONFIRMED, Status.SEATED),
    (Status.ARRIVED, Status.SEATED),
    (Status.SEATED, Status.COMPLETED),
    (Status.PENDING, Status.CANCELLED),
    (Status.CONFIRMED, Status.CANCELLED),
    (Status.ARRIVED, Status.CANCELLED),
    (Status.PENDING, Status.NO_SHOW),
    (Status.CONFIRMED, Status.NO_SHOW),
}


# Which timestamp field to fill when a booking reaches a status (SEATED is handled separately in
# change_status because it also sets arrived_at; NO_SHOW has no timestamp field).
_STATUS_TIMESTAMP_FIELDS = {
    Status.ARRIVED: "arrived_at",
    Status.CONFIRMED: "confirmed_at",
    Status.COMPLETED: "completed_at",
    Status.CANCELLED: "cancelled_at",
}


# A special kind of ValidationError for double-bookings. Because it subclasses ValidationError, the web
# views handle it like any other validation error, while the API catches it separately to answer 409 Conflict.
class BookingConflict(ValidationError):
    """The table already has an overlapping active booking."""


# Used by views.reservation_detail to decide which status buttons to show. Returns a list of statuses.
# sorted() orders the (from, to) pairs alphabetically, so the buttons always appear in the same order.
def allowed_next_statuses(reservation):
    """Return sorted valid target statuses from the reservation's current status."""
    return [to for (frm, to) in sorted(TRANSITIONS) if frm == reservation.status]


# End time of a booking: start + the given duration, or the restaurant's default booking length
# (restaurant.reservation_minutes) when no duration was given (None or 0 -> the "or" picks the default).
def end_for(restaurant, start, duration_minutes=None):
    """Compute booking end timestamp using explicit duration or restaurant default."""
    return start + timedelta(minutes=duration_minutes or restaurant.reservation_minutes)


# The double-booking check: returns a QuerySet of this table's active bookings that overlap the slot.
# exclude_pk lets a caller ignore one booking (e.g. the booking being edited). Used by create_reservation
# and by waitlist.forecast_tables.
def conflicts(table, start, end, exclude_pk=None):
    """Active bookings of `table` whose time slot overlaps [start, end)."""
    # Chains the custom QuerySet methods from models.py: this table -> active statuses -> overlapping times.
    clashes = Reservation.objects.filter(table=table).active().overlapping(start, end)
    if exclude_pk:
        clashes = clashes.exclude(pk=exclude_pk)
    return clashes


# Finds free tables for a party. Called by the desk search (views.search_context), the walk-in drawer
# (views.upcoming_context with walk_in=True) and the API (api.AvailabilityView). Returns a list of table
# objects with .status attached, smallest suitable first. The "*" means the remaining arguments must be
# passed by name (start=..., end=...), which avoids mixing up start and end.
def available_tables(restaurant, *, start, end, party_size, section=None, walk_in=False):
    """
    Tables that can take `party_size` guests for [start, end): active, not
    blocked, big enough and free of overlapping bookings. For a walk-in (now)
    the table must also be Ready right now. Smallest suitable tables first.
    """
    # Only this restaurant's tables that are in use, not blocked, and have enough seats (capacity__gte = >=).
    tables = table_services.on_floor(
        table_services.live_tables(restaurant).filter(is_active=True, is_blocked=False, capacity__gte=party_size), restaurant)
    if section is not None:
        tables = tables.filter(section=section)
    # The ids of tables that already have an active booking overlapping this slot (one query, put in a set).
    busy = set(
        Reservation.objects.filter(table__restaurant=restaurant).active().overlapping(start, end)
        .values_list("table_id", flat=True)
    )
    # with_status() works out each table's current displayed status; drop the busy ones.
    result = [t for t in table_services.with_status(tables) if t.pk not in busy]
    # A walk-in sits down now, so the table must be empty and clean right now (status READY).
    if walk_in:
        result = [t for t in result if t.status == TableStatus.READY]
    # Smallest table that fits first (then by table number), so big tables stay free for big groups.
    return sorted(result, key=lambda t: (t.capacity, t.number))


# Server-side permission check repeated inside the service (views also check with @booking_staff_required).
# This way even code that calls the service directly cannot book as a waiter.
def check_booking_staff(user):
    """Ensure `user` holds a Manager or Receptionist role."""
    if get_role(user) not in BOOKING_ROLES:
        raise PermissionDenied("Only managers and receptionists manage reservations.")


# Creates a booking. Called by views.book ("+ Booking" drawer), api.ReservationCreateView (POST API) and
# seat_walk_in. Returns the new Reservation, or raises ValidationError / BookingConflict / PermissionDenied.
# All arguments are keyword-only (the leading "*").
def create_reservation(*, restaurant, table, customer_name, party_size, start_at, created_by, phone="",
                       duration_minutes=None, remarks="", source=Reservation.Source.BOOKING,
                       status=Status.CONFIRMED):
    """Book a table. The conflict check and the insert happen in one locked transaction."""
    # Only managers and receptionists may book.
    check_booking_staff(created_by)
    customer_name = (customer_name or "").strip()
    # Collect all problems in a dict {field name: message} so the form can show each under its field.
    errors = {}
    # Restaurant scoping: the table must belong to the user's restaurant.
    if table.restaurant_id != restaurant.pk:
        errors["table"] = "This table belongs to another restaurant."
    # The table must be in use and not blocked by a manager.
    elif not table.is_active or table.is_blocked:
        errors["table"] = f"{table.label} is not available for bookings right now."
    # The party must fit at the table.
    elif party_size > table.capacity:
        errors["party_size"] = f"{table.label} seats {table.capacity}; this party has {party_size}."
    if not customer_name:
        errors["customer_name"] = "Enter the customer's name."
    # Normal bookings need a phone number to contact the customer (walk-ins do not).
    if source == Reservation.Source.BOOKING and not phone:
        errors["phone"] = "A phone number is required for bookings."
    # A booking cannot be made in the past (allowing GRACE = 5 minutes).
    if source == Reservation.Source.BOOKING and start_at < timezone.now() - GRACE:
        errors["start_at"] = "The booking time is in the past."
    if errors:
        raise ValidationError(errors)

    end_at = end_for(restaurant, start_at, duration_minutes)
    # Everything below runs in one database transaction: if anything fails, nothing is saved.
    with transaction.atomic():
        # Lock the table row so two receptionists cannot book the same slot at the same moment.
        # select_for_update() makes a second request wait here until this transaction finishes; of=("self",)
        # locks only the table row, not the joined restaurant row from select_related.
        table = RestaurantTable.objects.select_for_update(of=("self",)).select_related("restaurant").get(pk=table.pk)
        # Double-booking check (while holding the lock): any active booking overlapping the new slot?
        clash = conflicts(table, start_at, end_at).first()
        if clash:
            # Refuse with the clashing booking's time and reference (shown under the table field).
            raise BookingConflict({"table": (
                f"{table.label} is already booked {when(clash.start_at)}"
                f"–{clock(clash.end_at)} ({clash.reference})."
            )})
        # Remember the table's displayed status before the booking (it may turn "Reserved" if the slot is soon).
        before = table_services.status_of(table)
        # Insert the booking row. The confirmed_at/arrived_at timestamps are set only for the matching status.
        reservation = Reservation.objects.create(
            restaurant=restaurant, table=table, customer_name=customer_name, phone=phone.strip(),
            party_size=party_size, start_at=start_at, end_at=end_at, status=status, source=source,
            remarks=remarks.strip(), created_by=created_by,
            confirmed_at=timezone.now() if status == Status.CONFIRMED else None,
            arrived_at=timezone.now() if status == Status.ARRIVED else None,
        )
        # First audit row for this booking (from_status stays blank because there was no earlier status).
        ReservationHistory.objects.create(reservation=reservation, to_status=status, changed_by=created_by,
                                          note="Walk-in" if source == Reservation.Source.WALK_IN else "Booked")
        # If the booking changed what the table shows (e.g. now "Reserved"), log it and broadcast it.
        # log_status_change does nothing when the status is unchanged.
        table_services.log_status_change(table, before, source=TableStatusHistory.Source.RESERVATION,
                                         user=created_by, note=f"{reservation.reference} booked")
        # Tell managers' and receptionists' browsers to refresh (sent only after the transaction commits).
        publish(reservation)
        # Walk-ins are not announced; normal bookings send two notifications.
        if source == Reservation.Source.BOOKING:
            booked_for = when(start_at)
            link = reverse("reservations:detail", args=[reservation.pk])
            # 1) to every manager of the restaurant: "New booking ...".
            notifications.notify_roles(
                restaurant, [Role.MANAGER], kind=Notification.Kind.RESERVATION_CREATED,
                title=f"New booking {reservation.reference}: {party_size} guests, {booked_for}",
                message=f"{table.label} for {customer_name}.", link=link,
            )
            # 2) to the staff member who made it: "Booking ... confirmed".
            notifications.notify(
                [created_by], restaurant=restaurant, kind=Notification.Kind.RESERVATION_CONFIRMED,
                title=f"Booking {reservation.reference} confirmed", message=f"{table.label}, {booked_for}.", link=link,
            )
    return reservation


# Seats walk-in guests now. Called by views.walk_in ("+ Walk-in" drawer) and waitlist.seat (queue "Seat"
# button). Creates an ARRIVED walk-in booking starting now, then moves it to SEATED, which marks the table
# occupied. Returns the seated Reservation.
def seat_walk_in(*, restaurant, table, party_size, created_by, customer_name="", phone=""):
    """Walk-in guests: a booking that starts now, immediately seated. The table must be Ready."""
    # One transaction around both steps: if seating fails, the walk-in booking is rolled back too.
    with transaction.atomic():
        # The table must be empty, clean and not reserved right now.
        if table_services.status_of(table) != TableStatus.READY:
            raise ValidationError({"table": f"{table.label} is not ready for guests right now."})
        # Step 1: a booking starting now (also runs the permission and overlap checks).
        reservation = create_reservation(
            restaurant=restaurant, table=table, customer_name=customer_name or "Walk-in", phone=phone,
            party_size=party_size, start_at=timezone.now(), created_by=created_by,
            source=Reservation.Source.WALK_IN, status=Status.ARRIVED,
        )
        # Step 2: ARRIVED -> SEATED, which also sets the table to occupied.
        return change_status(reservation, Status.SEATED, created_by, note="Walk-in seated")


# Moves a booking to a new status. Called by views.change_status (status buttons on the detail page and the
# Floor's "Seat"/"Left" buttons) and by seat_walk_in. Returns the updated Reservation.
# Seating marks the table occupied; completing marks it empty and "needs clearing".
def change_status(reservation, to_status, user, note=""):
    """Move a booking along the workflow. Seating and completing also update the table."""
    check_booking_staff(user)
    with transaction.atomic():
        # Re-read and lock the booking row so two clicks at once cannot both change it.
        reservation = Reservation.objects.select_for_update(of=("self",)).select_related("table", "restaurant").get(pk=reservation.pk)
        from_status = reservation.status
        # Workflow rule: only pairs listed in TRANSITIONS are allowed.
        if (from_status, to_status) not in TRANSITIONS:
            raise ValidationError(f"A booking cannot move from {Status(from_status).label} to {Status(to_status).label}.")
        # Lock the table row too, because seating/completing changes it.
        table = RestaurantTable.objects.select_for_update(of=("self",)).select_related("restaurant").get(pk=reservation.table_id)
        before = table_services.status_of(table)
        now = timezone.now()

        if to_status == Status.SEATED:
            # Guests can only sit at a table that is active, not blocked, empty and clean.
            if not table.is_active or table.is_blocked or table.is_occupied or table.cleanliness != Cleanliness.CLEAN:
                raise ValidationError(f"{table.label} is not ready for guests ({TableStatus(before).label}).")
            reservation.seated_at = now
            # If they were seated without being marked Arrived first, count arrival as now too.
            reservation.arrived_at = reservation.arrived_at or now
        # No-show is only allowed once the booking's start time has passed.
        elif to_status == Status.NO_SHOW and now < reservation.start_at:
            raise ValidationError("A booking can only be marked as no-show after its start time.")
        # Other statuses: fill in the matching timestamp, e.g. cancelled_at. setattr sets a field by its name.
        elif to_status in _STATUS_TIMESTAMP_FIELDS:
            setattr(reservation, _STATUS_TIMESTAMP_FIELDS[to_status], now)

        reservation.status = to_status
        reservation.save()
        # Audit row: who changed the status, from what, to what, with the optional note.
        ReservationHistory.objects.create(reservation=reservation, from_status=from_status, to_status=to_status,
                                          changed_by=user, note=note)
        source = TableStatusHistory.Source.RESERVATION
        # Update the table: seated -> occupied.
        if to_status == Status.SEATED:
            table_services.change_table_state(table, source=source, user=user, is_occupied=True, before=before,
                                              note=f"{reservation.reference} seated")
        # Guests left -> table is no longer occupied and its cleanliness becomes "needs clearing".
        elif to_status == Status.COMPLETED:
            table_services.change_table_state(table, source=source, user=user, is_occupied=False,
                                              cleanliness=Cleanliness.NEEDS_CLEARING, before=before,
                                              note=f"{reservation.reference} guests left")
        # Other changes do not touch the table's stored facts, but the displayed status may change
        # (e.g. a cancelled booking removes the "Reserved" hold), so it is logged if it did.
        else:
            table_services.log_status_change(table, before, source=source, user=user,
                                             note=f"{reservation.reference} {Status(to_status).label.lower()}")
        # Live update for managers and receptionists (after commit).
        publish(reservation)
        # Cancellations are reported to the managers with a link to the booking.
        if to_status == Status.CANCELLED:
            notifications.notify_roles(
                reservation.restaurant, [Role.MANAGER], kind=Notification.Kind.RESERVATION_CANCELLED,
                title=f"Booking {reservation.reference} cancelled",
                message=f"{table.label}, {when(reservation.start_at)}.",
                link=reverse("reservations:detail", args=[reservation.pk]),
            )
    return reservation


# Called by inspections/services.py when an inspection or a camera sees that the guests have gone from a
# table that was occupied. The table itself was already updated there; this closes the SEATED bookings
# of that table. `user` is None for camera detections. It runs inside the caller's transaction, which
# select_for_update() needs (it locks the booking rows while we change them).
def seat_arriving_booking(table, user, note, now=None):
    """
    Guests sat down at a table (seen by a camera or a staff check). If the table is kept for a booking
    due about now (from the hold window before its start until its end), those are the booked guests:
    their booking becomes Seated, so the table stops being "Reserved". Runs in the caller's transaction.
    Returns the booking, or None when nobody was expected now.
    """
    now = now or timezone.now()
    hold = timedelta(minutes=table.restaurant.reservation_hold_minutes)
    reservation = (Reservation.objects.select_for_update()
                   .filter(table=table, status__in=Reservation.WAITING_STATUSES, start_at__lte=now + hold, end_at__gt=now)
                   .order_by("start_at").first())
    if reservation is None:
        return None
    from_status = reservation.status
    reservation.status = Status.SEATED
    reservation.seated_at = now
    reservation.arrived_at = reservation.arrived_at or now
    reservation.save(update_fields=["status", "seated_at", "arrived_at"])
    ReservationHistory.objects.create(reservation=reservation, from_status=from_status, to_status=Status.SEATED,
                                      changed_by=user, note=note)
    publish(reservation)
    return reservation


def finish_seated_reservations(table, user, note):
    """Guests left (seen by an inspection or a camera): close their booking. The table is already updated."""
    for reservation in Reservation.objects.select_for_update().filter(table=table, status=Status.SEATED):
        reservation.status = Status.COMPLETED
        reservation.completed_at = timezone.now()
        # update_fields: only these two columns are written in the UPDATE.
        reservation.save(update_fields=["status", "completed_at"])
        ReservationHistory.objects.create(reservation=reservation, from_status=Status.SEATED,
                                          to_status=Status.COMPLETED, changed_by=user, note=note)
        publish(reservation)


# Sends a "reservation.changed" WebSocket event on the "reservations" topic to the managers' and
# receptionists' groups of the restaurant. Browsers then re-fetch their booking lists. Only the reference
# and status are sent, never customer details. core/realtime.publish waits for the transaction to commit.
def publish(reservation):
    """Bookings matter to managers and receptionists (waiters do not see customer details)."""
    realtime.publish(
        "reservation.changed", restaurant_id=reservation.restaurant_id, topics=["reservations"],
        roles=BOOKING_ROLES, data={"reservation": reservation.reference, "status": reservation.status},
    )
