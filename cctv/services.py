"""Camera results on the Django side: frame cache, status, and applying confirmed zone changes."""
import math
import time
from pathlib import Path

import cv2
import numpy as np
from django.core.cache import cache
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from core import realtime
from inspections import services as inspection_services
from tables import services as table_services
from tables.models import RestaurantTable, TableStatus

from .analysis import analyze_scene_geometry, classify_table_shape
from .models import Camera, TableZone

FRAME_TTL = 30  # seconds a frame is kept; after that the console shows "no recent frame"
DEMO_VIDEO_TYPES = {".mp4": "video/mp4", ".webm": "video/webm", ".ogv": "video/ogg", ".mov": "video/quicktime"}


def frame_key(camera_id):
    return f"camera-frame-{camera_id}"


def results_key(camera_id):
    return f"camera-results-{camera_id}"


def store_frame(camera, jpeg_bytes, width, height):
    cache.set(frame_key(camera.pk), jpeg_bytes, FRAME_TTL)
    now = timezone.now()
    Camera.objects.filter(pk=camera.pk).update(
        status=Camera.Status.DEMO if camera.is_demo else Camera.Status.ONLINE, last_frame_at=now, last_error="",
        frame_width=width, frame_height=height,
    )
    camera.last_frame_at, camera.frame_width, camera.frame_height = now, width, height


def store_preview(camera, jpeg_bytes, width, height):
    """A preview picture between detections. Only the cached picture changes every time; the camera
    row (status, last frame time) is written at most once a second to keep the database quiet."""
    cache.set(frame_key(camera.pk), jpeg_bytes, FRAME_TTL)
    if cache.add(f"camera-preview-touch-{camera.pk}", 1, 1):
        store_frame(camera, jpeg_bytes, width, height)


def latest_frame(camera):
    return cache.get(frame_key(camera.pk))


def store_results(camera, zone_results, room_capacity=None, detected_tables=None, video_clock=None):
    """zone_results: {zone_id: {"people", "dishes", "confidence", "occupied", "dishes_present"}}
    video_clock: for a demo video file, {"started_at": epoch seconds, "duration": seconds} - when the
    worker's loop started, so the console can play the same file in step with the detections."""
    payload = {
        "at": timezone.now().isoformat(),
        "zones": zone_results,
        "room_capacity": room_capacity,
        "detected_tables": detected_tables,
        "video_clock": video_clock,
    }
    cache.set(results_key(camera.pk), payload, FRAME_TTL)


def note_waiter_visits(camera, zone_results):
    """A person standing at a table that has seated guests is a waiter serving them (seen by the camera)."""
    zone_ids = [int(zone_id) for zone_id, counts in zone_results.items() if counts.get("standing")]
    if not zone_ids:
        return
    for zone in TableZone.objects.filter(camera=camera, pk__in=zone_ids).select_related("table"):
        table_services.mark_served(zone.table)


def latest_results(camera):
    return cache.get(results_key(camera.pk)) or {"at": None, "zones": {}, "room_capacity": None, "detected_tables": None}


def set_detector(camera, name, detects_dishes):
    Camera.objects.filter(pk=camera.pk).update(detector_name=name, detects_dishes=detects_dishes)


def mark_offline(camera, error):
    """The worker lost the stream. Tables are left exactly as they are."""
    Camera.objects.filter(pk=camera.pk).update(status=Camera.Status.OFFLINE, last_error=error[:300])
    realtime.publish("camera.changed", restaurant_id=camera.restaurant_id, topics=["cameras"], everyone=True,
                     data={"camera": camera.pk, "status": Camera.Status.OFFLINE})


def apply_zone_changes(camera, changes):
    """
    Confirmed (temporally smoothed) changes from the worker:
    [{"zone": id, "occupied": bool, "dishes": bool|None, "confidence": float, "auto_mark_clean": bool}]
    Each one becomes a camera inspection that updates the table.
    """
    zones = {z.pk: z for z in TableZone.objects.filter(camera=camera).select_related("table__restaurant")}
    applied = []
    for change in changes:
        zone = zones.get(change["zone"])
        if zone is None or not zone.table.is_active:
            continue
        with transaction.atomic():
            inspection = inspection_services.record_detection(
                zone.table, customers_present=change["occupied"], dishes_present=change.get("dishes"),
                confidence=change.get("confidence"), device_id=camera.name,
                auto_mark_clean=change.get("auto_mark_clean", False),
            )
        applied.append({"table": zone.table.label, "inspection": inspection.reference, "status": inspection.resulting_status})
    realtime.publish("camera.changed", restaurant_id=camera.restaurant_id, topics=["cameras"], everyone=True,
                     data={"camera": camera.pk, "status": camera.live_status})
    return applied


