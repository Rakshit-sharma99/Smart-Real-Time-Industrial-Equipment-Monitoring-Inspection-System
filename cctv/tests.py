"""CCTV: zone matching, temporal smoothing, worker API, console pages and permissions."""
import base64
import io
import json

import numpy
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from core.testutils import make_manager, make_receptionist, make_restaurant, make_table, make_waiter
from inspections.models import TableInspection
from tables import services as table_services
from tables.models import RestaurantTable, TableStatus

from . import services
from .analysis import (
    CIRCULAR,
    RECTANGULAR,
    ZoneTracker,
    analyze_scene_geometry,
    assign_to_zones,
    classify_table_shape,
    expand_polygon,
    map_chairs_to_tables,
    point_in_polygon,
    polygon_area,
    polygon_perimeter,
)
from .detectors import (
    CHAIR,
    DISHES,
    PERSON,
    TABLE,
    Detection,
    HogPersonDetector,
    SceneDetections,
    available_detector,
    box_to_polygon,
    simplify_polygon,
)
from .models import Camera, TableZone

SQUARE = [[0.1, 0.1], [0.5, 0.1], [0.5, 0.5], [0.1, 0.5]]  # normalised zone covering the top-left quarter


def jpeg_base64(width=64, height=48):
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (40, 40, 40)).save(buffer, format="JPEG")
    return base64.b64encode(buffer.getvalue()).decode()


class AnalysisTests(TestCase):
    def test_point_in_polygon(self):
        polygon = [(0, 0), (10, 0), (10, 10), (0, 10)]
        self.assertTrue(point_in_polygon((5, 5), polygon))
        self.assertFalse(point_in_polygon((15, 5), polygon))

    def test_detections_are_assigned_to_the_zone_they_fall_in(self):
        zones = [(1, SQUARE), (2, [[0.6, 0.6], [0.9, 0.6], [0.9, 0.9], [0.6, 0.9]])]
        detections = [
            Detection("person", (20, 18, 60, 90), 0.9),      # seated; anchor (40, 72) in a 200x200 frame -> zone 1
            Detection("dishes", (140, 140, 160, 160), 0.8),  # centre (150, 150) -> zone 2
            Detection("person", (100, 180, 120, 199), 0.7),  # outside every zone
        ]
        result = assign_to_zones(detections, zones, 200, 200)
        self.assertEqual(result[1], {"people": 1, "standing": 0, "dishes": 0, "confidence": 0.9})
        self.assertEqual(result[2], {"people": 0, "standing": 0, "dishes": 1, "confidence": 0.8})

    def test_tracker_needs_consecutive_agreement(self):
        tracker = ZoneTracker(required=3)
        self.assertIsNone(tracker.observe(True, None))
        self.assertIsNone(tracker.observe(True, None))
        self.assertEqual(tracker.observe(True, None), {"occupied": True, "dishes": None})
        # One frame without the person (someone walked past the camera) changes nothing.
        self.assertIsNone(tracker.observe(False, None))
        self.assertIsNone(tracker.observe(True, None))
        # The streak restarted, so another two empty frames are not enough either.
        self.assertIsNone(tracker.observe(False, None))
        self.assertIsNone(tracker.observe(False, None))
        self.assertEqual(tracker.observe(False, None), {"occupied": False, "dishes": None})

    def test_reset_keeps_published_state(self):
        tracker = ZoneTracker(required=2)
        tracker.observe(True, None)
        tracker.observe(True, None)
        tracker.observe(False, None)
        tracker.reset()
        self.assertEqual(tracker.published, {"occupied": True, "dishes": None})
        self.assertIsNone(tracker.observe(False, None))  # needs the full streak again

    def test_hog_detector_runs_on_a_real_frame_and_cannot_see_dishes(self):
        detector = HogPersonDetector()
        frame = numpy.zeros((240, 320, 3), dtype=numpy.uint8)
        self.assertEqual(detector.detect(frame), [])  # an empty grey frame has no people
        self.assertFalse(detector.dishes_supported)
        self.assertFalse(available_detector(prefer_yolo=False).dishes_supported)

    def test_detection_polygon_and_scene_structure(self):
        poly = box_to_polygon((10, 20, 100, 80))
        self.assertEqual(len(poly), 4)
        self.assertEqual(poly[0], (10.0, 20.0))

        table_det = Detection(TABLE, (10, 20, 100, 80), 0.95, polygon=poly)
        chair_det = Detection(CHAIR, (5, 10, 25, 40), 0.85)
        person_det = Detection(PERSON, (30, 40, 60, 90), 0.9)
        dishes_det = Detection(DISHES, (40, 45, 55, 60), 0.88)

        scene = SceneDetections(
            tables=[table_det],
            chairs=[chair_det],
            people=[person_det],
            dishes=[dishes_det],
        )
        self.assertEqual(len(scene.tables), 1)
        self.assertEqual(len(scene.chairs), 1)
        self.assertEqual(len(scene.all_occupancy_detections), 2)
        self.assertEqual(table_det.polygon, poly)

        # Simplify polygon
        noisy_pts = [(0, 0), (5, 0.1), (10, 0), (10, 10), (0, 10)]
        simplified = simplify_polygon(noisy_pts)
        self.assertIsNotNone(simplified)
        self.assertLessEqual(len(simplified), len(noisy_pts))

    def test_hog_detector_detect_scene(self):
        detector = HogPersonDetector()
        frame = numpy.zeros((240, 320, 3), dtype=numpy.uint8)
        scene = detector.detect_scene(frame)
        self.assertIsInstance(scene, SceneDetections)
        self.assertEqual(len(scene.people), 0)
        self.assertEqual(len(scene.tables), 0)

    def test_classify_table_shape(self):
        import math
        # 16-point circle around (50, 50)
        circle_poly = [
            (50 + 20 * math.cos(2 * math.pi * i / 16), 50 + 20 * math.sin(2 * math.pi * i / 16))
            for i in range(16)
        ]
        shape_circ, circ_val = classify_table_shape(circle_poly)
        self.assertEqual(shape_circ, CIRCULAR)
        self.assertGreater(circ_val, 0.85)

        # Rectangular table (100 x 40)
        rect_poly = [(0, 0), (100, 0), (100, 40), (0, 40)]
        shape_rect, rect_val = classify_table_shape(rect_poly)
        self.assertEqual(shape_rect, RECTANGULAR)
        self.assertLess(rect_val, 0.82)

    def test_chair_mapping_and_scene_geometry(self):
        # Table 1: at (50, 50) box [20, 20, 80, 80]
        t1 = Detection(TABLE, (20, 20, 80, 80), 0.9, polygon=[(20, 20), (80, 20), (80, 80), (20, 80)])
        # Table 2: at (250, 50) box [220, 20, 280, 80]
        t2 = Detection(TABLE, (220, 20, 280, 80), 0.9, polygon=[(220, 20), (280, 20), (280, 80), (220, 80)])

        # 4 chairs around Table 1
        chairs_t1 = [
            Detection(CHAIR, (50, 10, 60, 20), 0.8),  # top
            Detection(CHAIR, (50, 80, 60, 90), 0.8),  # bottom
            Detection(CHAIR, (10, 50, 20, 60), 0.8),  # left
            Detection(CHAIR, (80, 50, 90, 60), 0.8),  # right
        ]
        # 2 chairs around Table 2
        chairs_t2 = [
            Detection(CHAIR, (250, 10, 260, 20), 0.8),
            Detection(CHAIR, (250, 80, 260, 90), 0.8),
        ]
        all_chairs = chairs_t1 + chairs_t2

        mapping = map_chairs_to_tables([t1, t2], all_chairs)
        self.assertEqual(mapping[0], 4)
        self.assertEqual(mapping[1], 2)

        geom = analyze_scene_geometry([t1, t2], all_chairs)
        self.assertEqual(geom.total_tables, 2)
        self.assertEqual(geom.total_capacity, 6)
        self.assertEqual(geom.tables[0].capacity, 4)
        self.assertEqual(geom.tables[1].capacity, 2)
        self.assertEqual(geom.tables[0].shape, RECTANGULAR)


