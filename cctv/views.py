import json

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from core.permissions import manager_required
from tables import services as table_services
from tables.models import RestaurantTable

from . import services
from .forms import CameraForm
from .models import Camera, TableZone


def restaurant_cameras(request):
    return Camera.objects.filter(restaurant=request.restaurant)


def live_tables_by_id(request):
    return {t.pk: t for t in table_services.with_status(table_services.live_tables(request.restaurant))}


# --- Live console ------------------------------------------------------------------------


@manager_required
def console(request, pk=None):
    cameras = list(restaurant_cameras(request).filter(is_active=True))
    camera = None
    if cameras:
        camera = next((c for c in cameras if str(c.pk) == str(pk)), cameras[0]) if pk else cameras[0]
    context = {"cameras": cameras, "camera": camera, "page_title": "Live CCTV"}
    if camera:
        tables = live_tables_by_id(request)
        context["state"] = services.console_state(camera, tables)
        context["zone_tables"] = [tables.get(z.table_id) for z in camera.zones.all() if z.table_id in tables]
        if request.GET.get("fragment"):
            return render(request, "cctv/_zone_tables.html", context)
    return render(request, "cctv/console.html", context)


@manager_required
def console_state(request, pk):
    camera = get_object_or_404(restaurant_cameras(request), pk=pk)
    return JsonResponse(services.console_state(camera, live_tables_by_id(request)))


@manager_required
def frame(request, pk):
    camera = get_object_or_404(restaurant_cameras(request), pk=pk)
    jpeg = services.latest_frame(camera)
    if jpeg is None:
        raise Http404("No recent frame.")
    response = HttpResponse(jpeg, content_type="image/jpeg")
    response["Cache-Control"] = "no-store"
    return response


@manager_required
def video(request, pk):
    """The demo camera's video file, so the console can play it smoothly (live cameras have none)."""
    camera = get_object_or_404(restaurant_cameras(request), pk=pk)
    path = services.demo_video_path(camera)
    if path is None:
        raise Http404("This camera has no demo video.")
    response = FileResponse(path.open("rb"), content_type=services.DEMO_VIDEO_TYPES[path.suffix.lower()])
    response["Cache-Control"] = "private, max-age=3600"
    return response


# --- Zone editor ------------------------------------------------------------------------------


@manager_required
def zones(request, pk):
    camera = get_object_or_404(restaurant_cameras(request), pk=pk)
    tables = RestaurantTable.objects.filter(restaurant=request.restaurant, is_active=True).order_by("number")
    return render(request, "cctv/zones.html", {
        "camera": camera, "tables": tables, "has_frame": services.latest_frame(camera) is not None,
        "zones_json": json.dumps([{"id": z.pk, "table": z.table_id, "label": z.table.label, "points": z.points}
                                  for z in camera.zones.select_related("table")]),
        "page_title": f"Table zones · {camera.name}",
    })


@manager_required
@require_POST
def save_zones(request, pk):
    """Replace all zones of a camera: JSON body [{"table": id, "points": [[x, y], ...]}, ...]."""
    camera = get_object_or_404(restaurant_cameras(request), pk=pk)
    try:
        payload = json.loads(request.body or "[]")
        assert isinstance(payload, list)
    except (ValueError, AssertionError):
        return JsonResponse({"error": "Send a JSON list of zones.", "details": {}}, status=400)
    try:
        table_ids = [int(item["table"]) for item in payload]
    except (TypeError, KeyError, ValueError):
        return JsonResponse({"error": "Each zone needs a table id.", "details": {}}, status=400)
    if len(set(table_ids)) != len(table_ids):
        return JsonResponse({"error": "A table can only have one zone per camera.", "details": {}}, status=400)
    tables = {t.pk: t for t in RestaurantTable.objects.filter(restaurant=request.restaurant, pk__in=table_ids)}
    if len(tables) != len(table_ids):
        return JsonResponse({"error": "Unknown table in the zones.", "details": {}}, status=400)
    new_zones = []
    for item, table_id in zip(payload, table_ids):
        zone = TableZone(camera=camera, table=tables[table_id], points=item.get("points"))
        try:
            zone.clean()
        except ValidationError as exc:
            return JsonResponse({"error": "Invalid zone.", "details": exc.message_dict}, status=400)
        new_zones.append(zone)
    # Replace in one transaction: if saving fails, the camera keeps its old zones.
    with transaction.atomic():
        camera.zones.all().delete()
        TableZone.objects.bulk_create(new_zones)
    return JsonResponse({"saved": len(new_zones)})


@manager_required
@require_POST
def auto_detect_zones(request, pk):
    """Automatically detect tables, geometry and chairs from the camera frame and generate zones."""
    camera = get_object_or_404(restaurant_cameras(request), pk=pk)
    try:
        summary = services.auto_calibrate_zones(camera)
        return JsonResponse(summary)
    except Exception as exc:
        return JsonResponse({"error": str(exc)}, status=400)


# --- Camera settings ----------------------------------------------------------------------------


@manager_required
def camera_list(request):
    cameras = restaurant_cameras(request).prefetch_related("zones")
    return render(request, "cctv/camera_list.html", {"cameras": cameras, "page_title": "Cameras", "settings_tab": "cameras"})


@manager_required
def camera_edit(request, pk=None):
    camera = get_object_or_404(restaurant_cameras(request), pk=pk) if pk else None
    form = CameraForm(request.POST or None, request.FILES or None, instance=camera, restaurant=request.restaurant)
    if request.method == "POST" and form.is_valid():
        camera = form.save(commit=False)
        camera.restaurant = request.restaurant
        camera.save()
        messages.success(request, f"Camera '{camera.name}' saved. The camera program picks it up within 10 seconds; "
                                  "draw its table zones next so it knows which table is which.")
        return redirect("cctv:zones", pk=camera.pk)
    return render(request, "cctv/camera_form.html", {
        "form": form, "camera": camera, "settings_tab": "cameras",
        "page_title": f"Edit {camera.name}" if camera else "New camera",
    })


@manager_required
@require_POST
def camera_delete(request, pk):
    camera = get_object_or_404(restaurant_cameras(request), pk=pk)
    name = camera.name
    camera.delete()
    messages.success(request, f"Camera '{name}' removed.")
    return redirect("cctv:camera_list")
