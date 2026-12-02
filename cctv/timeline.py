"""
Recorded videos (demo / camera sources of type FILE) are analysed ahead of playback.

Live cameras can only look at the frame they have now, so the worker confirms a change over a few
samples and is always a little behind. A recorded video is known in full, so the worker runs the
detector over the whole clip once (every STEP seconds), saves the raw detections next to the media
files, and during playback publishes each table's state at the moment the video shows it. Smoothing
looks a little behind *and* ahead (WINDOW samples each way), so a single bad frame changes nothing
and real changes appear on time instead of seconds late.

The raw detections do not depend on the table zones, so editing a zone takes effect immediately
without analysing the video again.
"""
import hashlib
import json
from pathlib import Path

import cv2
from django.conf import settings

from .analysis import assign_to_zones, most_common
from .detectors import Detection

STEP = 0.25        # seconds of video between analysed frames
WINDOW = 2         # samples on each side used to smooth a table's state (here: +/- 0.5 s)
CACHE_VERSION = 2  # bump when the stored raw detections change (zone rules are applied after loading)


def cache_file(video_path, detector, min_confidence):
    video = Path(video_path)
    stat = video.stat()
    key = "|".join(str(part) for part in (
        video.resolve(), stat.st_size, int(stat.st_mtime), detector.name, getattr(detector, "image_size", ""),
        float(min_confidence), STEP, CACHE_VERSION,
    ))
    return Path(settings.MEDIA_ROOT) / "cctv_cache" / f"{hashlib.sha1(key.encode()).hexdigest()}.json"


def shipped_timeline(video_path):
    """A ready analysis stored next to the video (<name>.timeline.json), made once with YOLO on a dev
    machine. It lets a server without the AI model (for example a small cloud host) replay the demo
    videos with the same table states."""
    path = Path(video_path).with_suffix(".timeline.json")
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def analyse(video_path, detector, min_confidence, log=lambda text: None):
    """Run the detector over the whole video. Returns the timeline dict (see load_or_analyse)."""
    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        raise ValueError(f"Cannot open {video_path}")
    fps = capture.get(cv2.CAP_PROP_FPS) or 25.0
    frames = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
    duration = frames / fps if frames else 0
    count = max(1, int(duration / STEP))
    samples = []
    for i in range(count):
        capture.set(cv2.CAP_PROP_POS_FRAMES, min(frames - 1, int(i * STEP * fps)))
        ok, frame = capture.read()
        if not ok:
            samples.append([])
            continue
        scene = detector.detect_scene(frame, float(min_confidence))
        samples.append([[d.label, *[round(v, 1) for v in d.box], round(d.confidence, 3)]
                        for d in scene.all_occupancy_detections])
        if i % 8 == 0:
            log(f"  analysed {i + 1}/{count} frames")
    capture.release()
    return {"step": STEP, "duration": duration, "width": width, "height": height, "samples": samples}


def load_or_analyse(video_path, detector, min_confidence, log=lambda text: None):
    """
    {"step", "duration", "width", "height", "samples": [[[label, x1, y1, x2, y2, conf], ...], ...]}
    Read from the cache when this video was already analysed with the same detector settings.
    """
    shipped = shipped_timeline(video_path)
    if shipped is not None:
        return shipped
    path = cache_file(video_path, detector, min_confidence)
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    log(f"Analysing {Path(video_path).name} once with {detector.name} (cached for next time)...")
    timeline = analyse(video_path, detector, min_confidence, log)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(timeline), encoding="utf-8")
    return timeline


def zone_series(timeline, zones):
    """Per sample, per zone counts: [{zone_id: {"people", "standing", "dishes", "confidence"}}, ...]."""
    series = []
    for raw in timeline["samples"]:
        detections = [Detection(label, (x1, y1, x2, y2), conf) for label, x1, y1, x2, y2, conf in raw]
        series.append(assign_to_zones(detections, zones, timeline["width"], timeline["height"]))
    return series


def zone_states(series, zone_id, dishes_supported=True):
    """
    The published state for every sample of one table. Objects that sit on the table while it is
    clean and empty (salt, a QR code stand) are learned first and don't count as dishes afterwards.
    """
    states, clean_counts = _zone_states(series, zone_id, dishes_supported, fixtures=0)
    if dishes_supported and len(clean_counts) >= 5:
        fixtures = most_common(clean_counts)
        if fixtures:
            states, _ = _zone_states(series, zone_id, dishes_supported, fixtures=fixtures)
    return states


