"""
Root URL configuration for RestaurantSpy.

Connects Django admin, PWA root endpoints, QR table redirects,
every application module, the versioned `/api/v1/` router, and
custom HTTP error handlers.
"""
from django.contrib import admin
from django.urls import include, path

from core import pwa
from tables.views import qr_redirect

# Root-level system, PWA, authentication, and QR entry routes.
SYSTEM_PATTERNS = [
    path("admin/", admin.site.urls),
    # PWA assets must sit at root so the service worker covers the whole origin.
    path("manifest.webmanifest", pwa.manifest, name="manifest"),
    path("sw.js", pwa.service_worker, name="service_worker"),
    path("accounts/", include("accounts.urls")),
    # Short URL encoded into table QR stickers; requires staff login before redirecting.
    path("t/<uuid:public_id>/", qr_redirect, name="table_qr_redirect"),
]

# Mounted feature modules and the versioned JSON API.
APP_PATTERNS = [
    path("floor/", include("tables.urls")),
    path("inspections/", include("inspections.urls")),
    path("tasks/", include("tasks.urls")),
    path("reservations/", include("reservations.urls")),
    path("notifications/", include("notifications.urls")),
    path("reports/", include("reports.urls")),
    path("cctv/", include("cctv.urls")),
    path("api/v1/", include("config.api_urls")),
    path("", include("core.urls")),
]

urlpatterns = SYSTEM_PATTERNS + APP_PATTERNS

handler403 = "core.views.permission_denied"
handler404 = "core.views.page_not_found"
handler500 = "core.views.server_error"
