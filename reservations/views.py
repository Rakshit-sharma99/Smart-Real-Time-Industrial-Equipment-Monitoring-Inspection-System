"""Views for the booking desk, door waitlist actions, and reservation details."""
from datetime import timedelta

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.permissions import booking_staff_required
from tables.views import floor_context
from core.templatetags.ui import when

from tables.models import RestaurantTable

from . import services, waitlist
from .forms import BookingForm, BookingSearchForm, ReservationFilterForm, WaitlistForm, WalkInForm
from .models import Reservation, WaitlistEntry

Status = Reservation.Status


# --- Booking desk ----------------------------------------------------------------------------


def upcoming_context(request):
    """Walk-in form (Ready tables right now), guests expected in the next hours and seated bookings. Refreshed live."""
    now = timezone.now()
    bookings = Reservation.objects.for_restaurant(request.restaurant).select_related("table")
    ready_now = services.available_tables(
        request.restaurant, start=now, end=services.end_for(request.restaurant, now), party_size=1, walk_in=True,
    )
    return {
        "ready_now": ready_now,
        "walk_in_form": WalkInForm(restaurant=request.restaurant, ready_tables=ready_now, prefix="walkin"),
        "upcoming": bookings.filter(status__in=Reservation.WAITING_STATUSES, end_at__gt=now,
                                    start_at__lte=now + timedelta(hours=6)).order_by("start_at"),
        "seated": bookings.filter(status=Status.SEATED).order_by("seated_at"),
        "later_count": bookings.filter(status__in=Reservation.WAITING_STATUSES, start_at__gt=now + timedelta(hours=6)).count(),
    }


def search_context(request, form):
    """Suitable tables for the desk's search (date, time, guests, section)."""
    if not form.is_valid():
        return {"suggestions": None}
    data = form.cleaned_data
    end = services.end_for(request.restaurant, data["start_at"], data.get("duration"))
    suggestions = services.available_tables(
        request.restaurant, start=data["start_at"], end=end, party_size=data["guests"], section=data.get("section"),
    )
    return {"suggestions": suggestions, "search_end": end}


def desk_context(request, booking_form=None):
    """Build combined search, booking, upcoming, and floor context for the desk."""
    now = timezone.localtime()
    search_data = request.POST if booking_form is not None else (request.GET if "guests" in request.GET else None)
    search = BookingSearchForm(search_data, restaurant=request.restaurant, initial={
        "date": now.date(), "time": (now + timedelta(minutes=30)).strftime("%H:00"), "guests": 2,
    })
    return {
        "search_form": search,
        "booking_form": booking_form or BookingForm(restaurant=request.restaurant, initial=search.initial),
        **search_context(request, search),
        **upcoming_context(request),
        **floor_context(request),
    }


def back_to_floor(request):
    """After a walk-in or booking: back to the screen the form was on (the Floor)."""
    next_url = request.POST.get("next", "")
    return redirect(next_url if next_url.startswith("/") and not next_url.startswith("//") else "reservations:desk")


@booking_staff_required
def desk(request):
    """Render the unified Floor and booking desk view."""
    from core.floor import floor_screen
    return floor_screen(request)


@booking_staff_required
@require_POST
def book(request):
    """Handle booking form submission and show field or conflict errors."""
    form = BookingForm(request.POST, restaurant=request.restaurant)
    if form.is_valid():
        data = form.cleaned_data
        try:
            reservation = services.create_reservation(
                restaurant=request.restaurant, table=data["table"], customer_name=data["customer_name"],
                phone=data["phone"], party_size=data["guests"], start_at=data["start_at"],
                duration_minutes=data.get("duration"), remarks=data["remarks"], created_by=request.user,
            )
        except ValidationError as exc:
            for field, problems in exc.message_dict.items():
                form.add_error(field if field in form.fields else None, problems)
        else:
            messages.success(request, f"Booked {reservation.reference}: {reservation.table.label} for "
                                      f"{reservation.customer_name}, {when(reservation.start_at)}.")
            return back_to_floor(request)
    from core.floor import floor_screen
    return floor_screen(request, booking_form=form, status=400)