def _zone_states(series, zone_id, dishes_supported, fixtures):
    """
    smoothed_state() plus one rule from the real world - dishes do not vanish by themselves. Once guests
    have left dishes behind, "no dishes" only counts when somebody (a waiter, or anyone) came to the
    table since; otherwise the detector missed them and the table stays dirty. The video loops, so the
    pass runs twice round to start from the state the loop ends in. Also returns the tableware counts
    seen on the empty table before its first guests (to learn its fixtures).
    """
    count = len(series)
    raw = [smoothed_state(series, i, zone_id, dishes_supported, fixtures=fixtures) for i in range(count)]
    if not dishes_supported:
        return raw, []
    someone = [(series[i].get(zone_id, {}).get("people", 0) + series[i].get(zone_id, {}).get("standing", 0)) > 0
               for i in range(count)]
    raw = drop_short_sittings(raw)
    states = [None] * count
    clean_counts = []
    previous, visited, had_guests = raw[-1][0], False, raw[-1][0]["occupied"]
    for lap in range(2):
        for i in range(count):
            state, agreement = raw[i]
            if state["occupied"]:
                had_guests = True
            left_dirty = not previous["occupied"] and previous["dishes"]
            if left_dirty and someone[i]:
                visited = True
            if left_dirty and state["dishes"] is False and not state["occupied"] and not visited:
                state = {**state, "dishes": True}  # a missed detection, not a cleared table
            clean_and_empty = not previous["occupied"] and previous["dishes"] is False
            if clean_and_empty and state["dishes"] and not state["occupied"] and not had_guests:
                state = {**state, "dishes": False}  # nobody ate here: a napkin holder, not dishes
            if state != previous:
                visited = False
                if not state["occupied"] and state["dishes"] is False:
                    had_guests = False
            previous = state
            states[i] = (state, agreement)
            if lap == 0 and not state["occupied"] and not had_guests and not someone[i]:
                clean_counts.append(series[i].get(zone_id, {}).get("dishes", 0))  # before the first guests
    # Learn only on a table that real guests use in the clip: one that is never used may simply be
    # dirty from before the video started, and those dishes must not be taken for its salt and pepper.
    used = any(state["occupied"] for state, _ in raw)
    return states, clean_counts if used else []


MIN_SITTING = 8  # samples (2 s): guests sit for minutes; a shorter "seated" is someone bending or passing


def drop_short_sittings(raw):
    """Turn "seated" stretches shorter than MIN_SITTING back into what was there before (loop-aware)."""
    count = len(raw)
    occupied = [state["occupied"] for state, _ in raw]
    if all(occupied) or not any(occupied):
        return raw
    start = next(i for i in range(count) if not occupied[i])  # begin scanning at a non-seated sample
    result = list(raw)
    i = 0
    while i < count:
        index = (start + i) % count
        if not occupied[index]:
            i += 1
            continue
        run = 0
        while run < count and occupied[(index + run) % count]:
            run += 1
        if run < MIN_SITTING:
            before = raw[(index - 1) % count][0]
            for k in range(run):
                state, agreement = raw[(index + k) % count]
                result[(index + k) % count] = ({**state, "occupied": False, "dishes": before["dishes"]}, agreement)
        i += run
    return result


def smoothed_state(series, index, zone_id, dishes_supported=True, window=WINDOW, fixtures=0):
    """
    The table's state around sample `index` by majority over +/- window samples (the video loops,
    so the window wraps around). Returns ({"occupied": bool, "dishes": bool|None}, agreement 0..1).
    """
    count = len(series)
    picks = [series[(index + offset) % count].get(zone_id, {}) for offset in range(-window, window + 1)]
    seated = [p.get("people", 0) > 0 for p in picks]
    occupied = sum(seated) * 2 > len(picks)
    agreement = sum(1 for s in seated if s == occupied) / len(picks)
    dishes = None
    if dishes_supported:
        with_dishes = [p.get("dishes", 0) > fixtures for p in picks]  # beyond what the clean table holds
        dishes = sum(with_dishes) * 2 > len(picks)
        agreement = min(agreement, sum(1 for d in with_dishes if d == dishes) / len(picks))
    return {"occupied": occupied, "dishes": dishes}, round(agreement, 2)
