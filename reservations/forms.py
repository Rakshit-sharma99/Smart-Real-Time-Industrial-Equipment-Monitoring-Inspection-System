"""Forms for table availability search, booking creation, walk-ins, waitlist, and filtering."""
# forms.py: Django forms used by views.py. They read and validate what staff type into the Floor screen
# drawers ("+ Booking", "+ Walk-in", queue) and the filter bar on the reservations list.
# These are plain forms.Form classes (not ModelForms): the views pass the cleaned data on to services.py,
# which does the real business checks (overlaps, table readiness) before anything is saved.

# datetime.combine joins a date and a time; timedelta is used for the "5 minutes in the past" allowance.
from datetime import datetime, timedelta

# Django's forms framework: Form, field types and widgets.
from django import forms
# Q objects let us combine conditions with OR (|) in the list search.
from django.db.models import Q
# timezone.make_aware / timezone.now for time-zone-aware datetimes (USE_TZ = True).
from django.utils import timezone

# Mixin from core/forms.py that adds Bootstrap CSS classes to every widget (and "is-invalid" on errors).
from core.forms import BootstrapFormMixin
# Sections and tables of a restaurant, used as the choices of the dropdowns / radio buttons.
from tables.models import RestaurantSection, RestaurantTable
from tables.services import on_floor

# Reservation (for its Status choices) and the shared phone number validator.
from .models import Reservation, phone_validator


# Helper used by BookingSearchForm.clean(): turns the separate date and time inputs into one datetime.
# make_aware() attaches Django's current time zone, so the value can be compared with timezone.now().
def local_datetime(day, time_of_day):
    """Date + time typed at the desk -> aware datetime in the restaurant's time zone."""
    return timezone.make_aware(datetime.combine(day, time_of_day))


# Search part of the "+ Booking" drawer: the desk enters when, how many guests and (optionally) where,
# and views.search_context() lists the suitable free tables. BootstrapFormMixin comes first so its
# __init__ runs and styles the widgets.
class BookingSearchForm(BootstrapFormMixin, forms.Form):
    """Step 1 at the desk: when, how many guests, where."""

    # Booking date; the widget renders an HTML5 date picker.
    date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    # Booking time; HTML5 time picker with a step of 900 seconds (15-minute steps).
    time = forms.TimeField(widget=forms.TimeInput(attrs={"type": "time", "step": 900}))
    # Party size, between 1 and 30.
    guests = forms.IntegerField(min_value=1, max_value=30)
    # Optional section filter. The queryset starts empty (.none()) and is set per restaurant in __init__.
    section = forms.ModelChoiceField(queryset=RestaurantSection.objects.none(), required=False, empty_label="Any section")
    # Optional stay length in minutes (15 to 360); left empty, the restaurant's default length is used.
    duration = forms.IntegerField(required=False, min_value=15, max_value=360, label="Minutes",
                                  widget=forms.NumberInput(attrs={"placeholder": "Default"}))

    # The view passes restaurant=request.restaurant. We restrict the section choices to that restaurant,
    # so a user cannot pick (or post the id of) another restaurant's section.
    def __init__(self, *args, restaurant=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.restaurant = restaurant
        self.fields["section"].queryset = RestaurantSection.objects.filter(restaurant=restaurant)

    # Form-wide validation that runs after each field is cleaned: builds "start_at" from date + time and
    # rejects times more than 5 minutes in the past. add_error() attaches the message to the "time" field.
    def clean(self):
        cleaned = super().clean()
        if cleaned.get("date") and cleaned.get("time"):
            cleaned["start_at"] = local_datetime(cleaned["date"], cleaned["time"])
            if cleaned["start_at"] < timezone.now() - timedelta(minutes=5):
                self.add_error("time", "This time has already passed.")
        return cleaned


# The full booking form posted to views.book. It inherits all the search fields (and the clean() above
# that creates start_at) and adds the chosen table and the customer's details.
class BookingForm(BookingSearchForm):
    """Step 2: the chosen table and the customer's details."""

    # The table, shown as radio buttons next to the suggested tables; custom "required" message.
    table = forms.ModelChoiceField(queryset=RestaurantTable.objects.none(), widget=forms.RadioSelect,
                                   error_messages={"required": "Choose one of the suggested tables."})
    # Customer's name (required).
    customer_name = forms.CharField(max_length=100, label="Customer name")
    # Phone is required for bookings here and checked with the same regex as the model.
    phone = forms.CharField(max_length=20, validators=[phone_validator])
    # Optional notes, shown as a 2-row text area with an example placeholder.
    remarks = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2, "placeholder": "Birthday, high chair, allergies..."}))

    # Calls the parent __init__ (which sets up sections), then limits table choices to this restaurant's
    # active tables. Overlap and capacity are checked later in services.create_reservation.
    def __init__(self, *args, restaurant=None, **kwargs):
        super().__init__(*args, restaurant=restaurant, **kwargs)
        self.fields["table"].queryset = on_floor(RestaurantTable.objects.filter(restaurant=restaurant, is_active=True), restaurant)


