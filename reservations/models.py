"""Data models for table bookings, status audit history, and door waitlist entries."""
# models.py: the database tables of the reservations app.
#   Reservation        - one booking (or walk-in) holding a time slot on one table.
#   ReservationHistory - an audit row written every time a booking changes status.
#   WaitlistEntry      - a party waiting at the door with no booking.
# The rules (who may book, overlap checks, status flow) live in services.py and waitlist.py;
# tables/services.py reads Reservation to decide when a table shows as "Reserved".

# settings.AUTH_USER_MODEL: points at the user model, so ForeignKeys to staff users work even if it is swapped.
from django.conf import settings
# Field validators: MinValueValidator (at least 1 guest) and RegexValidator (phone number format).
from django.core.validators import MinValueValidator, RegexValidator
# models: base Model class, field types, Index and CheckConstraint.
from django.db import models
# F() refers to another column of the same row; Q() builds conditions. Both are used in the CheckConstraints.
from django.db.models import F, Q
# timezone.now() gives a time-zone-aware "now" (USE_TZ = True); used for created_at defaults.
from django.utils import timezone

# Every booking belongs to one restaurant and one table, which are defined in the tables app.
from tables.models import Restaurant, RestaurantTable

# One shared validator for phone fields (also reused by forms.py). The regex allows an optional "+", then a
# digit, then 5-18 more digits/spaces/dashes. The second argument is the error message shown to the user.
phone_validator = RegexValidator(r"^\+?[0-9][0-9 -]{5,18}$", "Enter a phone number (digits, spaces, dashes, optional +).")


# A custom QuerySet: adds our own chainable filter methods, e.g.
# Reservation.objects.for_restaurant(r).active().overlapping(start, end).
class ReservationQuerySet(models.QuerySet):
    """Reusable filters for restaurant-scoped and time-overlapping bookings."""

    # Keeps only one restaurant's bookings (restaurant scoping, so staff never see another restaurant's data).
    def for_restaurant(self, restaurant):
        """Restrict bookings to a single restaurant."""
        return self.filter(restaurant=restaurant)

    # Keeps bookings whose status still holds the table (Pending, Confirmed, Arrived, Seated).
    # Cancelled, completed and no-show bookings no longer block the table.
    def active(self):
        """Bookings that still claim their time slot on the table."""
        return self.filter(status__in=Reservation.ACTIVE_STATUSES)

    # The overlap test used for double-booking checks: two slots overlap when each starts before the
    # other ends. "__lt" = less than, "__gt" = greater than. A slot ending at 8:00 and one starting at 8:00
    # do not overlap because both comparisons are strict.
    def overlapping(self, start, end):
        """Time slots that overlap [start, end). Touching slots (one ends as the next starts) do not overlap."""
        return self.filter(start_at__lt=end, end_at__gt=start)


