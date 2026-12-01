"""Table bookings, availability checks, and door waitlist management."""
# This file marks the "reservations" folder as a Python package, so Django can import it as an app.
# The app is listed in INSTALLED_APPS (config/settings.py). It holds bookings (Reservation), their status
# audit log (ReservationHistory) and the door queue (WaitlistEntry). It has no code of its own.
