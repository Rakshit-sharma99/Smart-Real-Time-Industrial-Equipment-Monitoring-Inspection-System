"""URL routes for reservation listings, the booking desk, and the door waitlist."""
# urls.py: maps web addresses to the view functions in views.py. config/urls.py includes this file under
# the "reservations/" prefix, so e.g. "book/" here becomes /reservations/book/.
# (The JSON API for bookings is routed separately in config/api_urls.py, see api.py.)

# path() builds one URL pattern: (url string, view function, name used by reverse() and {% url %}).
from django.urls import path

# The view functions that the patterns point to.
from . import views

# Namespace: templates and code use "reservations:<name>", e.g. {% url 'reservations:book' %}.
app_name = "reservations"

# Booking desk: the Floor screen plus the "+ Booking" and "+ Walk-in" drawer forms (both POST-only).
_DESK_PATTERNS = [
    # /reservations/desk/ - the Floor screen for managers and receptionists.
    path("desk/", views.desk, name="desk"),
    # /reservations/book/ - the "+ Booking" drawer form posts here.
    path("book/", views.book, name="book"),
    # /reservations/walk-in/ - the "+ Walk-in" drawer form posts here.
    path("walk-in/", views.walk_in, name="walk_in"),
]

# Door waitlist (queue) actions. <int:pk> captures the WaitlistEntry id from the URL and passes it as `pk`.
_WAITLIST_PATTERNS = [
    # "Add to queue" form in the drawer.
    path("queue/add/", views.waitlist_add, name="waitlist_add"),
    # The "Seat at T5" button next to a waiting party.
    path("queue/<int:pk>/seat/", views.waitlist_seat, name="waitlist_seat"),
    # The "Left" button next to a waiting party.
    path("queue/<int:pk>/left/", views.waitlist_left, name="waitlist_left"),
]

# Booking list and detail pages.
_BOOKING_PATTERNS = [
    # /reservations/ - the "All bookings" list page.
    path("", views.reservation_list, name="list"),
    # /reservations/live/ - just the table part of the list, re-fetched by JavaScript for live updates.
    path("live/", views.reservation_list_fragment, name="list_fragment"),
    # /reservations/5/ - one booking with its history and status buttons.
    path("<int:pk>/", views.reservation_detail, name="detail"),
    # /reservations/5/status/ - the status buttons (Seat, Left, Cancel, No show...) post here.
    path("<int:pk>/status/", views.change_status, name="change_status"),
]

# The final list Django uses. The lists are unpacked with * and combined: first the list and live
# patterns ([:2] = first two items), then desk and queue, then the <int:pk> patterns ([2:] = the rest).
urlpatterns = [
    *_BOOKING_PATTERNS[:2],
    *_DESK_PATTERNS,
    *_WAITLIST_PATTERNS,
    *_BOOKING_PATTERNS[2:],
]