class CameraCase(TestCase):

    def strict_camera(self):
        """Turn off "Cameras may mark a table free": only a person can make a table Ready."""
        from tables.models import Restaurant
        Restaurant.objects.filter(pk=self.table.restaurant_id).update(camera_marks_free=False)
        self.table.restaurant.camera_marks_free = False
    @classmethod
    def setUpTestData(cls):
        cls.restaurant = make_restaurant()
        cls.other_restaurant = make_restaurant("Other", "other")
        cls.manager = make_manager(cls.restaurant)
        cls.waiter = make_waiter(cls.restaurant)
        cls.receptionist = make_receptionist(cls.restaurant)
        cls.outsider = make_manager(cls.other_restaurant, "other_manager")
        cls.table = make_table(cls.restaurant, 12, capacity=4)
        cls.camera = Camera.objects.create(restaurant=cls.restaurant, name="Hall cam", source_type="RTSP",
                                           source="rtsp://admin:secret@10.0.0.5:554/stream1")
        cls.zone = TableZone.objects.create(camera=cls.camera, table=cls.table, points=SQUARE)

    def setUp(self):
        cache.clear()

    def status(self):
        return table_services.status_of(RestaurantTable.objects.get(pk=self.table.pk))


class CameraModelTests(CameraCase):
    def test_credentials_are_masked(self):
        self.assertEqual(self.camera.masked_source, "rtsp://•••@10.0.0.5:554/stream1")
        self.assertNotIn("secret", self.camera.masked_source)

    def test_status_depends_on_recent_frames(self):
        self.assertEqual(self.camera.live_status, Camera.Status.UNKNOWN)
        Camera.objects.filter(pk=self.camera.pk).update(last_error="timeout")
        self.camera.refresh_from_db()
        self.assertEqual(self.camera.live_status, Camera.Status.OFFLINE)

    def test_zone_validation(self):
        bad = TableZone(camera=self.camera, table=self.table, points=[[0, 0], [2, 0], [1, 1]])
        with self.assertRaises(Exception):
            bad.clean()


