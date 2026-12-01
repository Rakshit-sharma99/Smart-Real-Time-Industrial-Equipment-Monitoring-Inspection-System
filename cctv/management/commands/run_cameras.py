"""
Background video worker. Runs in its own process, next to the web server:

    python manage.py run_cameras [--camera ID] [--url http://127.0.0.1:8000] [--once]

For every active camera of every restaurant it:
  1. opens the source with OpenCV (RTSP/HTTP URL, webcam index, or a video file looping at normal speed)
  2. every `detection_interval_seconds` grabs a frame and runs the detector; in between it
     sends preview pictures (~6 fps) to /api/v1/cameras/<id>/preview/ so the console moves smoothly
  3. maps detections to the camera's table zones
  4. smooths each zone over time (a change must repeat `frames_to_confirm` times)
  5. POSTs the frame + zone results (+ confirmed changes) to /api/v1/cameras/<id>/frame/

Django never processes video inside a request: it only stores the latest frame and applies
the confirmed changes. When a stream drops, the worker reports OFFLINE and nothing about
the tables changes. Ctrl+C stops the worker.
"""
import base64
import json
import os
import socket
import time
import urllib.error
import urllib.request

import cv2
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from cctv import timeline as video_timeline
from cctv.analysis import ZoneTracker, assign_to_zones
from cctv.detectors import available_detector
from cctv.models import Camera

JPEG_QUALITY = 70
MAX_FRAME_WIDTH = 960
PREVIEW_INTERVAL = 0.15  # seconds between preview pictures (~6 fps); detection keeps its own interval
LOOP_SLEEP = 0.03
# Recorded videos: how often a still picture is sent (the browser plays the video itself). A small
# cloud server sets this high (CCTV_STILL_FRAME_SECONDS=30) to save CPU.
STILL_FRAME_SECONDS = float(os.getenv("CCTV_STILL_FRAME_SECONDS", "1"))
SYNC_SECONDS = 10  # how often the camera list is re-read (new, removed or changed cameras)


class ApiClient:
    def __init__(self, base_url, token):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def post(self, path, payload):
        body = json.dumps(payload).encode()
        request = urllib.request.Request(
            f"{self.base_url}{path}", data=body, method="POST",
            headers={"Content-Type": "application/json", "Authorization": f"Token {self.token}"},
        )
        with self.opener.open(request, timeout=15) as response:
            return json.loads(response.read().decode())