@booking_staff_required
@require_POST
def walk_in(request):
    """Seat walk-in guests immediately on a ready table."""
    # The service re-checks that the chosen table is Ready right now.
    form = WalkInForm(request.POST, restaurant=request.restaurant, prefix="walkin")
    if form.is_valid():
        data = form.cleaned_data
        try:
            reservation = services.seat_walk_in(
                restaurant=request.restaurant, table=data["table"], party_size=data["guests"],
                customer_name=data["customer_name"], created_by=request.user,
            )
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            messages.success(request, f"Walk-in seated at {reservation.table.label} ({reservation.reference}).")
    else:
        messages.error(request, "Choose a free table and the number of guests.")
    return back_to_floor(request)


# --- Waiting at the door -----------------------------------------------------------------------


@booking_staff_required
@require_POST
def waitlist_add(request):
    """Add a waiting party to the door queue with a predicted wait quote."""
    form = WaitlistForm(request.POST, prefix="wait")
    if form.is_valid():
        data = form.cleaned_data
        entry = waitlist.add(request.restaurant, party_size=data["guests"], user=request.user,
                             customer_name=data["customer_name"], phone=data["phone"])
        wait = ("a table is free now" if entry.quoted_minutes == 0 else
                f"about {entry.quoted_minutes} min" if entry.quoted_minutes is not None else
                "no table is big enough right now")
        messages.success(request, f"{entry.name} ({entry.party_size}) added to the queue: {wait}.")
    else:
        messages.error(request, "Enter the number of guests (and a valid phone number, if any).")
    return back_to_floor(request)


@booking_staff_required
@require_POST
def waitlist_seat(request, pk):
    """Seat a queued waitlist party at the selected table."""
    entry = get_object_or_404(WaitlistEntry, pk=pk, restaurant=request.restaurant)
    table = get_object_or_404(RestaurantTable, pk=request.POST.get("table"), restaurant=request.restaurant)
    try:
        waitlist.seat(entry, table, user=request.user)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    else:
        messages.success(request, f"{entry.name} ({entry.party_size}) seated at {table.label}.")
    return back_to_floor(request)


@booking_staff_required
@require_POST
def waitlist_left(request, pk):
    """Mark a waiting party as having left the queue."""
    entry = get_object_or_404(WaitlistEntry, pk=pk, restaurant=request.restaurant)
    waitlist.left(entry)
    messages.info(request, f"{entry.name} removed from the queue.")
    return back_to_floor(request)


# --- Reservation list and detail ---------------------------------------------------------------


def list_context(request):
    """Filter and paginate reservations for the active restaurant."""
    filter_form = ReservationFilterForm(request.GET or None)
    reservations = filter_form.filter(
        Reservation.objects.for_restaurant(request.restaurant).select_related("table", "created_by")
    ).order_by("start_at")
    page_obj = Paginator(reservations, 25).get_page(request.GET.get("page"))
    return {"filter_form": filter_form, "reservations": page_obj.object_list, "page_obj": page_obj}


@booking_staff_required
def reservation_list(request):
    """Render the full reservations list page."""
    return render(request, "reservations/list.html", {"page_title": "Reservations", **list_context(request)})


@booking_staff_required
def reservation_list_fragment(request):
    """Render the live-updating reservation table partial."""
    return render(request, "reservations/_table.html", list_context(request))


@booking_staff_required
def reservation_detail(request, pk):
    """Display one reservation along with its status history and allowed actions."""
    reservation = get_object_or_404(
        Reservation.objects.for_restaurant(request.restaurant).select_related("table", "created_by"), pk=pk
    )
    return render(request, "reservations/detail.html", {
        "reservation": reservation,
        "history": reservation.history.select_related("changed_by"),
        "next_statuses": services.allowed_next_statuses(reservation),
        "page_title": f"{reservation.reference} · {reservation.customer_name}",
    })


@booking_staff_required
@require_POST
def change_status(request, pk):
    """Transition a reservation to a new workflow status and redirect back."""
    reservation = get_object_or_404(Reservation.objects.for_restaurant(request.restaurant), pk=pk)
    to_status = request.POST.get("to_status", "")
    if to_status not in Status.values:
        messages.error(request, "Unknown status.")
    else:
        try:
            reservation = services.change_status(reservation, to_status, request.user, note=request.POST.get("note", ""))
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            messages.success(request, f"{reservation.reference} is now {reservation.get_status_display()}.")
    next_url = request.POST.get("next", "")
    return redirect(next_url if next_url.startswith("/") else reverse("reservations:detail", args=[pk]))
