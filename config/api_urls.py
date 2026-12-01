"""
Router for all JSON API endpoints mounted under `/api/v1/`.

Endpoints are wrapped with `@login_not_required` so Django REST Framework
handles unauthenticated requests with JSON 401/403 responses instead of
LoginRequiredMiddleware redirecting to HTML login. Each view enforces its
own authentication (session + CSRF for browsers, or detection token for
camera workers).
"""
from django.contrib.auth.decorators import login_not_required
from django.urls import path

from cctv import api as cctv_api
from inspections import api as inspections_api
from notifications import views as notification_views
from reservations import api as reservations_api
from tables import api as tables_api

app_name = "api"


def api_view(view_class):
    """Wrap a DRF class-based view so LoginRequiredMiddleware skips HTML redirects."""
    return login_not_required(view_class.as_view())


_API_ROUTES = (
    ("detections/", inspections_api.DetectionView, "detections"),
    ("cameras/<int:pk>/frame/", cctv_api.CameraFrameView, "camera_frame"),
    ("cameras/<int:pk>/preview/", cctv_api.CameraPreviewView, "camera_preview"),
    ("cameras/<int:pk>/status/", cctv_api.CameraStatusView, "camera_status"),
    ("floor/", tables_api.FloorApiView, "floor"),
    ("tables/lookup/", inspections_api.TableLookupView, "table_lookup"),
    ("reservations/", reservations_api.ReservationCreateView, "reservations"),
    ("reservations/availability/", reservations_api.AvailabilityView, "availability"),
    ("notifications/", notification_views.NotificationListApiView, "notifications"),
    ("notifications/read/", notification_views.NotificationReadApiView, "notifications_read"),
)

urlpatterns = [
    path(route, api_view(view_cls), name=name)
    for route, view_cls, name in _API_ROUTES
]
