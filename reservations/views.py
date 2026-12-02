"""Views for the booking desk, door waitlist actions, and reservation details."""
# views.py: the web pages and form handlers of the reservations app (routes in urls.py).
# Every view is protected by @booking_staff_required (managers and receptionists only) and every query is
# limited to request.restaurant, which core/middleware.py sets from the logged-in user's restaurant.
# The views only read forms and show messages; the real rules are in services.py and waitlist.py.

# timedelta for "next 6 hours" and "30 minutes from now".
from datetime import timedelta

# The messages framework: one-off success/error banners shown on the next page.
from django.contrib import messages
# Services raise ValidationError for problems we show to the user.
from django.core.exceptions import ValidationError
# Paginator splits the reservation list into pages of 25.
from django.core.paginator import Paginator
# get_object_or_404: fetch a row or return a 404 page; redirect: send the browser elsewhere; render: template.
from django.shortcuts import get_object_or_404, redirect, render
# reverse() turns a URL name into a path, e.g. "reservations:detail" -> "/reservations/5/".
from django.urls import reverse
# timezone.now() / localtime() for "now".
from django.utils import timezone
# @require_POST: the view refuses GET (HTTP 405), so state-changing actions need a POST form (with CSRF token).
from django.views.decorators.http import require_POST

# Decorator that allows only logged-in managers and receptionists linked to a restaurant (else 403).
from core.permissions import booking_staff_required
# The floor (tables by section) context shared by the dashboards, included in the desk context.
from tables.views import floor_context
# when() formats a datetime like "Today, 8:30 PM" for messages.
from core.templatetags.ui import when

# Needed to look up the table chosen in the queue's "Seat" form.
from tables.models import RestaurantTable

# The booking services and the door-queue logic.
from . import services, waitlist
# The forms used on the desk/Floor and the list page.
from .forms import BookingForm, BookingSearchForm, ReservationFilterForm, WaitlistForm, WalkInForm
# Models queried by these views.
from .models import Reservation, WaitlistEntry

# Short alias for the status enum.
Status = Reservation.Status


# --- Booking desk ----------------------------------------------------------------------------


# Helper (not a URL view) that builds the receptionist's side of the Floor: the walk-in form with the
# tables Ready now, bookings expected in the next 6 hours, seated bookings and a count of later bookings.
# Called by desk_context() and by core/floor.py's live_context() for receptionists. Returns a dict.
def upcoming_context(request):
    """Walk-in form (Ready tables right now), guests expected in the next hours and seated bookings. Refreshed live."""
    now = timezone.now()
    # Restaurant scoping: only this restaurant's bookings. select_related("table") avoids one query per row.
    bookings = Reservation.objects.for_restaurant(request.restaurant).select_related("table")
    # Tables that could take at least 1 guest right now and are Ready (walk_in=True).
    ready_now = services.available_tables(
        request.restaurant, start=now, end=services.end_for(request.restaurant, now), party_size=1, walk_in=True,
    )
    return {
        "ready_now": ready_now,
        # prefix="walkin" names the inputs "walkin-table", "walkin-guests"... to avoid clashes.
        "walk_in_form": WalkInForm(restaurant=request.restaurant, ready_tables=ready_now, prefix="walkin"),
        # Not seated yet, not ended, starting within the next 6 hours.
        "upcoming": bookings.filter(status__in=Reservation.WAITING_STATUSES, end_at__gt=now,
                                    start_at__lte=now + timedelta(hours=6)).order_by("start_at"),
        # Guests currently at their tables (the "Left" button completes them).
        "seated": bookings.filter(status=Status.SEATED).order_by("seated_at"),
        # How many waiting bookings start more than 6 hours from now.
        "later_count": bookings.filter(status__in=Reservation.WAITING_STATUSES, start_at__gt=now + timedelta(hours=6)).count(),
    }


# Helper: if the search form is valid, list the suitable free tables for that date/time/party/section.
# Returns {"suggestions": None} when the form is not valid (e.g. no search was made).
def search_context(request, form):
    """Suitable tables for the desk's search (date, time, guests, section)."""
    if not form.is_valid():
        return {"suggestions": None}
    data = form.cleaned_data
    # start_at was built in BookingSearchForm.clean(); end uses the given duration or the restaurant default.
    end = services.end_for(request.restaurant, data["start_at"], data.get("duration"))
    suggestions = services.available_tables(
        request.restaurant, start=data["start_at"], end=end, party_size=data["guests"], section=data.get("section"),
    )
    return {"suggestions": suggestions, "search_end": end}


