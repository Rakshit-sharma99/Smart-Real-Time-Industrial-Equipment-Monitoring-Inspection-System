"""
Table inspections and what they mean for the table.

Three sources share one rule:
  MANUAL  a staff member (usually after scanning the table's QR code)
  TASK    the check a waiter fills in when completing a task
  CAMERA  an external computer-vision service calling POST /api/v1/detections/

A camera can report people and dishes, but it can never declare a table clean:
a table only becomes Ready after a person confirms it.
"""
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role
from notifications import services as notifications
from notifications.models import Notification
from reservations import services as reservation_services
from tables import services as table_services
from tables.models import Cleanliness, TableStatus, TableStatusHistory

from .models import TableInspection, TableInspectionPhoto

# Shorter than this, a "sitting" that leaves no dishes behind is a waiter leaning over or someone
# passing (or, in a short demo video, a brief visit): the table stays free instead of needing cleaning.
SHORT_VISIT = timedelta(minutes=1)

Source = TableInspection.Source


def cleanliness_from(*, plates, glasses, leftovers, table_clean, chairs_arranged, ready_for_next):
    """
    Dishes, glasses or food on the table     -> needs clearing
    otherwise not clean / chairs / not confirmed ready -> needs cleaning
    otherwise                                 -> clean
    """
    if plates or glasses or leftovers:
        return Cleanliness.NEEDS_CLEARING
    if not table_clean or not chairs_arranged or not ready_for_next:
        return Cleanliness.NEEDS_CLEANING
    return Cleanliness.CLEAN


def contradictions(answers):
    """Answers that cannot all be true at once (the form shows these as errors)."""
    problems = []
    if answers["ready_for_next"]:
        if answers["customers_present"]:
            problems.append("A table with customers seated cannot be ready for the next customers.")
        if answers["plates_present"] or answers["glasses_present"] or answers["leftovers_present"]:
            problems.append("Clear the plates, glasses and leftovers before marking the table ready.")
        if not answers["table_clean"] or not answers["chairs_arranged"]:
            problems.append("The table must be clean with chairs arranged before it is ready.")
    return problems


def record_inspection(table, user, *, customers_present, plates_present, glasses_present, leftovers_present,
                      table_clean, chairs_arranged, ready_for_next, remarks="", photos=(),
                      source=Source.MANUAL, task=None, before=None):
    """Save an inspection by a person and update the table from it (one transaction)."""
    if source == Source.MANUAL and not table_services.can_inspect(user, table):
        raise PermissionDenied("You are not allowed to inspect this table.")
    answers = {
        "customers_present": customers_present, "plates_present": plates_present,
        "glasses_present": glasses_present, "leftovers_present": leftovers_present,
        "table_clean": table_clean, "chairs_arranged": chairs_arranged, "ready_for_next": ready_for_next,
    }
    problems = contradictions(answers)
    if problems:
        raise ValidationError(problems)

    with transaction.atomic():
        was_occupied = type(table).objects.select_for_update().values_list("is_occupied", flat=True).get(pk=table.pk)
        inspection = TableInspection.objects.create(
            table=table, inspector=user, source=source, task=task, remarks=remarks.strip(), **answers
        )
        for photo in photos:
            item = TableInspectionPhoto(inspection=inspection)
            item.image.save("photo.jpg", photo, save=True)

        cleanliness = cleanliness_from(
            plates=plates_present, glasses=glasses_present, leftovers=leftovers_present,
            table_clean=table_clean, chairs_arranged=chairs_arranged, ready_for_next=ready_for_next,
        )
        history_source = TableStatusHistory.Source.TASK if source == Source.TASK else TableStatusHistory.Source.INSPECTION
        table = table_services.change_table_state(
            table, source=history_source, user=user, inspected=True, before=before,
            is_occupied=customers_present, cleanliness=cleanliness, note=f"{inspection.reference}",
        )
        if was_occupied and not customers_present:
            reservation_services.finish_seated_reservations(table, user, note=f"Guests left ({inspection.reference})")
        if customers_present and not was_occupied:  # the booked guests have come: no longer "Reserved"
            reservation_services.seat_arriving_booking(table, user, note=f"Guests at the table ({inspection.reference})")
        if customers_present and user is not None:
            table_services.mark_served(table)  # a staff member checking the table is at the guests' table
        inspection.resulting_status = table_services.status_of(table)
        inspection.save(update_fields=["resulting_status"])

        if source == Source.MANUAL:
            notify_managers(inspection, exclude=user)
    return inspection


