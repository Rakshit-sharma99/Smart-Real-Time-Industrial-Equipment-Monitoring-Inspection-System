# Views for notifications:
#   notification_list / menu_fragment            -> HTML pages (full inbox, bell dropdown fragment)
#   open_notification / mark_all_read            -> POST-only actions from buttons in those pages
#   NotificationListApiView / NotificationReadApiView -> JSON API (routed in config/api_urls.py)
# Every query is filtered by recipient=request.user, so a user only ever sees their own notifications.

# Paginator: splits a long list into pages (30 per page in the inbox).
from django.core.paginator import Paginator
# get_object_or_404: fetch a row or return 404 (used so other users' notification ids look non-existent).
# redirect: send the browser to another URL. render: build an HTML response from a template.
from django.shortcuts import get_object_or_404, redirect, render
# require_POST: decorator that rejects any non-POST request with HTTP 405, so changing data cannot be
# triggered by simply visiting a link (and POST forms are protected by Django's CSRF check).
from django.views.decorators.http import require_POST
# Response: DRF's response class; turns a Python dict into JSON.
from rest_framework.response import Response
# APIView: DRF's base class-based view (handles authentication, permissions and JSON parsing).
from rest_framework.views import APIView

# IsRestaurantStaff: DRF permission class, allows any staff role linked to a restaurant.
# staff_required: the same check as a decorator for normal Django function views (core/permissions.py).
from core.permissions import IsRestaurantStaff, staff_required

# services: notifications/services.py (mark_read, unread_count).
from . import services
# Notification: the model being listed.
from .models import Notification


# URL: notifications:list (GET /notifications/), the full inbox page. Any staff role.
@staff_required
def notification_list(request):
    # Only this user's notifications (ordering newest-first comes from Meta.ordering).
    # Paginator(..., 30) = 30 per page; get_page() reads ?page=N and falls back to a valid page
    # if N is missing or out of range, instead of raising an error.
    page_obj = Paginator(Notification.objects.filter(recipient=request.user), 30).get_page(request.GET.get("page"))
    # The unread count shown on the page comes from core/context_processors.py (unread_notifications).
    return render(request, "notifications/list.html", {
        "notifications": page_obj.object_list, "page_obj": page_obj, "page_title": "Notifications",
    })


# URL: notifications:menu (GET /notifications/menu/). Returns only the HTML of the bell dropdown.
# static/js/live.js re-fetches it when a WebSocket event with topic "notifications" arrives.
@staff_required
def menu_fragment(request):
    """The bell dropdown (refreshed live)."""
    inbox = Notification.objects.filter(recipient=request.user)
    return render(request, "notifications/_menu.html", {
        # inbox[:8] becomes SQL LIMIT 8: the 8 newest. The unread count is a separate COUNT query.
        "notifications": inbox[:8], "unread_notifications": inbox.filter(is_read=False).count(),
    })


# URL: notifications:open (POST /notifications/<pk>/open/), triggered by clicking a notification.
# Decorator order: staff_required runs first (login/role check), then require_POST (405 for GET).
@staff_required
@require_POST
def open_notification(request, pk):
    """Mark one notification as read and go to the page it points at."""
    # recipient=request.user: a user cannot open someone else's notification; they get 404 instead.
    notification = get_object_or_404(Notification, pk=pk, recipient=request.user)
    services.mark_read(request.user, ids=[notification.pk])
    link = notification.link
    # Only follow links that are paths on this site (start with "/"); a full URL such as
    # "https://other-site" is refused and the user goes to the inbox instead.
    return redirect(link if link.startswith("/") else "notifications:list")


# URL: notifications:mark_all_read (POST /notifications/read-all/), the "Mark all as read" button.
@staff_required
@require_POST
def mark_all_read(request):
    services.mark_read(request.user)
    # The bell menu's form sends a hidden "next" field (the current page) so the user stays where they were.
    next_url = request.POST.get("next", "")
    # Same rule as above: only redirect to a path on this site, otherwise go to the inbox.
    return redirect(next_url if next_url.startswith("/") else "notifications:list")


# JSON API: GET /api/v1/notifications/ (routed in config/api_urls.py).
class NotificationListApiView(APIView):
    """GET /api/v1/notifications/ - unread count and the latest 20 notifications."""

    # DRF checks this before calling get(); anyone who fails it gets a 403 response.
    # (IsRestaurantStaff reads request.restaurant, which DRF's Request passes through from Django's request.)
    permission_classes = [IsRestaurantStaff]

    # Handles GET. Returns {"unread": <int>, "results": [ ...latest 20... ]} as JSON.
    def get(self, request):
        inbox = Notification.objects.filter(recipient=request.user)
        return Response({
            "unread": inbox.filter(is_read=False).count(),
            # Build plain dicts by hand (no serializer class). created_at is converted to an ISO 8601 string.
            "results": [
                {"id": n.pk, "kind": n.kind, "title": n.title, "message": n.message, "link": n.link,
                 "is_read": n.is_read, "created_at": n.created_at.isoformat()}
                for n in inbox[:20]
            ],
        })


# JSON API: POST /api/v1/notifications/read/ (routed in config/api_urls.py).
# With DRF's SessionAuthentication (set in settings), a logged-in POST must also send a CSRF token.
class NotificationReadApiView(APIView):
    """POST /api/v1/notifications/read/  {"ids": [1, 2]}  (no ids = mark all as read)."""

    permission_classes = [IsRestaurantStaff]

    # Handles POST. Returns {"marked_read": <how many changed>, "unread": <new unread count>}.
    def post(self, request):
        # request.data is DRF's parsed request body (e.g. JSON).
        ids = request.data.get("ids")
        # Input validation: if "ids" is given it must be a list of integers; otherwise reply 400 Bad Request.
        if ids is not None and not (isinstance(ids, list) and all(isinstance(i, int) for i in ids)):
            return Response({"error": "ids must be a list of numbers.", "details": {}}, status=400)
        # ids=None marks all; mark_read always limits the update to this user's own notifications.
        changed = services.mark_read(request.user, ids=ids)
        return Response({"marked_read": changed, "unread": services.unread_count(request.user)})