# Helper used by core/floor.py's floor_screen(): everything the desk part of the Floor needs (search form,
# booking form, suggested tables, upcoming bookings and the floor). booking_form is passed when a booking
# failed, so the form is shown again with its errors.
def desk_context(request, booking_form=None):
    """Build combined search, booking, upcoming, and floor context for the desk."""
    now = timezone.localtime()
    # Which data fills the search form: the failed booking's POST data, or the GET search (if "guests" is in
    # the URL), or None (an empty, unbound form).
    search_data = request.POST if booking_form is not None else (request.GET if "guests" in request.GET else None)
    # Default values: today, the hour of "30 minutes from now" (e.g. 19:00), 2 guests.
    search = BookingSearchForm(search_data, restaurant=request.restaurant, initial={
        "date": now.date(), "time": (now + timedelta(minutes=30)).strftime("%H:00"), "guests": 2,
    })
    # ** unpacks each helper's dict into one combined context dict.
    return {
        "search_form": search,
        "booking_form": booking_form or BookingForm(restaurant=request.restaurant, initial=search.initial),
        **search_context(request, search),
        **upcoming_context(request),
        **floor_context(request),
    }


# Helper: where to go after a POST from the Floor. The forms send a hidden "next" field (the current page).
# Only local paths starting with "/" (and not "//", which would be another website) are followed, to avoid
# an open redirect; otherwise we go to the desk.
def back_to_floor(request):
    """After a walk-in or booking: back to the screen the form was on (the Floor)."""
    next_url = request.POST.get("next", "")
    return redirect(next_url if next_url.startswith("/") and not next_url.startswith("//") else "reservations:desk")


# URL /reservations/desk/ (the "Floor" menu item). The decorator checks the role first.
@booking_staff_required
def desk(request):
    """Render the unified Floor and booking desk view."""
    # Imported inside the function: core/floor.py and this file use each other, so a local import avoids
    # a circular import when the modules are first loaded.
    from core.floor import floor_screen
    return floor_screen(request)


# URL /reservations/book/ - the "+ Booking" drawer posts here. Decorators run top to bottom: role check,
# then POST-only.
@booking_staff_required
@require_POST
def book(request):
    """Handle booking form submission and show field or conflict errors."""
    form = BookingForm(request.POST, restaurant=request.restaurant)
    if form.is_valid():
        data = form.cleaned_data
        try:
            # The service checks the role, table, party size and overlaps, then saves the booking.
            reservation = services.create_reservation(
                restaurant=request.restaurant, table=data["table"], customer_name=data["customer_name"],
                phone=data["phone"], party_size=data["guests"], start_at=data["start_at"],
                duration_minutes=data.get("duration"), remarks=data["remarks"], created_by=request.user,
            )
        # The service's errors (including BookingConflict) are copied onto the form. A key that is not a
        # form field (e.g. "start_at", "party_size") becomes a general form error (field=None).
        except ValidationError as exc:
            for field, problems in exc.message_dict.items():
                form.add_error(field if field in form.fields else None, problems)
        # try/except/else: "else" runs only when no exception happened, i.e. the booking was saved.
        else:
            messages.success(request, f"Booked {reservation.reference}: {reservation.table.label} for "
                                      f"{reservation.customer_name}, {when(reservation.start_at)}.")
            return back_to_floor(request)
    # Invalid form or refused booking: show the Floor again with the drawer open and the errors, status 400.
    from core.floor import floor_screen
    return floor_screen(request, booking_form=form, status=400)


# URL /reservations/walk-in/ - the "+ Walk-in" drawer posts here.
@booking_staff_required
@require_POST
def walk_in(request):
    """Seat walk-in guests immediately on a ready table."""
    # The service re-checks that the chosen table is Ready right now.
    # prefix="walkin" must match the prefix used when the form was displayed.
    form = WalkInForm(request.POST, restaurant=request.restaurant, prefix="walkin")
    if form.is_valid():
        data = form.cleaned_data
        try:
            reservation = services.seat_walk_in(
                restaurant=request.restaurant, table=data["table"], party_size=data["guests"],
                customer_name=data["customer_name"], created_by=request.user,
            )
        except ValidationError as exc:
            # exc.messages is a list of all error texts; join them into one banner.
            messages.error(request, " ".join(exc.messages))
        else:
            messages.success(request, f"Walk-in seated at {reservation.table.label} ({reservation.reference}).")
    else:
        messages.error(request, "Choose a free table and the number of guests.")
    # Always go back to the Floor (Post/Redirect/Get, so a browser refresh does not resubmit the form).
    return back_to_floor(request)


# --- Waiting at the door -----------------------------------------------------------------------


# URL /reservations/queue/add/ - the "add to queue" form in the waitlist drawer.
@booking_staff_required
@require_POST
def waitlist_add(request):
    """Add a waiting party to the door queue with a predicted wait quote."""
    form = WaitlistForm(request.POST, prefix="wait")
    if form.is_valid():
        data = form.cleaned_data
        entry = waitlist.add(request.restaurant, party_size=data["guests"], user=request.user,
                             customer_name=data["customer_name"], phone=data["phone"])
        # Turn the quoted minutes into words: 0 -> free now, a number -> "about N min", None -> no table fits.
        wait = ("a table is free now" if entry.quoted_minutes == 0 else
                f"about {entry.quoted_minutes} min" if entry.quoted_minutes is not None else
                "no table is big enough right now")
        messages.success(request, f"{entry.name} ({entry.party_size}) added to the queue: {wait}.")
    else:
        messages.error(request, "Enter the number of guests (and a valid phone number, if any).")
    return back_to_floor(request)