def record_detection(table, *, customers_present, dishes_present=None, confidence=None, device_id=""):
    """
    A camera / computer-vision result. Stored always; applied to the table only
    when its confidence is high enough.

    dishes_present: True / False when the detector can see tableware, None when it cannot.
      guests leave, dishes seen or unknown  -> needs clearing
    When the restaurant lets cameras free tables (Restaurant.camera_marks_free, the default):
      empty, no dishes seen                 -> Free (salt, a QR stand and other usual items don't count)
    Otherwise a camera never marks a table clean, and a person confirms Ready:
      guests leave, no dishes seen          -> cleaning required (someone still wipes and resets it)
      under a minute and no dishes          -> stays free (a waiter leaning over, not a meal)
      dishes cleared from an empty table    -> cleaning required
    """
    applied = confidence is None or confidence >= settings.DETECTION_MIN_CONFIDENCE
    with transaction.atomic():
        table = type(table).objects.select_for_update(of=("self",)).select_related("restaurant", "assigned_waiter").get(pk=table.pk)
        was_occupied = table.is_occupied
        # Empty with dishes already? (Dishes while guests are still eating don't count: that is no job yet.)
        was_left_dirty = table.cleanliness == Cleanliness.NEEDS_CLEARING and not table.is_occupied
        inspection = TableInspection.objects.create(
            table=table, source=Source.CAMERA, device_id=device_id, confidence=confidence, applied=applied,
            customers_present=customers_present, plates_present=bool(dishes_present), glasses_present=False,
            leftovers_present=False, dishes_checked=dishes_present is not None,
            table_clean=None, chairs_arranged=None, ready_for_next=False,
        )
        if applied:
            guests_left = was_occupied and not customers_present
            # Someone "seated" for under a minute who leaves no dishes on a clean table was a waiter
            # leaning over or a passer-by, not a meal: the table simply stays free.
            short_visit = bool(
                guests_left and dishes_present is False and table.cleanliness == Cleanliness.CLEAN
                and table.occupied_since and timezone.now() - table.occupied_since < SHORT_VISIT
            )
            if dishes_present:
                cleanliness = Cleanliness.NEEDS_CLEARING
            elif dishes_present is False and not customers_present and table.restaurant.camera_marks_free:
                # The restaurant lets its cameras free tables: empty, nothing but its usual items -> Free.
                cleanliness = Cleanliness.CLEAN
            elif short_visit:
                cleanliness = None  # still clean: back to Ready
            elif dishes_present is False:
                if guests_left or (not customers_present and table.cleanliness == Cleanliness.NEEDS_CLEARING):
                    cleanliness = Cleanliness.NEEDS_CLEANING  # no dishes, but a person still has to clean
                else:
                    cleanliness = None  # unchanged
            elif guests_left:
                cleanliness = Cleanliness.NEEDS_CLEARING  # the camera can't see dishes: assume they're there
            else:
                cleanliness = None  # unchanged (or not checked)

            note = f"{inspection.reference} from {device_id or 'camera'}"
            if confidence is not None:
                note += f", confidence {confidence:.2f}"
            table = table_services.change_table_state(
                table, source=TableStatusHistory.Source.CAMERA, inspected=True,
                is_occupied=customers_present, cleanliness=cleanliness, note=note,
            )
            if was_occupied and not customers_present:
                reservation_services.finish_seated_reservations(table, None, note=f"Guests left ({inspection.reference})")
            if customers_present and not was_occupied:  # the booked guests have come: no longer "Reserved"
                reservation_services.seat_arriving_booking(table, None, note=f"Guests sat down, seen by {device_id or 'the camera'}")

            # Leftovers/dishes and no customers: alert the assigned waiter once, when the table is left
            # dirty - not again every time the camera confirms the same mess.
            if not customers_present and dishes_present and table.assigned_waiter and not was_left_dirty:
                notifications.notify(
                    [table.assigned_waiter],
                    restaurant=table.restaurant,
                    kind=Notification.Kind.CLEANING_NEEDED,
                    title=f"{table.label} needs clearing",
                    message="AI camera detected dishes/leftovers. Please clear and reset the table.",
                    link=reverse("tasks:waiter_home"),
                )

        inspection.resulting_status = table_services.status_of(table)
        inspection.save(update_fields=["resulting_status"])
        # No manager notification per camera check: the floor, Live CCTV and "Needs you now" already
        # update live, and a camera re-checks tables every few seconds. Checks by people still notify.
    return inspection


def notify_managers(inspection, exclude=None):
    table = inspection.table
    who = "camera" if inspection.source == Source.CAMERA else (
        inspection.inspector.get_full_name() or inspection.inspector.username
    )
    managers = [m for m in notifications.staff_with_roles(table.restaurant, Role.MANAGER) if m != exclude]
    notifications.notify(
        managers, restaurant=table.restaurant, kind=Notification.Kind.INSPECTION,
        title=f"{table.label} inspected: {TableStatus(inspection.resulting_status).label}",
        message=f"{inspection.reference} by {who}.",
        link=reverse("inspections:detail", args=[inspection.pk]),
    )