@override_settings(DETECTION_API_TOKEN="cam-token")
class WorkerApiTests(CameraCase):
    def frame_payload(self, changes=(), zones=None):
        return {
            "frame_jpeg": jpeg_base64(), "width": 64, "height": 48, "detector": "OpenCV HOG people detector",
            "detects_dishes": False, "changes": list(changes),
            "zones": zones or {str(self.zone.pk): {"people": 1, "dishes": 0, "confidence": 0.8, "occupied": True, "dishes_present": None}},
        }

    def post(self, path, payload, token="cam-token"):
        headers = {"HTTP_AUTHORIZATION": f"Token {token}"} if token else {}
        return self.client.post(path, json.dumps(payload), content_type="application/json", **headers)

    def test_frame_requires_token(self):
        url = f"/api/v1/cameras/{self.camera.pk}/frame/"
        self.assertEqual(self.post(url, self.frame_payload(), token=None).status_code, 401)
        self.assertEqual(self.post(url, self.frame_payload(), token="wrong").status_code, 401)

    def test_frame_is_stored_and_served_to_managers_only(self):
        response = self.post(f"/api/v1/cameras/{self.camera.pk}/frame/", self.frame_payload())
        self.assertEqual(response.status_code, 201)
        self.camera.refresh_from_db()
        self.assertEqual(self.camera.live_status, Camera.Status.ONLINE)
        self.assertEqual(self.camera.detector_name, "OpenCV HOG people detector")
        frame_url = reverse("cctv:frame", args=[self.camera.pk])
        self.client.force_login(self.manager)
        frame = self.client.get(frame_url)
        self.assertEqual(frame.status_code, 200)
        self.assertEqual(frame["Content-Type"], "image/jpeg")
        for user in (self.waiter, self.receptionist):
            self.client.force_login(user)
            self.assertEqual(self.client.get(frame_url).status_code, 403)
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(frame_url).status_code, 404)

    def test_non_jpeg_frame_rejected(self):
        payload = self.frame_payload()
        payload["frame_jpeg"] = base64.b64encode(b"not an image").decode()
        self.assertEqual(self.post(f"/api/v1/cameras/{self.camera.pk}/frame/", payload).status_code, 400)

    def test_confirmed_changes_update_the_table_through_a_camera_check(self):
        self.strict_camera()  # restaurant setting off: a person confirms Ready
        changes = [{"zone": self.zone.pk, "occupied": True, "dishes": None, "confidence": 0.8}]
        response = self.post(f"/api/v1/cameras/{self.camera.pk}/frame/", self.frame_payload(changes))
        self.assertEqual(response.json()["applied"][0]["status"], TableStatus.OCCUPIED)
        self.assertEqual(self.status(), TableStatus.OCCUPIED)
        inspection = TableInspection.objects.get()
        self.assertEqual((inspection.source, inspection.device_id, inspection.dishes_checked), ("CAMERA", "Hall cam", False))
        # People gone, dishes unknown (no detector for dishes): assume they left dishes, never Ready.
        self.post(f"/api/v1/cameras/{self.camera.pk}/frame/", self.frame_payload([{"zone": self.zone.pk, "occupied": False, "dishes": None}]))
        self.assertEqual(self.status(), TableStatus.VACANT_NEEDS_CLEARING)
        # With a dish-capable detector: dishes seen -> needs clearing; dishes gone -> cleaning required, never Ready.
        self.post(f"/api/v1/cameras/{self.camera.pk}/frame/", self.frame_payload([{"zone": self.zone.pk, "occupied": False, "dishes": True}]))
        self.assertEqual(self.status(), TableStatus.VACANT_NEEDS_CLEARING)
        self.post(f"/api/v1/cameras/{self.camera.pk}/frame/", self.frame_payload([{"zone": self.zone.pk, "occupied": False, "dishes": False}]))
        self.assertEqual(self.status(), TableStatus.CLEANING_REQUIRED)

    def test_camera_cannot_mark_a_table_ready(self):
        self.strict_camera()  # restaurant setting off: a person confirms Ready
        # Even if a worker still sends the old auto_mark_clean flag, a person has to confirm Ready.
        self.post(f"/api/v1/cameras/{self.camera.pk}/frame/", self.frame_payload([{"zone": self.zone.pk, "occupied": True, "dishes": True}]))
        self.assertEqual(self.status(), TableStatus.OCCUPIED)
        self.post(f"/api/v1/cameras/{self.camera.pk}/frame/", self.frame_payload([{"zone": self.zone.pk, "occupied": False, "dishes": False, "auto_mark_clean": True}]))
        self.assertEqual(self.status(), TableStatus.CLEANING_REQUIRED)

    def test_console_state_includes_waiter_and_capacity(self):
        self.table.assigned_waiter = self.waiter
        self.table.save()
        state = services.console_state(self.camera, {self.table.pk: self.table})
        self.assertEqual(len(state["zones"]), 1)
        z = state["zones"][0]
        self.assertEqual(z["waiter_name"], self.waiter.username)
        self.assertEqual(z["capacity"], self.table.capacity)

    def test_camera_offline_never_changes_tables(self):
        self.post(f"/api/v1/cameras/{self.camera.pk}/frame/", self.frame_payload([{"zone": self.zone.pk, "occupied": True, "dishes": None}]))
        response = self.post(f"/api/v1/cameras/{self.camera.pk}/status/", {"status": "OFFLINE", "error": "connection refused"})
        self.assertEqual(response.status_code, 200)
        self.camera.refresh_from_db()
        self.assertEqual(self.camera.status, Camera.Status.OFFLINE)
        self.assertEqual(self.status(), TableStatus.OCCUPIED)  # still occupied: no guessing while blind
        self.assertEqual(TableInspection.objects.count(), 1)

    def test_other_restaurants_zone_is_ignored(self):
        other_table = make_table(self.other_restaurant, 1)
        other_zone = TableZone.objects.create(
            camera=Camera.objects.create(restaurant=self.other_restaurant, name="X", source_type="DEVICE", source="0"),
            table=other_table, points=SQUARE,
        )
        response = self.post(f"/api/v1/cameras/{self.camera.pk}/frame/",
                             self.frame_payload([{"zone": other_zone.pk, "occupied": True, "dishes": None}]))
        self.assertEqual(response.json()["applied"], [])

    def test_frame_with_capacity_and_tables_count(self):
        payload = self.frame_payload()
        payload["room_capacity"] = 24
        payload["detected_tables_count"] = 6
        response = self.post(f"/api/v1/cameras/{self.camera.pk}/frame/", payload)
        self.assertEqual(response.status_code, 201)
        res = services.latest_results(self.camera)
        self.assertEqual(res["room_capacity"], 24)
        self.assertEqual(res["detected_tables"], 6)

    def test_preview_updates_the_picture_without_touching_tables(self):
        url = f"/api/v1/cameras/{self.camera.pk}/preview/"
        payload = {"frame_jpeg": jpeg_base64(), "width": 64, "height": 48}
        self.assertEqual(self.post(url, payload, token=None).status_code, 401)
        self.assertEqual(self.post(url, payload).status_code, 201)
        self.assertIsNotNone(services.latest_frame(self.camera))
        self.camera.refresh_from_db()
        self.assertEqual(self.camera.live_status, Camera.Status.ONLINE)
        self.assertEqual(TableInspection.objects.count(), 0)
        payload["frame_jpeg"] = base64.b64encode(b"not an image").decode()
        self.assertEqual(self.post(url, payload).status_code, 400)