# URL /reservations/queue/<pk>/seat/ - the "Seat at T5" button next to a waiting party. The table id comes
# from a hidden "table" input in that form.
@booking_staff_required
@require_POST
def waitlist_seat(request, pk):
    """Seat a queued waitlist party at the selected table."""
    # Both lookups include restaurant=request.restaurant, so another restaurant's entry or table gives 404.
    entry = get_object_or_404(WaitlistEntry, pk=pk, restaurant=request.restaurant)
    table = get_object_or_404(RestaurantTable, pk=request.POST.get("table"), restaurant=request.restaurant)
    try:
        waitlist.seat(entry, table, user=request.user)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    else:
        messages.success(request, f"{entry.name} ({entry.party_size}) seated at {table.label}.")
    return back_to_floor(request)


# URL /reservations/queue/<pk>/left/ - the "Left" button next to a waiting party.
@booking_staff_required
@require_POST
def waitlist_left(request, pk):
    """Mark a waiting party as having left the queue."""
    entry = get_object_or_404(WaitlistEntry, pk=pk, restaurant=request.restaurant)
    waitlist.left(entry)
    messages.info(request, f"{entry.name} removed from the queue.")
    return back_to_floor(request)


# --- Reservation list and detail ---------------------------------------------------------------


# Helper shared by the list page and its live fragment: applies the filter bar and paginates.
def list_context(request):
    """Filter and paginate reservations for the active restaurant."""
    # "request.GET or None": with no query string the form is unbound, and filter() shows the active bookings.
    filter_form = ReservationFilterForm(request.GET or None)
    # Restaurant-scoped queryset; select_related loads the table and creator in the same query.
    reservations = filter_form.filter(
        Reservation.objects.for_restaurant(request.restaurant).select_related("table", "created_by")
    ).order_by("start_at")
    # 25 bookings per page; get_page() handles a missing or invalid ?page= by giving a valid page.
    page_obj = Paginator(reservations, 25).get_page(request.GET.get("page"))
    return {"filter_form": filter_form, "reservations": page_obj.object_list, "page_obj": page_obj}


# URL /reservations/ - the full "All bookings" page.
@booking_staff_required
def reservation_list(request):
    """Render the full reservations list page."""
    return render(request, "reservations/list.html", {"page_title": "Reservations", **list_context(request)})


# URL /reservations/live/ - only the table part (reservations/_table.html). list.html re-fetches it when a
# "reservations" WebSocket event arrives, so the list updates without reloading the page.
@booking_staff_required
def reservation_list_fragment(request):
    """Render the live-updating reservation table partial."""
    return render(request, "reservations/_table.html", list_context(request))


# URL /reservations/<pk>/ - one booking's page with its history and the buttons for allowed next statuses.
@booking_staff_required
def reservation_detail(request, pk):
    """Display one reservation along with its status history and allowed actions."""
    # Scoped by restaurant: a booking id from another restaurant gives 404.
    reservation = get_object_or_404(
        Reservation.objects.for_restaurant(request.restaurant).select_related("table", "created_by"), pk=pk
    )
    return render(request, "reservations/detail.html", {
        "reservation": reservation,
        # Uses the related_name "history" from ReservationHistory.reservation.
        "history": reservation.history.select_related("changed_by"),
        # Only valid moves from the current status become buttons.
        "next_statuses": services.allowed_next_statuses(reservation),
        "page_title": f"{reservation.reference} · {reservation.customer_name}",
    })


# URL /reservations/<pk>/status/ - the status buttons (detail page, and the Floor's "Seat" and "Left"
# buttons for bookings) post a hidden "to_status" here.
@booking_staff_required
@require_POST
def change_status(request, pk):
    """Transition a reservation to a new workflow status and redirect back."""
    reservation = get_object_or_404(Reservation.objects.for_restaurant(request.restaurant), pk=pk)
    to_status = request.POST.get("to_status", "")
    # Status.values is the list of valid database values ("PENDING", "CONFIRMED", ...).
    if to_status not in Status.values:
        messages.error(request, "Unknown status.")
    else:
        try:
            # The service checks the role and the allowed transition, and updates the table.
            reservation = services.change_status(reservation, to_status, request.user, note=request.POST.get("note", ""))
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            # get_status_display() is generated by Django for choice fields: returns the label, e.g. "Seated".
            messages.success(request, f"{reservation.reference} is now {reservation.get_status_display()}.")
    # Go back to "next" if it is a path starting with "/" (unlike back_to_floor, "//" is not rejected here),
    # otherwise to the booking's detail page.
    next_url = request.POST.get("next", "")
    safe = next_url.startswith("/") and not next_url.startswith("//")
    return redirect(next_url if safe else reverse("reservations:detail", args=[pk]))