# The main booking model. A walk-in is also stored as a Reservation (source = WALK_IN) that starts "now".
class Reservation(models.Model):
    """A table booking or walk-in seating occupying a time slot on one table."""

    # TextChoices: an enum whose members are (database value, human label). Used for the status field.
    # The allowed moves between these statuses are listed in services.TRANSITIONS.
    class Status(models.TextChoices):
        # Booked but not yet confirmed.
        PENDING = "PENDING", "Pending"
        # Booking accepted (the default for new bookings).
        CONFIRMED = "CONFIRMED", "Confirmed"
        # Guests have come in but are not sitting yet.
        ARRIVED = "ARRIVED", "Arrived"
        # Guests are at the table (the table becomes occupied).
        SEATED = "SEATED", "Seated"
        # Guests have left (the table then needs clearing).
        COMPLETED = "COMPLETED", "Completed"
        # Booking cancelled; the slot is released.
        CANCELLED = "CANCELLED", "Cancelled"
        # Guests never came (only allowed after the start time).
        NO_SHOW = "NO_SHOW", "No show"

    # Where the booking came from: made in advance at the desk/API, or a walk-in seated straight away.
    class Source(models.TextChoices):
        BOOKING = "BOOKING", "Booking"
        WALK_IN = "WALK_IN", "Walk-in"

    # Still holding the table's time slot (used for conflict checks).
    ACTIVE_STATUSES = (Status.PENDING, Status.CONFIRMED, Status.ARRIVED, Status.SEATED)
    # Guests not seated yet: the table is shown as Reserved during the hold window.
    WAITING_STATUSES = (Status.PENDING, Status.CONFIRMED, Status.ARRIVED)

    # Human-friendly code such as "RS-0007". null=True because it is only filled in after the first save
    # (it uses the id); unique=True so two bookings never share one; editable=False hides it from forms.
    reference = models.CharField(max_length=12, unique=True, null=True, blank=True, editable=False)
    # The restaurant this booking belongs to. PROTECT: a restaurant with bookings cannot be deleted.
    # related_name="reservations" lets us write restaurant.reservations.all().
    restaurant = models.ForeignKey(Restaurant, on_delete=models.PROTECT, related_name="reservations")
    # The booked table. PROTECT keeps booking history safe: a table with bookings cannot be deleted.
    # related_name lets tables/services.py use table.reservations.filter(...).
    table = models.ForeignKey(RestaurantTable, on_delete=models.PROTECT, related_name="reservations")
    # Name of the customer (walk-ins get "Walk-in" if no name is given, see services.seat_walk_in).
    customer_name = models.CharField(max_length=100)
    # Optional at database level (blank=True) because walk-ins may not give one; services.create_reservation
    # requires it for normal bookings. The regex validator checks the format.
    phone = models.CharField(max_length=20, blank=True, validators=[phone_validator])
    # Number of guests. "Guests" is the verbose name (label shown in forms/admin). Must be at least 1.
    party_size = models.PositiveSmallIntegerField("Guests", validators=[MinValueValidator(1)])
    # Start of the booked time slot (time-zone aware).
    start_at = models.DateTimeField()
    # End of the slot: start + duration (services.end_for). Together they form the slot [start_at, end_at).
    end_at = models.DateTimeField()
    # Current workflow status; max_length=10 fits the longest value "CONFIRMED". New bookings are Confirmed.
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.CONFIRMED)
    # Booking or walk-in; defaults to a normal booking.
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.BOOKING)
    # Free-text notes (birthday, high chair, allergies...). blank=True makes it optional.
    remarks = models.TextField(blank=True)
    # The staff member who made the booking. PROTECT: that user cannot be deleted while bookings point to them.
    # related_name="+" means no reverse accessor is created on the User model (we never need user.xxx_set).
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    # When the row was created. default=timezone.now (the function, not a call) is evaluated on each insert.
    created_at = models.DateTimeField(default=timezone.now)
    # The following timestamps record when each workflow step happened. null=True/blank=True because they
    # stay empty until that step happens (set in services.create_reservation and services.change_status).
    confirmed_at = models.DateTimeField(null=True, blank=True)
    arrived_at = models.DateTimeField(null=True, blank=True)
    seated_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    # Replaces the default manager so Reservation.objects has the custom QuerySet methods above.
    objects = ReservationQuerySet.as_manager()

    # Meta: options about the table as a whole rather than one field.
    class Meta:
        # Default sort order: earliest booking first; "id" breaks ties so the order is always stable.
        ordering = ["start_at", "id"]
        # Database indexes make the common lookups fast:
        indexes = [
            # "bookings of this table around this time" - the overlap/double-booking check.
            models.Index(fields=["table", "start_at"], name="reservation_table_start"),
            # "this restaurant's bookings by time" - lists and the desk's upcoming bookings.
            models.Index(fields=["restaurant", "start_at"], name="reservation_restaurant_start"),
            # "this restaurant's bookings with status X" - e.g. currently seated bookings.
            models.Index(fields=["restaurant", "status"], name="reservation_restaurant_status"),
        ]
        # CHECK constraints enforced by the database itself, even if code has a bug:
        constraints = [
            # A booking must end after it starts (F("start_at") compares with the same row's start_at).
            models.CheckConstraint(condition=Q(end_at__gt=F("start_at")), name="reservation_ends_after_start"),
            # A booking must have at least one guest.
            models.CheckConstraint(condition=Q(party_size__gte=1), name="reservation_has_guests"),
        ]

    # Text shown for a booking in the admin and shell, e.g. "RS-0007 Asha (4) T5".
    def __str__(self):
        return f"{self.reference} {self.customer_name} ({self.party_size}) {self.table}"

    # Overrides save() to generate the reference code. The id (pk) only exists after the first INSERT,
    # so we save first, then build "RS-" + the id padded to 4 digits (e.g. RS-0007).
    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.reference:
            self.reference = f"RS-{self.pk:04d}"
            # .update() writes just this column with one UPDATE query, without calling save() again.
            Reservation.objects.filter(pk=self.pk).update(reference=self.reference)

    # @property lets templates use reservation.is_waiting like a field (no brackets).
    # True while the guests have not been seated yet (Pending, Confirmed or Arrived).
    @property
    def is_waiting(self):
        return self.status in self.WAITING_STATUSES

    # True when the booking time has passed and the guests have not arrived (still Pending/Confirmed).
    @property
    def is_late(self):
        """Not arrived although the booking time has passed."""
        return self.status in (self.Status.PENDING, self.Status.CONFIRMED) and self.start_at < timezone.now()

    # Minutes between arriving and being seated, rounded to 1 decimal place; None if either time is missing.
    @property
    def waiting_minutes(self):
        """Arrival to seating, measured (None until both happened)."""
        if self.arrived_at and self.seated_at:
            return round((self.seated_at - self.arrived_at).total_seconds() / 60, 1)
        return None