class CameraRunner:
    """Everything about one camera: capture, detect, smooth, report."""

    def __init__(self, camera, detector, client, log):
        self.camera, self.detector, self.client, self.log = camera, detector, client, log
        self.capture = None
        self.trackers = {}
        self.next_sample_at = 0.0
        self.next_preview_at = 0.0
        self.failures = 0
        self.disabled = False
        # Video files play by the clock (real speed, looping) instead of one frame per sample.
        self.file_started_at = None
        self.file_started_wall = None
        self.file_fps = 0.0
        self.file_frames = 0
        self.file_pos = 0
        # Recorded video analysed ahead (see cctv/timeline.py): raw detections, per-zone series, published states.
        self.timeline = None
        self.series = None
        self.series_zones = None
        self.published = {}
        self.next_frame_at = 0.0
        self.source_key = (camera.source_type, camera.source)
        self.throttled_at = 0.0

    def source(self):
        src = self.camera.source.strip()
        if self.camera.source_type == Camera.SourceType.FILE:
            return str(self.camera.file_path())
        return int(src) if self.camera.source_type == Camera.SourceType.DEVICE else src

    @property
    def is_file(self):
        return self.camera.source_type == Camera.SourceType.FILE

    def open(self):
        self.capture = cv2.VideoCapture(self.source())
        if not self.capture.isOpened():
            self.capture = None
            return False
        if self.is_file:
            self.file_fps = self.capture.get(cv2.CAP_PROP_FPS) or 25.0
            self.file_frames = int(self.capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            self.file_started_at = time.monotonic()
            self.file_started_wall = time.time()  # the same moment on the wall clock, for the console
            self.file_pos = 0
        return True

    def read_frame(self, now):
        if self.is_file and self.file_frames > 0:
            return self.read_file_frame(now)
        ok, frame = self.capture.read()
        if not ok and self.is_file:
            self.capture.set(cv2.CAP_PROP_POS_FRAMES, 0)  # loop the demo video
            ok, frame = self.capture.read()
        return frame if ok else None

    def read_file_frame(self, now):
        """The frame the video would show right now if it played at normal speed, looping."""
        target = int((now - self.file_started_at) * self.file_fps) % self.file_frames
        if target < self.file_pos:  # wrapped around: start the loop again
            self.capture.set(cv2.CAP_PROP_POS_FRAMES, 0)
            self.file_pos = 0
        while self.file_pos < target:  # skip frames cheaply (no decoding into images)
            if not self.capture.grab():
                break
            self.file_pos += 1
        ok, frame = self.capture.read()
        if not ok:
            self.capture.set(cv2.CAP_PROP_POS_FRAMES, 0)
            self.file_pos = 0
            ok, frame = self.capture.read()
        if ok:
            self.file_pos += 1
        return frame if ok else None

    def seek_frame(self, now):
        """Jump straight to the current frame (cheap when stills are rare, e.g. on a small cloud server)."""
        target = int((now - self.file_started_at) * self.file_fps) % max(1, self.file_frames)
        self.capture.set(cv2.CAP_PROP_POS_FRAMES, target)
        ok, frame = self.capture.read()
        self.file_pos = target + 1 if ok else 0
        return frame if ok else None

    @staticmethod
    def fit(frame):
        height, width = frame.shape[:2]
        if width > MAX_FRAME_WIDTH:
            scale = MAX_FRAME_WIDTH / width
            frame = cv2.resize(frame, (MAX_FRAME_WIDTH, int(height * scale)))
        return frame

    @staticmethod
    def encode(frame):
        ok, jpeg = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), JPEG_QUALITY])
        return base64.b64encode(jpeg.tobytes()).decode() if ok else ""

    def grab_current(self, now):
        """Open the source if needed and return the current frame, or None (already reported offline)."""
        if self.capture is None and not self.open():
            self.report_offline("Cannot open the video source")
            return None
        frame = self.read_frame(now)
        if frame is None:
            self.capture.release()
            self.capture = None
            self.report_offline("No frame received from the source")
            return None
        self.failures = 0
        return frame

    def tick(self, now):
        if self.disabled:
            return
        if now >= self.next_sample_at:
            self.sample(now)
        elif now >= self.next_preview_at and self.capture is not None and not self.is_file:
            # Live streams only: a demo file is played by the browser itself, in step with video_clock().
            self.preview(now)

    def video_clock(self):
        if not (self.is_file and self.file_frames and self.file_fps and self.file_started_at is not None):
            return {}
        return {"video_started_at": self.file_started_wall, "video_duration": self.file_frames / self.file_fps}

    def preview(self, now):
        """Send just the picture, so the console moves smoothly between detections."""
        self.next_preview_at = now + PREVIEW_INTERVAL
        frame = self.grab_current(now)
        if frame is None:
            return
        frame = self.fit(frame)
        height, width = frame.shape[:2]
        try:
            self.client.post(f"/api/v1/cameras/{self.camera.pk}/preview/",
                             {"frame_jpeg": self.encode(frame), "width": width, "height": height})
        except urllib.error.HTTPError as exc:
            if exc.code == 429:  # server asked us to slow down
                self.next_preview_at = now + 1
            elif exc.code == 404:
                self.disabled = True
                self.close()

    def sample(self, now):
        self.camera.refresh_from_db()  # zones and settings may have changed in the UI
        if self.is_file and callable(getattr(self.detector, "detect_scene", None)):
            return self.sample_recorded(now)
        self.next_sample_at = now + self.camera.detection_interval_seconds
        self.next_preview_at = now + PREVIEW_INTERVAL
        frame = self.grab_current(now)  # full resolution: small plates and cups need every pixel
        if frame is None:
            return
        height, width = frame.shape[:2]

        scene_func = getattr(self.detector, "detect_scene", None)
        if callable(scene_func):
            scene = self.detector.detect_scene(frame, float(self.camera.min_confidence))
            detections = scene.all_occupancy_detections
            from cctv.analysis import analyze_scene_geometry
            geom = analyze_scene_geometry(scene.tables, scene.chairs)
            room_cap = geom.total_capacity if geom.tables else None
            tables_cnt = geom.total_tables if geom.tables else None
        else:
            detections = self.detector.detect(frame, float(self.camera.min_confidence))
            room_cap = None
            tables_cnt = None

        zones = [(zone.pk, zone.points) for zone in self.camera.zones.all()]
        per_zone = assign_to_zones(detections, zones, width, height)
        results, changes = {}, []
        for zone_id, counts in per_zone.items():
            occupied = counts["people"] > 0
            dishes = (counts["dishes"] > 0) if self.detector.dishes_supported else None
            results[zone_id] = {**counts, "occupied": occupied, "dishes_present": dishes}
            tracker = self.trackers.setdefault(zone_id, ZoneTracker(required=self.camera.frames_to_confirm))
            someone = bool(counts["people"] or counts.get("standing")) if dishes is not None else None
            confirmed = tracker.observe(occupied, dishes, someone_present=someone)
            if confirmed is not None:
                auto_clean = (not confirmed["occupied"]) and (confirmed.get("dishes") is False)
                changes.append({
                    "zone": zone_id,
                    **confirmed,
                    # Guests: how sure the detector was. An empty table has no detection to score; it was
                    # confirmed over `frames_to_confirm` samples instead, so no single-frame threshold applies.
                    "confidence": (counts["confidence"] or None) if confirmed["occupied"] else None,
                    "auto_mark_clean": auto_clean,
                })

        frame = self.fit(frame)
        payload = {
            "frame_jpeg": self.encode(frame), "width": frame.shape[1], "height": frame.shape[0],
            "detector": self.detector.name, "detects_dishes": self.detector.dishes_supported,
            "zones": results, "changes": changes,
            "detections": [{"label": d.label, "box": [round(v) for v in d.box], "confidence": round(d.confidence, 2)} for d in detections],
            "room_capacity": room_cap,
            "detected_tables_count": tables_cnt,
            **self.video_clock(),
        }
        try:
            reply = self.client.post(f"/api/v1/cameras/{self.camera.pk}/frame/", payload)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:  # camera deleted or deactivated in the UI: stop reading it, keep the others running
                self.log(f"[{self.camera.name}] no longer exists or is inactive on the server; stopping this camera.")
                self.close()
                self.disabled = True
                return
            raise CommandError(f"Server rejected the frame (HTTP {exc.code}): {exc.read().decode(errors='replace')[:200]}")
        applied = reply.get("applied", [])
        summary = f"{len(detections)} detections, {sum(1 for r in results.values() if r['occupied'])}/{len(results)} zones occupied"
        if applied:
            summary += " | updated: " + ", ".join(f"{a['table']} -> {a['status']}" for a in applied)
        self.log(f"[{self.camera.name}] {summary}")

    def sample_recorded(self, now):
        """
        A recorded video: the whole clip was analysed ahead (cctv/timeline.py), so publish each table's
        state for the moment the video is at now - in step with the console, which plays the same file.
        """
        self.next_sample_at = now + video_timeline.STEP
        if self.timeline is None:
            try:
                self.timeline = video_timeline.load_or_analyse(
                    str(self.camera.file_path()), self.detector, self.camera.min_confidence, log=self.log)
            except (OSError, ValueError) as exc:
                self.report_offline(f"Cannot analyse the video: {exc}")
                return
            self.close()
            self.capture = None  # (re)open below so playback starts now, after the analysis
            now = time.monotonic()
            self.next_sample_at = now + video_timeline.STEP
        if self.capture is None and not self.open():
            self.report_offline("Cannot open the video source")
            return
        zones = [(zone.pk, zone.points) for zone in self.camera.zones.all()]
        if zones != self.series_zones:  # first run, or zones edited in the UI
            self.series, self.series_zones = video_timeline.zone_series(self.timeline, zones), zones
            self.zone_states = {zone_id: video_timeline.zone_states(self.series, zone_id, self.detector.dishes_supported)
                                for zone_id, _ in zones}
            self.published = {k: v for k, v in self.published.items() if k in dict(zones)}
        if not self.series:
            return
        position = (now - self.file_started_at) % self.timeline["duration"]
        index = int(position / self.timeline["step"]) % len(self.series)
        dishes_supported = self.detector.dishes_supported

        results, changes = {}, []
        for zone_id, counts in self.series[index].items():
            state, agreement = self.zone_states[zone_id][index]
            results[zone_id] = {**counts, "occupied": state["occupied"], "dishes_present": state["dishes"]}
            if state != self.published.get(zone_id):
                self.published[zone_id] = state
                changes.append({**state, "zone": zone_id, "confidence": agreement,
                                "auto_mark_clean": (not state["occupied"]) and state["dishes"] is False})

        payload = {
            "frame_jpeg": "", "width": self.timeline["width"], "height": self.timeline["height"],
            "detector": self.detector.name, "detects_dishes": dishes_supported,
            "zones": results, "changes": changes, **self.video_clock(),
        }
        if now >= self.next_frame_at:  # a still picture now and then (zone editor, auto-detect, fallback)
            self.next_frame_at = now + STILL_FRAME_SECONDS
            frame = self.read_frame(now) if STILL_FRAME_SECONDS <= 2 else self.seek_frame(now)
            if frame is not None:
                frame = self.fit(frame)
                payload.update(frame_jpeg=self.encode(frame), width=frame.shape[1], height=frame.shape[0])
        try:
            reply = self.client.post(f"/api/v1/cameras/{self.camera.pk}/frame/", payload)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                self.log(f"[{self.camera.name}] no longer exists or is inactive on the server; stopping this camera.")
                self.close()
                self.disabled = True
                return
            if exc.code == 429:
                self.next_sample_at = now + 1
                if now - self.throttled_at > 30:  # say so, but not on every sample
                    self.throttled_at = now
                    self.log(f"[{self.camera.name}] the server is limiting updates (HTTP 429); slowing down.")
                return
            body = exc.read().decode(errors="replace")[:200]
            raise CommandError(f"Server rejected the frame (HTTP {exc.code}): {body}")
        applied = reply.get("applied", [])
        if applied:
            self.log(f"[{self.camera.name}] {position:4.1f}s of video | "
                     + ", ".join(f"{a['table']} -> {a['status']}" for a in applied))

    def report_offline(self, error):
        self.failures += 1
        for tracker in self.trackers.values():
            tracker.reset()
        if self.failures in (1, 10) or self.failures % 60 == 0:
            self.log(f"[{self.camera.name}] OFFLINE: {error} (tables unchanged)")
        try:
            self.client.post(f"/api/v1/cameras/{self.camera.pk}/status/", {"status": "OFFLINE", "error": error})
        except (urllib.error.URLError, OSError):
            pass
        self.next_sample_at = time.monotonic() + min(30, 2 * self.failures)

    def close(self):
        if self.capture is not None:
            self.capture.release()