# The "+ Walk-in" drawer form, posted to views.walk_in: seat guests who arrive without a booking.
class WalkInForm(BootstrapFormMixin, forms.Form):
    """Form for immediately seating walk-in guests at a ready table."""

    # Which table; the dropdown starts with "Choose a free table".
    table = forms.ModelChoiceField(queryset=RestaurantTable.objects.none(), empty_label="Choose a free table")
    # Number of guests, 1 to 30.
    guests = forms.IntegerField(min_value=1, max_value=30)
    # Name is optional for walk-ins.
    customer_name = forms.CharField(max_length=100, required=False, label="Name (optional)")

    # restaurant scopes the valid tables. ready_tables (passed by views.upcoming_context when showing the
    # drawer) replaces the dropdown's choices with only the tables that are Ready right now. Validation still
    # uses the queryset (any active table of the restaurant), so services.seat_walk_in re-checks readiness.
    def __init__(self, *args, restaurant=None, ready_tables=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["table"].queryset = on_floor(RestaurantTable.objects.filter(restaurant=restaurant, is_active=True), restaurant)
        if ready_tables is not None:
            # Each choice is (value, label), e.g. (5, "T5 · 4 seats · Terrace").
            self.fields["table"].choices = [("", "Choose a free table")] + [
                (t.pk, f"{t.label} · {t.capacity} seats · {t.section.name}") for t in ready_tables
            ]


# The "add to queue" form in the waitlist drawer, posted to views.waitlist_add.
class WaitlistForm(BootstrapFormMixin, forms.Form):
    """Form for adding a party to the door waiting queue."""

    # Party size, pre-filled with 2.
    guests = forms.IntegerField(min_value=1, max_value=30, initial=2)
    # Optional name.
    customer_name = forms.CharField(max_length=100, required=False, label="Name (optional)")
    # Optional phone; if typed, it must match the phone format.
    phone = forms.CharField(max_length=20, required=False, label="Phone (optional)",
                            validators=[phone_validator])


# The filter bar above the "All bookings" list (views.list_context). Submitted with GET, so the filters
# appear in the URL and the live-refresh fragment can reuse them.
class ReservationFilterForm(BootstrapFormMixin, forms.Form):
    """Filter bar for the reservation list by date, status, or customer search."""

    # Status dropdown: two special options ("upcoming", "all") followed by every real status.
    STATUS_CHOICES = [("upcoming", "Upcoming & seated"), ("all", "All statuses"), *Reservation.Status.choices]

    # Optional: only bookings starting on this date.
    date = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    # Optional status filter (empty means "upcoming").
    status = forms.ChoiceField(required=False, choices=STATUS_CHOICES)
    # Optional search text for name, phone or reference.
    q = forms.CharField(required=False, label="Search", widget=forms.TextInput(attrs={"type": "search", "placeholder": "Name, phone or RS-0001"}))

    # Applies the filters to a queryset and returns the narrowed queryset (views.list_context calls this).
    def filter(self, reservations):
        """Apply validated filter parameters to a Reservation queryset."""
        # Unbound (no GET parameters) or invalid form: just show the active bookings.
        if not self.is_valid():
            return reservations.active()
        data = self.cleaned_data
        status = data["status"] or "upcoming"
        # "upcoming": active bookings that have not ended yet (includes guests seated right now).
        if status == "upcoming":
            reservations = reservations.active().filter(end_at__gt=timezone.now())
        # A real status was chosen: show only that one ("all" applies no status filter).
        elif status != "all":
            reservations = reservations.filter(status=status)
        # "__date" compares only the date part of start_at.
        if data["date"]:
            reservations = reservations.filter(start_at__date=data["date"])
        if data["q"]:
            query = data["q"].strip()
            # Q objects joined with | mean OR: name contains, phone contains, or reference matches exactly.
            # "icontains"/"iexact" ignore upper/lower case.
            reservations = reservations.filter(
                Q(customer_name__icontains=query) | Q(phone__icontains=query) | Q(reference__iexact=query)
            )
        return reservations