def console_state(camera, tables_by_id):
    """What the Live CCTV page polls once a second: camera status, frame time and per-zone labels."""
    results = latest_results(camera)
    zones = []
    for zone in camera.zones.select_related("table__assigned_waiter"):
        table = tables_by_id.get(zone.table_id)
        detection = results["zones"].get(str(zone.pk)) or results["zones"].get(zone.pk) or {}
        waiter = getattr(table, "assigned_waiter", None)
        waiter_name = (waiter.get_full_name() or waiter.username) if waiter else ""
        capacity = getattr(table, "capacity", zone.table.capacity)
        shape, _ = classify_table_shape(zone.points)
        zones.append({
            "id": zone.pk, "table": zone.table.label, "points": zone.points,
            "shape": shape, "capacity": capacity,
            "waiter_name": waiter_name,
            "status": getattr(table, "status", None), "status_label": getattr(table, "status_label", ""),
            "people": detection.get("people"), "standing": detection.get("standing", 0),
            "dishes": detection.get("dishes"), "confidence": detection.get("confidence"),
        })

    # Only the tables this camera watches (those with a zone on its picture), not the whole restaurant.
    watched_ids = {zone.table_id for zone in camera.zones.all()}
    active_tables = [t for pk, t in tables_by_id.items() if pk in watched_ids and getattr(t, "is_active", True)]
    total_capacity = sum(getattr(t, "capacity", 0) for t in active_tables)
    occupied_seats = sum(getattr(t, "capacity", 0) for t in active_tables if getattr(t, "status", None) == TableStatus.OCCUPIED)
    available_seats = sum(getattr(t, "capacity", 0) for t in active_tables if getattr(t, "status", None) == TableStatus.READY)

    return {
        "camera": camera.pk, "name": camera.name, "status": camera.live_status,
        "status_label": Camera.Status(camera.live_status).label, "is_demo": camera.is_demo,
        "last_frame_at": camera.last_frame_at.isoformat() if camera.last_frame_at else None,
        "has_frame": latest_frame(camera) is not None, "detector": camera.detector_name,
        "detects_dishes": camera.detects_dishes, "last_error": camera.last_error,
        "results_at": results["at"], "zones": zones,
        "total_restaurant_capacity": total_capacity,
        "occupied_seats": occupied_seats,
        "available_seats": available_seats,
        "total_tables_count": len(active_tables),
        "detected_room_capacity": results.get("room_capacity"),
        "detected_tables_count": results.get("detected_tables"),
        "video": demo_video_state(camera, results.get("video_clock")),
        "server_time": time.time(),
    }


def demo_video_path(camera):
    """The video file behind a demo camera, or None (live cameras, or a file that is not on this server)."""
    if camera.source_type != Camera.SourceType.FILE:
        return None
    path = camera.file_path()
    return path if path.is_file() and path.suffix.lower() in DEMO_VIDEO_TYPES else None


def demo_video_state(camera, clock):
    """Lets the console play the demo file itself (smooth, full frame rate) in step with the worker."""
    if not clock or demo_video_path(camera) is None:
        return None
    return {"url": reverse("cctv:video", args=[camera.pk]), "started_at": clock["started_at"], "duration": clock["duration"]}


def _bbox(points):
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def _overlap(a, b):
    """Share of the smaller box covered by the other."""
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    smaller = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return (ix * iy) / smaller if smaller > 0 else 0.0


def _merge_duplicate_tables(tables, threshold=0.5):
    kept = []
    for t in sorted(tables, key=lambda t: -(lambda b: (b[2] - b[0]) * (b[3] - b[1]))(_bbox(t.polygon))):
        if all(_overlap(_bbox(t.polygon), _bbox(k.polygon)) < threshold for k in kept):
            kept.append(t)
    return kept


def _box_distance(point, box):
    dx = max(box[0] - point[0], 0.0, point[0] - box[2])
    dy = max(box[1] - point[1], 0.0, point[1] - box[3])
    return math.hypot(dx, dy)


def _zones_around(found, chairs, width, height):
    """For each table, a rectangle around its top and the chairs at it (each chair belongs to its
    nearest table only), as fractions of the frame."""
    boxes = [list(_bbox(t.polygon)) for t in found]
    grown = [list(b) for b in boxes]
    for chair in chairs:
        cx, cy = (chair.box[0] + chair.box[2]) / 2, (chair.box[1] + chair.box[3]) / 2
        dists = [_box_distance((cx, cy), b) for b in boxes]
        i = min(range(len(boxes)), key=dists.__getitem__)
        b = boxes[i]
        if dists[i] <= 0.5 * max(b[2] - b[0], b[3] - b[1]):
            g = grown[i]
            g[0], g[1] = min(g[0], chair.box[0]), min(g[1], chair.box[1])
            g[2], g[3] = max(g[2], chair.box[2]), max(g[3], chair.box[3])
    fx = lambda v: round(max(0.0, min(1.0, v / width)), 4)
    fy = lambda v: round(max(0.0, min(1.0, v / height)), 4)
    for t, (x1, y1, x2, y2) in zip(found, grown):
        y1 -= 0.15 * (y2 - y1)  # seated guests' heads rise above the chairs behind the table
        t.zone = [[fx(x1), fy(y1)], [fx(x2), fy(y1)], [fx(x2), fy(y2)], [fx(x1), fy(y2)]]