LOCK_PORT_BASE = int(os.getenv("CCTV_WORKER_LOCK_PORT", "48400"))


def claim_cameras(cameras):
    """One worker per camera. Two workers driving the same camera each post their own video clock,
    and the browser's video jumps between them. Each camera is claimed by holding a local port
    (released automatically when the worker exits, even if it crashes)."""
    held = []
    for camera in cameras:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind(("127.0.0.1", LOCK_PORT_BASE + camera.pk))
        except OSError:
            sock.close()
            for other in held:
                other.close()
            raise CommandError(f"Camera '{camera.name}' ({camera.restaurant.name}) is already being run by another "
                               "run_cameras. Stop that one first (Ctrl+C in its terminal).")
        held.append(sock)
    return held


class Command(BaseCommand):
    help = "Read the cameras, detect people/dishes per table zone and send results to the server. Ctrl+C stops."

    def add_arguments(self, parser):
        parser.add_argument("--camera", type=int, help="Only this camera id.")
        parser.add_argument("--url", default="http://127.0.0.1:8000", help="Web server base URL.")
        parser.add_argument("--once", action="store_true", help="Process one sample per camera and exit.")

    def active_cameras(self):
        cameras = Camera.objects.filter(is_active=True).select_related("restaurant")
        if self.only_camera:
            cameras = cameras.filter(pk=self.only_camera)
        return {camera.pk: camera for camera in cameras}

    def sync(self, runners, detector, client, log):
        """Cameras added, removed, switched off or given a new source in Settings take effect without a restart."""
        wanted = self.active_cameras()
        for pk in list(runners):
            runner = runners[pk]
            camera = wanted.get(pk)
            if camera is None or (camera.source_type, camera.source) != runner.source_key:
                runner.close()
                lock = self.locks.pop(pk, None)
                if lock:
                    lock.close()
                del runners[pk]
                log(f"[{runner.camera.name}] {'removed or switched off' if camera is None else 'new video source'}: "
                    f"{'stopped' if camera is None else 'restarting'}.")
        for pk, camera in wanted.items():
            if pk in runners:
                continue
            try:
                self.locks[pk] = claim_cameras([camera])[0]
            except CommandError:
                continue  # another run_cameras already runs this camera
            runner = CameraRunner(camera, detector, client, log)
            runner.source_key = (camera.source_type, camera.source)
            runners[pk] = runner
            log(f"[{camera.name}] ({camera.restaurant.name}) started.")

    def handle(self, *args, **options):
        if not settings.DETECTION_API_TOKEN:
            raise CommandError("DETECTION_API_TOKEN is empty in .env.")
        self.only_camera = options["camera"]
        if not self.active_cameras():
            raise CommandError("No active cameras. Add one under Settings > Cameras.")
        self.locks = {}
        claimed = claim_cameras(self.active_cameras().values())  # fails loudly if another worker runs them
        for lock in claimed:
            lock.close()
        detector = available_detector()
        client = ApiClient(options["url"], settings.DETECTION_API_TOKEN)
        log = lambda text: (self.stdout.write(f"{time.strftime('%H:%M:%S')} {text}"), self.stdout.flush())  # noqa: E731
        log(f"Detector: {detector.name} (dishes {'supported' if detector.dishes_supported else 'NOT detectable'})")
        runners = {}
        self.sync(runners, detector, client, log)
        next_sync = time.monotonic() + SYNC_SECONDS
        try:
            while True:
                now = time.monotonic()
                if now >= next_sync:
                    next_sync = now + SYNC_SECONDS
                    self.sync(runners, detector, client, log)
                for runner in list(runners.values()):
                    try:
                        runner.tick(now)
                    except (urllib.error.URLError, ConnectionError, TimeoutError) as exc:
                        # The web server is down or restarting (e.g. runserver reloading): wait and carry on.
                        log(f"Server not reachable at {options['url']} ({getattr(exc, 'reason', exc)}). Retrying...")
                        time.sleep(5)
                    except CommandError as exc:
                        log(f"[{runner.camera.name}] {exc} Trying again in 30 s.")
                        runner.next_sample_at = time.monotonic() + 30
                    except Exception as exc:  # noqa: BLE001 - one broken camera must not stop the others
                        log(f"[{runner.camera.name}] error: {exc!r}. Trying again in 30 s.")
                        runner.close()
                        runner.capture = None
                        runner.next_sample_at = time.monotonic() + 30
                if options["once"]:
                    break
                time.sleep(LOOP_SLEEP)
        except KeyboardInterrupt:
            log("Stopping (Ctrl+C).")
        finally:
            for runner in runners.values():
                runner.close()