# Audit trail: services.py writes one row each time a booking is created or changes status, so the
# detail page can show who did what and when.
class ReservationHistory(models.Model):
    """Audit trail entry recording each status transition on a Reservation."""

    # The booking this entry belongs to. CASCADE: deleting a booking deletes its history too.
    # related_name="history" gives reservation.history.all() (used on the detail page).
    reservation = models.ForeignKey(Reservation, on_delete=models.CASCADE, related_name="history")
    # The old status. blank=True because the very first entry (booking created) has no previous status.
    from_status = models.CharField(max_length=10, choices=Reservation.Status.choices, blank=True)
    # The new status after the change.
    to_status = models.CharField(max_length=10, choices=Reservation.Status.choices)
    # Who made the change. SET_NULL (with null=True): if the user is deleted, the history row is kept with
    # an empty user. It is also empty when a camera detection finished the booking. "+" = no reverse accessor.
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    # Optional free-text reason, e.g. "Walk-in seated" or "Guests left (IN-0003)".
    note = models.TextField(blank=True)
    # When the change happened.
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        # Oldest change first, so the history reads like a timeline.
        ordering = ["created_at", "id"]
        # Admin label for the list page (instead of Django's automatic "reservation historys").
        verbose_name_plural = "reservation history"

    # Readable text such as "RS-0007: CONFIRMED -> SEATED" ("-" when there was no previous status).
    def __str__(self):
        return f"{self.reservation.reference}: {self.from_status or '-'} -> {self.to_status}"


# A party queuing at the door. waitlist.py predicts their wait and seats them as a walk-in.
class WaitlistEntry(models.Model):
    """A party waiting at the door for a table (no booking). The Floor predicts which table frees up first."""

    # Life cycle of a queue entry: waiting -> seated (got a table) or left (gave up).
    class Status(models.TextChoices):
        WAITING = "WAITING", "Waiting"
        SEATED = "SEATED", "Seated"
        LEFT = "LEFT", "Left"

    # The restaurant whose door queue this is. CASCADE: deleting the restaurant deletes its queue.
    # related_name="waitlist" gives restaurant.waitlist.all().
    restaurant = models.ForeignKey(Restaurant, on_delete=models.CASCADE, related_name="waitlist")
    # Optional name (the `name` property below falls back to "Walk-in").
    customer_name = models.CharField(max_length=100, blank=True)
    # Number of guests in the party, at least 1.
    party_size = models.PositiveSmallIntegerField(validators=[MinValueValidator(1)])
    # Optional phone number, same format check as bookings.
    phone = models.CharField(max_length=20, blank=True, validators=[phone_validator])
    # Current queue state; every new entry starts as Waiting.
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.WAITING)
    # The wait (minutes) we told the party when they joined; null if no table was big enough to quote.
    quoted_minutes = models.PositiveSmallIntegerField(null=True, blank=True, help_text="Wait quoted when added.")
    # The table they were finally seated at. SET_NULL keeps the entry if the table is deleted.
    table = models.ForeignKey(RestaurantTable, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    # The walk-in Reservation created when they were seated (links the queue to the booking record).
    reservation = models.ForeignKey(Reservation, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    # Staff member who added the party. SET_NULL keeps the entry if that user is deleted.
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    # When the party joined the queue (arrival order).
    created_at = models.DateTimeField(default=timezone.now)
    # When they were seated or left; empty while still waiting.
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        # First come, first served: the queue is ordered by arrival time.
        ordering = ["created_at", "id"]
        # Speeds up the main query "this restaurant's WAITING entries in arrival order" (waitlist.plan).
        indexes = [models.Index(fields=["restaurant", "status", "created_at"], name="waitlist_queue")]

    # Readable text such as "Walk-in (3)".
    def __str__(self):
        return f"{self.name} ({self.party_size})"

    # Display name: the customer's name, or "Walk-in" when none was given.
    @property
    def name(self):
        return self.customer_name or "Walk-in"

    # Whole minutes waited so far (or until seated/left, if finished). // is integer division.
    @property
    def waited_minutes(self):
        end = self.finished_at or timezone.now()
        return int((end - self.created_at).total_seconds() // 60)