def _match_tables(found, camera, restaurant_tables):
    """Pair each detected table with a restaurant table. Tables that already have a zone keep their
    number (nearest zone wins), so a re-scan never shuffles T1-T6; the rest fill the remaining
    tables back to front, left to right, tables without a zone first."""
    centre = lambda pts: (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
    existing = {zone.table_id: centre(zone.points) for zone in camera.zones.all() if zone.points}
    pairs = sorted(
        (math.dist(centre(t.zone), existing[r.pk]), i, r)
        for i, t in enumerate(found) for r in restaurant_tables if r.pk in existing
    )
    mapping, used_found, used_tables = [], set(), set()
    for dist, i, r in pairs:
        if dist <= 0.2 and i not in used_found and r.pk not in used_tables:
            mapping.append((found[i], r))
            used_found.add(i)
            used_tables.add(r.pk)
    rest = sorted((t for i, t in enumerate(found) if i not in used_found),
                  key=lambda t: (round(centre(t.zone)[1], 1), centre(t.zone)[0]))
    # Tables without a zone first; a table whose old zone matched nothing found is re-zoned last.
    free = sorted((r for r in restaurant_tables if r.pk not in used_tables), key=lambda r: r.pk in existing)
    mapping.extend(zip(rest, free))
    return mapping


def auto_calibrate_zones(camera, frame=None, detector=None):
    """
    Auto-detect tables and nearby chairs using AI segmentation.
    Generates polygon zones and computes seating capacity per table.
    """
    if detector is None:
        from .detectors import available_detector
        detector = available_detector()

    if frame is None:
        frame_bytes = latest_frame(camera)
        if frame_bytes:
            nparr = np.frombuffer(frame_bytes, np.uint8)
            frame = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
        else:
            src = camera.source.strip()
            if camera.source_type == Camera.SourceType.FILE:
                src = str(camera.file_path())
            src = int(src) if camera.source_type == Camera.SourceType.DEVICE else src
            cap = cv2.VideoCapture(src)
            if cap.isOpened():
                ok, frame = cap.read()
                cap.release()
                if not ok:
                    frame = None

    if frame is None:
        raise ValueError("No video frame available to calibrate from.")

    height, width = frame.shape[:2]
    scene = detector.detect_scene(frame, min_confidence=float(camera.min_confidence))
    geom = analyze_scene_geometry(scene.tables, scene.chairs)

    if not geom.tables:
        return {
            "status": "warning",
            "message": "No tables detected in frame.",
            "tables_detected": 0,
            "zones_created": 0,
            "total_capacity": 0,
            "details": [],
        }

    # One zone per real table: a table seen twice (two overlapping masks) counts once.
    found = _merge_duplicate_tables(geom.tables)
    restaurant_tables = list(
        RestaurantTable.objects.filter(restaurant=camera.restaurant, is_active=True).order_by("number")
    )
    if not restaurant_tables:
        raise ValueError("No active restaurant tables exist to map to.")

    # A zone covers the table and its chairs (where guests sit), not just the table top, or seated
    # people fall outside it and the table reads "free".
    _zones_around(found, scene.chairs, width, height)

    mapping = _match_tables(found, camera, restaurant_tables)

    updated_zones = []
    zone_details = []
    with transaction.atomic():
        for t_geom, r_table in mapping:
            camera.zones.filter(table=r_table).delete()
            zone = TableZone.objects.create(camera=camera, table=r_table, points=t_geom.zone)
            # Chairs hidden by guests or other tables are not counted, so a count never lowers the
            # seats a table already has.
            if t_geom.capacity > r_table.capacity:
                r_table.capacity = t_geom.capacity
                r_table.save(update_fields=["capacity"])
            updated_zones.append(zone)
            zone_details.append({
                "table": r_table.label,
                "table_number": r_table.number,
                "shape": t_geom.shape,
                "capacity": r_table.capacity,
                "circularity": t_geom.circularity,
                "points_count": len(t_geom.zone),
            })
    sorted_tables = found

    return {
        "status": "ok",
        "tables_detected": len(sorted_tables),
        "zones_created": len(updated_zones),
        "total_capacity": sum(z["capacity"] for z in zone_details),
        "details": zone_details,
    }
