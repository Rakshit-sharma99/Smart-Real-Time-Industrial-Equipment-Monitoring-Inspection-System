"""Django admin registrations for table reservations and status history."""
# admin.py: makes the booking models visible in Django's built-in admin site (/admin/).
# This is a back-office tool for superusers; restaurant staff use the Floor screen and booking pages instead.

# Django's admin framework: ModelAdmin, TabularInline and the @admin.register decorator.
from django.contrib import admin

# The two models we want to manage in the admin (WaitlistEntry is not registered here).
from .models import Reservation, ReservationHistory


# An "inline" shows related rows inside another model's admin page: here, a reservation's status history
# appears as a table at the bottom of that reservation's edit page.
class HistoryInline(admin.TabularInline):
    """Read-only inline log of status transitions shown on Reservation admin."""

    # The child model shown in the inline (linked to Reservation through its ForeignKey).
    model = ReservationHistory
    # Show 0 empty "add another" rows: history is written by the services, not typed in by hand.
    extra = 0
    # All fields are read-only so the audit trail cannot be edited from the admin.
    readonly_fields = ("from_status", "to_status", "changed_by", "note", "created_at")
    # Hide the delete checkbox: history rows should never be removed.
    can_delete = False


# @admin.register(Reservation) connects the Reservation model to this ModelAdmin class.
@admin.register(Reservation)
class ReservationAdmin(admin.ModelAdmin):
    """Admin configuration for viewing and filtering table bookings."""

    # Columns shown in the admin's list of reservations.
    list_display = ("reference", "customer_name", "party_size", "table", "start_at", "end_at", "status", "source")
    # Filter boxes in the right-hand sidebar.
    list_filter = ("status", "source", "restaurant")
    # Fields searched by the admin search box.
    search_fields = ("reference", "customer_name", "phone")
    # Adds a date drill-down bar (year > month > day) based on the booking's start time.
    date_hierarchy = "start_at"
    # The reference (e.g. RS-0001) is generated in Reservation.save(), so it is shown but not editable.
    readonly_fields = ("reference",)
    # Show the status history inline (defined above) on each reservation's page.
    inlines = [HistoryInline]


# Registers ReservationHistory on its own admin page as well, for searching across all bookings.
@admin.register(ReservationHistory)
class ReservationHistoryAdmin(admin.ModelAdmin):
    """Standalone admin view for inspecting reservation transition records."""

    # Columns shown in the history list.
    list_display = ("reservation", "from_status", "to_status", "changed_by", "created_at")
    # Sidebar filter by the status the booking moved to.
    list_filter = ("to_status",)
    # "reservation__reference" follows the ForeignKey to search by the booking's reference code.
    search_fields = ("reservation__reference", "note")
