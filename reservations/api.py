"""JSON API for bookings (mounted under /api/v1/, see config/api_urls.py)."""
# api.py: two Django REST Framework (DRF) endpoints for bookings, for programs or JavaScript instead of HTML:
#   GET  /api/v1/reservations/availability/  -> AvailabilityView (which tables are free?)
#   POST /api/v1/reservations/               -> ReservationCreateView (make a booking)
# They reuse the same services.py functions as the web pages, so the rules are identical.
# Login is by session (DEFAULT_AUTHENTICATION_CLASSES in settings); errors are shaped by core/api.py.

# Services raise Django's ValidationError; we turn it into a 400 JSON response.
from django.core.exceptions import ValidationError
# get_object_or_404 raises Http404, which DRF turns into a 404 JSON response.
from django.shortcuts import get_object_or_404
# timezone.localtime() converts stored UTC times to local time for the response.
from django.utils import timezone
# serializers: validate input like forms do; status: named HTTP codes (HTTP_201_CREATED, HTTP_409_CONFLICT...).
from rest_framework import serializers, status
# Response: DRF's response object, rendered as JSON (JSONRenderer in settings).
from rest_framework.response import Response
# APIView: DRF's class-based view; methods get(), post() handle the HTTP verbs.
from rest_framework.views import APIView

# DRF permission class: only managers and receptionists linked to a restaurant (else 403).
from core.permissions import IsBookingStaff
# Sections and tables, looked up by id/number within the user's restaurant.
from tables.models import RestaurantSection, RestaurantTable

# The booking business logic shared with the web views.
from . import services


# A Serializer here works like a Form for query parameters: it checks types and ranges.
class AvailabilityQuerySerializer(serializers.Serializer):
    """Query parameters accepted by the table availability endpoint."""

    # Required: the desired start time (ISO format, e.g. 2026-11-05T19:30).
    start_at = serializers.DateTimeField()
    # Required: number of guests, 1-30.
    guests = serializers.IntegerField(min_value=1, max_value=30)
    # Optional stay length in minutes (restaurant default if missing).
    duration = serializers.IntegerField(min_value=15, max_value=360, required=False)
    # Optional section id to search in.
    section = serializers.IntegerField(required=False)


# Read-only endpoint listing the free tables for a time and party size.
class AvailabilityView(APIView):
    """GET /api/v1/reservations/availability/?start_at=2026-11-05T19:30&guests=4[&duration=90&section=2]"""

    # DRF runs this permission check before get(); a waiter or anonymous user is refused.
    permission_classes = [IsBookingStaff]

    # Handles GET requests. Returns JSON with the slot and the list of suitable tables.
    def get(self, request):
        # Validate the URL query string (?start_at=...&guests=...).
        query = AvailabilityQuerySerializer(data=request.query_params)
        # raise_exception=True: invalid input stops here with a 400 response listing the errors.
        query.is_valid(raise_exception=True)
        data = query.validated_data
        section = None
        if data.get("section"):
            # Restaurant scoping: the section must belong to the user's restaurant, else 404.
            # request.restaurant was set by core/middleware.py (DRF's request passes it through).
            section = get_object_or_404(RestaurantSection, pk=data["section"], restaurant=request.restaurant)
        end = services.end_for(request.restaurant, data["start_at"], data.get("duration"))
        # Same search as the booking desk: active, unblocked, big enough, no overlapping booking.
        tables = services.available_tables(request.restaurant, start=data["start_at"], end=end,
                                           party_size=data["guests"], section=section)
        # Build the JSON body; isoformat() writes datetimes as standard text.
        return Response({
            "start_at": data["start_at"].isoformat(),
            "end_at": end.isoformat(),
            "tables": [{"table": t.label, "number": t.number, "capacity": t.capacity, "section": t.section.name,
                        "status_now": t.status} for t in tables],
        })


# Validates the JSON body of a booking request.
class ReservationCreateSerializer(serializers.Serializer):
    """Payload fields validated when creating a booking via the API."""

    # The table's number in the restaurant (not its database id).
    table = serializers.IntegerField(help_text="Table number, e.g. 12")
    customer_name = serializers.CharField(max_length=100)
    # Required here; services.create_reservation also requires it for bookings.
    phone = serializers.CharField(max_length=20)
    party_size = serializers.IntegerField(min_value=1, max_value=30)
    start_at = serializers.DateTimeField()
    # Optional length of the stay in minutes.
    duration_minutes = serializers.IntegerField(min_value=15, max_value=360, required=False)
    # Optional notes; default="" so data["remarks"] always exists.
    remarks = serializers.CharField(required=False, allow_blank=True, default="")


# Endpoint that creates a booking. Answers 201 Created, 400 (invalid), 403 (wrong role), 404 (unknown table),
# 409 (double booking) or 429 (too many requests).
class ReservationCreateView(APIView):
    """POST /api/v1/reservations/ - book a table. Rate limited; conflicts are refused with 409."""

    # Only managers and receptionists.
    permission_classes = [IsBookingStaff]
    # Rate limit: ScopedRateThrottle (settings REST_FRAMEWORK) looks up the "reservations" rate, 30/min.
    throttle_scope = "reservations"

    # Handles POST requests.
    def post(self, request):
        serializer = ReservationCreateSerializer(data=request.data)
        # Invalid body -> 400 response with the field errors.
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        # Find the table by its number, only inside the user's restaurant (404 otherwise).
        table = get_object_or_404(RestaurantTable, restaurant=request.restaurant, number=data["table"])
        try:
            # Same service as the "+ Booking" form: role check, validation, locked overlap check, save.
            reservation = services.create_reservation(
                restaurant=request.restaurant, table=table, customer_name=data["customer_name"], phone=data["phone"],
                party_size=data["party_size"], start_at=data["start_at"], duration_minutes=data.get("duration_minutes"),
                remarks=data["remarks"], created_by=request.user,
            )
        # Double booking -> 409 Conflict. This must come before "except ValidationError" because
        # BookingConflict is a subclass of ValidationError (the first matching except wins).
        except services.BookingConflict as exc:
            return Response({"error": "The table is already booked for that time.", "details": exc.message_dict},
                            status=status.HTTP_409_CONFLICT)
        # Any other rule broken -> 400. A ValidationError built from a dict has "error_dict" (per-field
        # messages); one built from a plain message does not, so we wrap its messages as non_field_errors.
        except ValidationError as exc:
            details = exc.message_dict if hasattr(exc, "error_dict") else {"non_field_errors": exc.messages}
            return Response({"error": "Booking refused.", "details": details}, status=status.HTTP_400_BAD_REQUEST)
        # Success: 201 Created with the new booking's reference and times in local time.
        return Response({
            "reference": reservation.reference, "table": table.label, "status": reservation.status,
            "start_at": timezone.localtime(reservation.start_at).isoformat(),
            "end_at": timezone.localtime(reservation.end_at).isoformat(),
        }, status=status.HTTP_201_CREATED)