@override_settings(DETECTION_API_TOKEN="cam-token")
class DemoVideoAndAlertTests(CameraCase):
    def post_change(self, occupied, dishes, **extra):
        payload = {"frame_jpeg": jpeg_base64(), "width": 64, "height": 48, "detector": "YOLO", "detects_dishes": True,
                   "changes": [{"zone": self.zone.pk, "occupied": occupied, "dishes": dishes, "confidence": 0.8}], **extra}
        return self.client.post(f"/api/v1/cameras/{self.camera.pk}/frame/", json.dumps(payload),
                                content_type="application/json", HTTP_AUTHORIZATION="Token cam-token")

    def test_dirty_table_alerts_the_waiter_once_and_camera_checks_do_not_ping_managers(self):
        from notifications.models import Notification

        RestaurantTable.objects.filter(pk=self.table.pk).update(assigned_waiter=self.waiter)
        self.post_change(True, True)
        for _ in range(3):  # the camera keeps confirming the same mess
            self.post_change(False, True)
        self.assertEqual(Notification.objects.filter(recipient=self.waiter, title__endswith="needs clearing").count(), 1)
        # Managers hear once that the table needs cleaning, but not about every camera check.
        manager_titles = list(Notification.objects.filter(recipient=self.manager).values_list("title", flat=True))
        self.assertEqual(manager_titles, ["Table 12 needs cleaning"])

    def test_demo_file_is_played_by_the_console_in_step_with_the_worker(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as folder:
            clip = Path(folder) / "demo.mp4"
            clip.write_bytes(b"\x00\x00\x00\x18ftypmp42")
            Camera.objects.filter(pk=self.camera.pk).update(source_type=Camera.SourceType.FILE, source=str(clip))
            self.post_change(False, None, video_started_at=1000.0, video_duration=10.0)
            self.client.force_login(self.manager)
            state = self.client.get(reverse("cctv:state", args=[self.camera.pk])).json()
            self.assertEqual(state["video"]["started_at"], 1000.0)
            self.assertEqual(state["video"]["duration"], 10.0)
            response = self.client.get(state["video"]["url"])
            self.assertEqual(response["Content-Type"], "video/mp4")
            self.assertEqual(b"".join(response.streaming_content)[4:8], b"ftyp")
            response.close()
            self.client.force_login(self.waiter)
            self.assertEqual(self.client.get(state["video"]["url"]).status_code, 403)

    def test_live_cameras_have_no_video(self):
        self.post_change(False, None)
        self.client.force_login(self.manager)
        self.assertIsNone(self.client.get(reverse("cctv:state", args=[self.camera.pk])).json()["video"])
        self.assertEqual(self.client.get(reverse("cctv:video", args=[self.camera.pk])).status_code, 404)


class RepeatAlertTests(CameraCase):
    def test_a_table_flipping_back_and_forth_alerts_once_until_read(self):
        from notifications import services as notifications
        from notifications.models import Notification

        kwargs = dict(restaurant=self.restaurant, kind=Notification.Kind.CLEANING_NEEDED, title="T12 needs cleaning")
        for _ in range(3):
            notifications.notify([self.manager], **kwargs)
        self.assertEqual(Notification.objects.filter(recipient=self.manager).count(), 1)
        notifications.mark_read(self.manager)
        notifications.notify([self.manager], **kwargs)  # read it, then it happens again: a new alert
        self.assertEqual(Notification.objects.filter(recipient=self.manager).count(), 2)
        # Other kinds (a manager's reminder, a task) are never held back.
        for _ in range(2):
            notifications.notify([self.waiter], restaurant=self.restaurant, kind=Notification.Kind.TASK_ASSIGNED,
                                 title="Reminder: T12")
        self.assertEqual(Notification.objects.filter(recipient=self.waiter).count(), 2)


class DetectionRulesTests(TestCase):
    """Standing people are not guests; dishes do not vanish unless someone was at the table."""

    ZONE = [[0.0, 0.4], [1.0, 0.4], [1.0, 1.0], [0.0, 1.0]]  # rows 40-100 of a 100 x 100 frame (60 px high)

    def test_a_standing_person_does_not_occupy_the_table(self):
        seated = Detection(PERSON, (10, 36, 40, 90), 0.9)     # head 4 px above the zone: sitting at the table
        standing = Detection(PERSON, (50, 5, 70, 95), 0.9)    # head 35 px above: a waiter or a passer-by
        counts = assign_to_zones([seated, standing], [(1, self.ZONE)], 100, 100)[1]
        self.assertEqual((counts["people"], counts["standing"]), (1, 1))
        counts = assign_to_zones([standing], [(1, self.ZONE)], 100, 100)[1]
        self.assertEqual((counts["people"], counts["standing"]), (0, 1))

    def test_live_tracker_ignores_dishes_on_a_table_nobody_used(self):
        tracker = ZoneTracker(required=1)
        tracker.observe(False, False, someone_present=False)
        self.assertIsNone(tracker.observe(False, True, someone_present=False))  # napkin holder
        tracker.observe(True, True, someone_present=True)
        self.assertEqual(tracker.observe(False, True, someone_present=False), {"occupied": False, "dishes": True})

    def test_live_tracker_keeps_dishes_nobody_cleared(self):
        tracker = ZoneTracker(required=1)
        self.assertEqual(tracker.observe(True, True, someone_present=True), {"occupied": True, "dishes": True})
        self.assertEqual(tracker.observe(False, True, someone_present=False), {"occupied": False, "dishes": True})
        # The detector loses the plates, but nobody came to the table since the guests left: still dirty.
        self.assertIsNone(tracker.observe(False, False, someone_present=False))
        # A waiter comes and clears it: now they are really gone.
        self.assertIsNone(tracker.observe(False, True, someone_present=True))
        self.assertEqual(tracker.observe(False, False, someone_present=False), {"occupied": False, "dishes": False})

    def test_recorded_video_states_follow_the_video(self):
        from . import timeline

        def sample(people=0, standing=0, dishes=0):
            return {1: {"people": people, "standing": standing, "dishes": dishes, "confidence": 0.9}}

        # guests eating -> guests leave plates -> detector misses the plates (nobody there) -> waiter clears
        # -> someone bends over the clean table for a second -> a napkin holder is mistaken for a cup
        series = ([sample(people=2, dishes=2)] * 12 + [sample(dishes=2)] * 8 + [sample()] * 20
                  + [sample(standing=1, dishes=1)] * 6 + [sample()] * 10
                  + [sample(people=1)] * 4 + [sample()] * 6 + [sample(dishes=1)] * 6 + [sample()] * 6)
        states = [state for state, _ in timeline.zone_states(series, 1)]
        words = ["seated" if s["occupied"] else "dirty" if s["dishes"] else "free" for s in states]
        self.assertEqual(words[6], "seated")
        self.assertEqual(words[16], "dirty")
        self.assertEqual(words[29], "dirty")   # missed plates: nobody cleared them
        self.assertEqual(words[50], "free")    # cleared by the waiter
        self.assertEqual(words[58], "free")    # a 1-second "seated" is not guests
        self.assertEqual(words[69], "free")    # nobody ate here, so it's no dish


    def test_salt_and_a_qr_stand_on_the_table_are_not_dishes(self):
        # Live camera: the clean, empty table always shows 2 small objects (salt shaker, QR code stand).
        tracker = ZoneTracker(required=1)
        tracker.observe(False, False, someone_present=False)
        for _ in range(8):
            tracker.observe(False, tracker.dishes_from_count(2, occupied=False), someone_present=False)
        self.assertEqual(tracker.fixtures, 2)
        # Guests eat (4 objects), then leave only the salt and the stand behind: not dishes.
        tracker.observe(True, tracker.dishes_from_count(4, occupied=True), someone_present=True)
        self.assertFalse(tracker.dishes_from_count(2, occupied=False))
        # ...but a plate left next to them (3 objects) is.
        self.assertTrue(tracker.dishes_from_count(3, occupied=False))

    def test_recorded_video_learns_what_sits_on_the_clean_table(self):
        from . import timeline

        def sample(people=0, dishes=0):
            return {1: {"people": people, "standing": 0, "dishes": dishes, "confidence": 0.9}}

        def waiter(dishes):
            return {1: {"people": 0, "standing": 1, "dishes": dishes, "confidence": 0.9}}

        # clean table with salt + QR stand (1 object each frame) -> guests with plates -> guests leave,
        # only the salt and stand remain -> later guests leave a plate behind too -> a waiter clears the
        # plate (the video loops, so it ends as it began: clean)
        series = ([sample(dishes=1)] * 20 + [sample(people=2, dishes=3)] * 20 + [sample(dishes=1)] * 20
                  + [sample(people=2, dishes=3)] * 20 + [sample(dishes=2)] * 20 + [waiter(1)] * 6
                  + [sample(dishes=1)] * 20)
        states = [state for state, _ in timeline.zone_states(series, 1)]
        words = ["seated" if s["occupied"] else "dirty" if s["dishes"] else "free" for s in states]
        self.assertEqual(words[10], "free")    # salt and stand: part of the table
        self.assertEqual(words[50], "free")    # guests left nothing but the salt and stand
        self.assertEqual(words[90], "dirty")   # a plate was left behind
        self.assertEqual(words[120], "free")   # the waiter took it


class ShortVisitTests(TestCase):
    """A camera "sitting" of under a minute that leaves no dishes is not a meal."""

    def strict_camera(self):
        """Turn off "Cameras may mark a table free": only a person can make a table Ready."""
        from tables.models import Restaurant
        Restaurant.objects.filter(pk=self.table.restaurant_id).update(camera_marks_free=False)
        self.table.restaurant.camera_marks_free = False

    def setUp(self):
        from core.testutils import make_restaurant

        self.table = make_table(make_restaurant(), 3)

    def detect(self, **kwargs):
        from inspections import services as inspections
        from tables.models import RestaurantTable
        inspections.record_detection(self.table, confidence=0.9, device_id="Hall cam", **kwargs)
        return RestaurantTable.objects.get(pk=self.table.pk)

    def test_by_default_the_camera_frees_an_empty_clean_table(self):
        from datetime import timedelta
        from unittest import mock
        from django.utils import timezone
        from tables import services as table_services
        from tables.models import TableStatus

        self.assertTrue(self.table.restaurant.camera_marks_free)
        self.detect(customers_present=True, dishes_present=True)
        with mock.patch("django.utils.timezone.now", return_value=timezone.now() + timedelta(minutes=40)):
            table = self.detect(customers_present=False, dishes_present=True)
            self.assertEqual(table_services.status_of(table), TableStatus.VACANT_NEEDS_CLEARING)  # plates left
            table = self.detect(customers_present=False, dishes_present=False)  # the camera saw them cleared
        self.assertEqual(table_services.status_of(table), TableStatus.READY)

    def test_a_brief_visit_leaves_the_table_free(self):
        from datetime import timedelta
        from unittest import mock
        from django.utils import timezone
        from tables import services as table_services
        from tables.models import TableStatus

        self.detect(customers_present=True, dishes_present=False)
        later = timezone.now() + timedelta(seconds=20)
        with mock.patch("django.utils.timezone.now", return_value=later):
            table = self.detect(customers_present=False, dishes_present=False)
        self.assertEqual(table_services.status_of(table), TableStatus.READY)

    def test_real_guests_still_need_the_table_checked(self):
        self.strict_camera()  # restaurant setting off: a person confirms Ready
        from datetime import timedelta
        from unittest import mock
        from django.utils import timezone
        from tables import services as table_services
        from tables.models import TableStatus

        self.detect(customers_present=True, dishes_present=False)
        later = timezone.now() + timedelta(minutes=25)
        with mock.patch("django.utils.timezone.now", return_value=later):
            table = self.detect(customers_present=False, dishes_present=False)
        self.assertEqual(table_services.status_of(table), TableStatus.CLEANING_REQUIRED)
        # Dishes left behind always need clearing, however short the visit.
        self.detect(customers_present=True, dishes_present=False)
        table = self.detect(customers_present=False, dishes_present=True)
        self.assertEqual(table_services.status_of(table), TableStatus.VACANT_NEEDS_CLEARING)


class FilePlaybackTests(TestCase):
    """A demo video plays at normal speed by the clock, instead of one frame per detection."""

    def test_file_frames_follow_the_clock_and_loop(self):
        import tempfile
        from pathlib import Path

        import cv2

        from .management.commands.run_cameras import CameraRunner

        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "clip.avi")
            writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"MJPG"), 10, (32, 24))
            for i in range(20):  # 2 s at 10 fps; frame i has brightness i * 10
                writer.write(numpy.full((24, 32, 3), i * 10, dtype=numpy.uint8))
            writer.release()

            camera = Camera(name="Demo", source_type=Camera.SourceType.FILE, source=path)
            runner = CameraRunner(camera, detector=None, client=None, log=lambda text: None)
            self.assertTrue(runner.open())
            start = runner.file_started_at
            brightness = lambda t: round(float(runner.read_frame(start + t).mean()) / 10)  # noqa: E731
            self.assertEqual(brightness(0), 0)
            self.assertEqual(brightness(0.95), 9)   # ~1 s later: frame 9, not frame 1
            self.assertEqual(brightness(1.55), 15)
            self.assertEqual(brightness(2.35), 3)   # looped back to the start
            runner.close()


class ConsoleAndZoneTests(CameraCase):
    def test_console_for_manager_only(self):
        self.client.force_login(self.manager)
        page = self.client.get(reverse("cctv:console"))
        self.assertContains(page, "Hall cam")
        self.assertContains(page, "•••@10.0.0.5")
        self.assertNotContains(page, "secret")
        state = self.client.get(reverse("cctv:state", args=[self.camera.pk])).json()
        self.assertEqual(state["zones"][0]["table"], "Table 12")
        self.assertNotIn("source", state)
        for user in (self.waiter, self.receptionist):
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse("cctv:console")).status_code, 403)

    def test_zone_editor_saves_and_validates(self):
        self.client.force_login(self.manager)
        url = reverse("cctv:save_zones", args=[self.camera.pk])
        response = self.client.post(url, json.dumps([{"table": self.table.pk, "points": [[0.2, 0.2], [0.8, 0.2], [0.8, 0.7]]}]),
                                    content_type="application/json")
        self.assertEqual(response.json()["saved"], 1)
        self.assertEqual(TableZone.objects.get(camera=self.camera).points[0], [0.2, 0.2])
        response = self.client.post(url, json.dumps([{"table": self.table.pk, "points": [[0.2, 0.2]]}]), content_type="application/json")
        self.assertEqual(response.status_code, 400)
        other_table = make_table(self.other_restaurant, 1)
        response = self.client.post(url, json.dumps([{"table": other_table.pk, "points": SQUARE}]), content_type="application/json")
        self.assertEqual(response.status_code, 400)
        self.assertContains(self.client.get(reverse("cctv:zones", args=[self.camera.pk])), "Finish zone")

    def test_bad_zone_saves_are_refused_and_keep_the_old_zones(self):
        self.client.force_login(self.manager)
        url = reverse("cctv:save_zones", args=[self.camera.pk])
        before = list(TableZone.objects.filter(camera=self.camera).values_list("pk", flat=True))
        self.assertTrue(before)
        bad_payloads = [
            [{"table": self.table.pk, "points": SQUARE}, {"table": self.table.pk, "points": SQUARE}],  # same table twice
            [1, 2, 3],                                                                                  # not zones
            [{"table": "abc", "points": SQUARE}],                                                       # not a table id
            [{"points": SQUARE}],                                                                       # no table
        ]
        for payload in bad_payloads:
            response = self.client.post(url, json.dumps(payload), content_type="application/json")
            self.assertEqual(response.status_code, 400, payload)
        self.assertEqual(list(TableZone.objects.filter(camera=self.camera).values_list("pk", flat=True)), before)

    def test_camera_settings_crud(self):
        self.client.force_login(self.manager)
        response = self.client.post(reverse("cctv:camera_create"), {
            "name": "Terrace", "source_type": "DEVICE", "source": "0", "is_active": "on",
            "detection_interval_seconds": 2, "min_confidence": "0.5", "frames_to_confirm": 3,
        })
        camera = Camera.objects.get(name="Terrace")
        self.assertRedirects(response, reverse("cctv:zones", args=[camera.pk]))  # next step: draw its zones
        response = self.client.post(reverse("cctv:camera_create"), {
            "name": "Bad", "source_type": "RTSP", "source": "no-scheme", "detection_interval_seconds": 2,
            "min_confidence": "0.5", "frames_to_confirm": 3,
        })
        self.assertContains(response, "Enter a full URL")
        self.client.post(reverse("cctv:camera_delete", args=[camera.pk]))
        self.assertFalse(Camera.objects.filter(pk=camera.pk).exists())
        self.client.force_login(self.waiter)
        self.assertEqual(self.client.get(reverse("cctv:camera_list")).status_code, 403)

    def test_camera_from_an_uploaded_video(self):
        import shutil
        import tempfile

        from django.core.files.uploadedfile import SimpleUploadedFile
        from django.test import override_settings

        media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media, ignore_errors=True)
        self.client.force_login(self.manager)
        form = {"name": "Patio", "source_type": "RTSP", "source": "", "is_active": "on",
                "detection_interval_seconds": 2, "min_confidence": "0.5", "frames_to_confirm": 3}
        with override_settings(MEDIA_ROOT=media):
            # A video upload makes it a video-file camera, whatever type was picked.
            response = self.client.post(reverse("cctv:camera_create"), {
                **form, "video": SimpleUploadedFile("Patio Night.mp4", b"\x00\x00\x00\x18ftypmp42", content_type="video/mp4"),
            })
            camera = Camera.objects.get(name="Patio")
            self.assertRedirects(response, reverse("cctv:zones", args=[camera.pk]))
            self.assertEqual(camera.source_type, Camera.SourceType.FILE)
            self.assertTrue(camera.file_path().is_file())
            self.assertIn("patio-night", camera.file_path().name)
            # Nothing given at all, a path that isn't there, or a file that isn't a video: clear errors.
            self.assertContains(self.client.post(reverse("cctv:camera_create"), {**form, "name": "A"}), "or upload a video file")
            self.assertContains(self.client.post(reverse("cctv:camera_create"), {
                **form, "name": "B", "source_type": "FILE", "source": "C:/nowhere/video.mp4"}), "no video file at that path")
            self.assertContains(self.client.post(reverse("cctv:camera_create"), {
                **form, "name": "C", "video": SimpleUploadedFile("notes.txt", b"hello")}), "Upload an MP4")
            # Editing other settings keeps the uploaded video.
            self.client.post(reverse("cctv:camera_edit", args=[camera.pk]), {**form, "name": "Patio", "frames_to_confirm": 4})
            camera.refresh_from_db()
            self.assertEqual(camera.frames_to_confirm, 4)
            self.assertEqual(camera.source_type, Camera.SourceType.FILE)

    def test_floor_shows_only_tables_a_camera_watches(self):
        from tables import services as table_services
        from tables.models import RestaurantTable

        extra = make_table(self.restaurant, 77)
        tables = table_services.live_tables(self.restaurant).filter(is_active=True)
        on_floor = table_services.on_floor(tables, self.restaurant)
        self.assertEqual(list(on_floor.values_list("pk", flat=True)), [self.table.pk])
        all_active = RestaurantTable.objects.filter(restaurant=self.restaurant, is_active=True).count()
        self.assertEqual(table_services.off_camera_count(self.restaurant), all_active - 1)
        self.client.force_login(self.manager)
        page = self.client.get(reverse("core:manager_dashboard"))
        self.assertContains(page, self.table.label)
        self.assertNotContains(page, "Table 77")  # not on the floor, not offered for walk-ins or bookings
        self.assertContains(page, "not seen by any camera")
        # A switched-off camera watches nothing, and without any zones every table is back.
        self.camera.is_active = False
        self.camera.save()
        self.assertIn(extra.pk, table_services.on_floor(tables, self.restaurant).values_list("pk", flat=True))
        self.assertEqual(table_services.off_camera_count(self.restaurant), 0)

    def test_seat_counts_cover_only_tables_with_a_zone(self):
        from cctv import services
        from tables import services as table_services

        make_table(self.restaurant, 50).__class__.objects.filter(number=50).update(capacity=8)
        tables = {t.pk: t for t in table_services.with_status(table_services.live_tables(self.restaurant))}
        state = services.console_state(self.camera, tables)
        self.assertEqual(state["total_tables_count"], 1)  # only the zoned table, not table 50
        self.assertEqual(state["total_restaurant_capacity"], self.table.capacity)
        self.camera.zones.all().delete()
        state = services.console_state(self.camera, tables)
        self.assertEqual((state["total_tables_count"], state["total_restaurant_capacity"]), (0, 0))

    def test_auto_calibrate_keeps_numbers_merges_duplicates_and_covers_chairs(self):
        second = make_table(self.restaurant, 99)
        # Existing zones: this table on the right, the other on the left.
        TableZone.objects.filter(pk=self.zone.pk).update(points=[[0.6, 0.2], [0.9, 0.2], [0.9, 0.6], [0.6, 0.6]])
        TableZone.objects.create(camera=self.camera, table=second, points=[[0.1, 0.2], [0.4, 0.2], [0.4, 0.6], [0.1, 0.6]])
        self.table.capacity = 4
        self.table.save()

        class MockDetector:
            def detect_scene(self, frame, min_confidence=0.5):
                left = Detection(TABLE, (30, 60, 70, 100), 0.9, polygon=[(30, 60), (70, 60), (70, 100), (30, 100)])
                right = Detection(TABLE, (130, 60, 170, 100), 0.9, polygon=[(130, 60), (170, 60), (170, 100), (130, 100)])
                right_again = Detection(TABLE, (135, 65, 165, 95), 0.6, polygon=[(135, 65), (165, 65), (165, 95), (135, 95)])
                chair = Detection(CHAIR, (140, 100, 160, 125), 0.8)  # in front of the right table
                return SceneDetections(tables=[right_again, left, right], chairs=[chair])

        frame = numpy.zeros((200, 200, 3), dtype=numpy.uint8)
        summary = services.auto_calibrate_zones(self.camera, frame=frame, detector=MockDetector())
        self.assertEqual(summary["zones_created"], 2)
        right_zone = TableZone.objects.get(camera=self.camera, table=self.table).points
        self.assertGreater(right_zone[0][0], 0.5)          # still the right-hand table
        self.assertGreaterEqual(right_zone[2][1], 0.625)    # reaches down over the chair
        self.assertLess(TableZone.objects.get(camera=self.camera, table=second).points[0][0], 0.5)
        self.table.refresh_from_db()
        self.assertEqual(self.table.capacity, 4)            # one visible chair does not shrink a 4-seat table

    def test_auto_calibrate_zones_and_view(self):
        self.client.force_login(self.manager)

        class MockDetector:
            def detect_scene(self, frame, min_confidence=0.5):
                t = Detection(TABLE, (50, 50, 150, 150), 0.9, polygon=[(50, 50), (150, 50), (150, 150), (50, 150)])
                chairs = [
                    Detection(CHAIR, (90, 30, 110, 45), 0.85),
                    Detection(CHAIR, (90, 155, 110, 170), 0.85),
                    Detection(CHAIR, (30, 90, 45, 110), 0.85),
                    Detection(CHAIR, (155, 90, 170, 110), 0.85),
                ]
                return SceneDetections(tables=[t], chairs=chairs)

        frame = numpy.zeros((200, 200, 3), dtype=numpy.uint8)
        summary = services.auto_calibrate_zones(self.camera, frame=frame, detector=MockDetector())
        self.assertEqual(summary["tables_detected"], 1)
        self.assertEqual(summary["total_capacity"], 4)
        zone = TableZone.objects.get(camera=self.camera)
        self.assertEqual(zone.table, self.table)
        self.table.refresh_from_db()
        self.assertEqual(self.table.capacity, 4)

        # Test view endpoint
        import cv2
        ok, buf = cv2.imencode(".jpg", frame)
        cache.set(services.frame_key(self.camera.pk), buf.tobytes(), 30)
        url = reverse("cctv:auto_detect", args=[self.camera.pk])
        resp = self.client.post(url)
        self.assertEqual(resp.status_code, 200)
