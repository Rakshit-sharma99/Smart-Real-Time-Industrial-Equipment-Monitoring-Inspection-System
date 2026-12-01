/* Live CCTV console: shows the latest picture several times a second and redraws the table zones once a second. */
(function () {
  "use strict";

  const page = document.getElementById("cctvConsole");
  if (!page) return;
  const RS = window.RestaurantSpy;
  const img = document.getElementById("cctvFrame");
  const overlay = document.getElementById("cctvOverlay");
  const labels = document.getElementById("cctvLabels");
  const message = document.getElementById("cctvMessage");
  const messageText = document.getElementById("cctvMessageText");
  const statusEl = document.getElementById("cctvStatus");
  const lastFrameEl = document.getElementById("cctvLastFrame");
  const detectorEl = document.getElementById("cctvDetector");
  const liveBadge = document.getElementById("cctvLiveBadge");
  const pauseButton = document.getElementById("cctvPause");
  const stage = document.getElementById("cctvStage");
  if (stage && stage.dataset.aspectRatio) {
    stage.style.aspectRatio = stage.dataset.aspectRatio;
  }
  // The same four states (and words) as the Floor screen.
  const FAMILY = {
    READY: "free", OCCUPIED: "seated", VACANT_NEEDS_CLEARING: "dirty", CLEANING_REQUIRED: "dirty",
    CLEANING_IN_PROGRESS: "dirty", RESERVED: "off", BLOCKED: "off", INACTIVE: "off",
  };
  const COLORS = { free: "#c4f22a", seated: "#7c9cff", dirty: "#ffab3d", off: "#9a9ea6" };  // bright enough to read on any video
  const WORDS = {
    READY: "Free", OCCUPIED: "Guests seated", VACANT_NEEDS_CLEARING: "Needs cleaning", CLEANING_REQUIRED: "Needs cleaning",
    CLEANING_IN_PROGRESS: "Being cleaned", RESERVED: "Reserved", BLOCKED: "Blocked", INACTIVE: "Inactive",
  };
  let paused = false;
  let lastFrameAt = null;
  let cameraStatus = null;

  function setStatus(state) {
    statusEl.textContent = state.status_label;
    statusEl.className = "cctv-status st-" + state.status.toLowerCase();
    if (liveBadge) {
      const receiving = state.status === "ONLINE" || state.status === "DEMO";
      liveBadge.classList.toggle("off", !receiving);
      liveBadge.classList.toggle("d-none", state.status === "DEMO");
      liveBadge.textContent = state.status === "ONLINE" ? "LIVE" : state.status === "UNKNOWN" ? "NOT STARTED" : "OFFLINE";
    }
    lastFrameAt = state.last_frame_at;
    cameraStatus = state.status;
    if (state.detector) {
      detectorEl.innerHTML = "Detector: " + escapeHtml(state.detector) + " · dishes " +
        (state.detects_dishes ? "detectable" : "<em>not detectable</em>");
    }
    const noFrame = !state.has_frame;
    message.classList.toggle("d-none", !noFrame);
    img.classList.toggle("d-none", noFrame);
    if (noFrame) {
      messageText.textContent = state.status === "OFFLINE"
        ? "Camera disconnected" + (state.last_error ? ": " + state.last_error : "") + ". Tables keep their last known state."
        : "Waiting for the first frame from the video worker.";
    }
  }

  function escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = text;
    return div.innerHTML;
  }

  // On the picture: a thin outline per table and one small chip (table + state). Everything else
  // (guests, dishes, waiter) is in the side list, so the video stays visible.
  function draw(state) {
    overlay.innerHTML = "";
    labels.innerHTML = "";
    const offline = cameraStatus === "OFFLINE" || cameraStatus === "UNKNOWN";
    state.zones.forEach(function (zone) {
      const family = offline ? "off" : (FAMILY[zone.status] || "off");
      const color = COLORS[family];
      const polygon = document.createElementNS("http://www.w3.org/2000/svg", "polygon");
      polygon.setAttribute("points", zone.points.map((p) => (p[0] * 1000) + "," + (p[1] * 1000)).join(" "));
      polygon.setAttribute("class", "zone st-" + family);
      polygon.setAttribute("fill", color);
      polygon.setAttribute("stroke", color);
      polygon.setAttribute("vector-effect", "non-scaling-stroke");
      overlay.appendChild(polygon);

      const xs = zone.points.map((p) => p[0]), ys = zone.points.map((p) => p[1]);
      const chip = document.createElement("div");
      chip.className = "cctv-chip st-" + family;
      chip.style.left = (Math.min.apply(null, xs) * 100) + "%";
      chip.style.top = (Math.min.apply(null, ys) * 100) + "%";
      const word = (WORDS[zone.status] || zone.status_label || "") + (offline ? " (last known)" : "");
      chip.innerHTML = '<span class="dot" aria-hidden="true"></span><strong>' + escapeHtml(zone.table) + "</strong>" +
        "<span>" + escapeHtml(word) + "</span>";
      labels.appendChild(chip);
    });
    showCounts(state);

    // Update KPI summary numbers
    const kpiCap = document.getElementById("kpiCapacity");
    if (kpiCap && state.total_restaurant_capacity !== undefined) {
      // The restaurant's real tables, not YOLO's guess (which counts stray chairs and shapes as tables).
      kpiCap.textContent = state.total_restaurant_capacity + " seats";
    }
    const kpiOcc = document.getElementById("kpiOccupied");
    if (kpiOcc && state.occupied_seats !== undefined) {
      kpiOcc.textContent = state.occupied_seats + " seats";
    }
    const kpiAvail = document.getElementById("kpiAvailable");
    if (kpiAvail && state.available_seats !== undefined) {
      kpiAvail.textContent = state.available_seats + " seats";
    }
    const kpiTabs = document.getElementById("kpiTables");
    if (kpiTabs && state.total_tables_count !== undefined) {
      kpiTabs.textContent = state.total_tables_count;
    }
  }

  // Live counts in the side list ("3 guests · 2 dishes"), next to each table's state.
  let lastState = null;
  function showCounts(state) {
    lastState = state;
    state.zones.forEach(function (zone) {
      const el = document.querySelector('[data-live-counts="' + zone.table + '"]');
      if (!el) return;
      const parts = [];
      if (zone.people !== null && zone.people !== undefined) parts.push(zone.people + (zone.people === 1 ? " guest" : " guests"));
      if (zone.standing) parts.push(zone.standing + " standing");
      if (zone.dishes) parts.push(zone.dishes + (zone.dishes === 1 ? " dish" : " dishes"));
      el.textContent = parts.length ? parts.join(" · ") : "";
    });
  }
  document.addEventListener("rs:updated", function () { if (lastState) showCounts(lastState); });

  // Labels on / off (remembered on this device).
  const labelsButton = document.getElementById("cctvLabelsToggle");
  function setLabels(on) {
    stage.classList.toggle("labels-off", !on);
    if (labelsButton) labelsButton.setAttribute("aria-pressed", String(on));
    try { localStorage.setItem("cctv-labels", on ? "on" : "off"); } catch (e) { /* storage unavailable */ }
  }
  if (labelsButton) {
    let initial = true;
    try { initial = localStorage.getItem("cctv-labels") !== "off"; } catch (e) { /* storage unavailable */ }
    setLabels(initial);
    labelsButton.addEventListener("click", function () { setLabels(stage.classList.contains("labels-off")); });
  }

  function tickClock() {
    if (!lastFrameAt) { lastFrameEl.textContent = "No frame received yet"; return; }
    const seconds = Math.max(0, Math.round((Date.now() - new Date(lastFrameAt).getTime()) / 1000));
    if (cameraStatus === "OFFLINE") {
      const when = new Date(lastFrameAt);
      lastFrameEl.innerHTML = '<span class="cctv-offline-for">Offline for ' + (seconds < 60 ? seconds + " s" : RS.formatMinutes(seconds / 60)) + "</span> · last frame " +
        when.toLocaleString([], { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
      return;
    }
    lastFrameEl.textContent = "Last frame: " + (seconds < 2 ? "just now" : seconds < 60 ? seconds + " s ago" : RS.formatMinutes(seconds / 60) + " ago");
  }

  // Demo cameras: the browser plays the video file itself (full frame rate) and keeps it in step with
  // the worker's playback clock, so the zones and states drawn on top match what is on screen.
  const video = document.getElementById("cctvVideo");
  let videoUrl = null;      // the camera's video URL once loaded
  let videoLoading = false;
  let clockOffset = 0;      // server clock minus browser clock, seconds
  let videoClock = null;    // {started_at, duration}

  function videoMode() { return !!(videoUrl && video && video.src); }

  function expectedVideoTime() {
    const now = Date.now() / 1000 + clockOffset;
    const d = videoClock.duration;
    return (((now - videoClock.started_at) % d) + d) % d;
  }

  function syncVideo() {
    if (!videoMode() || !videoClock || paused || !video.duration) return;
    const want = expectedVideoTime();
    let drift = Math.abs(video.currentTime - want);
    drift = Math.min(drift, videoClock.duration - drift);  // across the loop point
    if (drift > 0.35) video.currentTime = want;
    if (video.paused) video.play().catch(function () {});
  }

  async function setupVideo(info) {
    if (!video || videoLoading || videoUrl === info.url) return;
    videoLoading = true;
    try {
      // Load the whole (small) file once so seeking to the worker's position is instant.
      const blob = await fetch(info.url, { credentials: "same-origin" }).then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.blob();
      });
      video.src = URL.createObjectURL(blob);
      videoUrl = info.url;
      await new Promise(function (resolve) { video.addEventListener("loadedmetadata", resolve, { once: true }); });
      video.classList.remove("d-none");
      img.classList.add("d-none");
      syncVideo();
    } catch (err) {
      videoUrl = null;  // fall back to pictures
    } finally {
      videoLoading = false;
    }
  }

  function stopVideo() {
    if (!videoMode()) return;
    video.pause();
    URL.revokeObjectURL(video.src);
    video.removeAttribute("src");
    video.load();
    video.classList.add("d-none");
    videoUrl = null;
  }

  // Pictures: fetched about 6 times a second, each one fully loaded off-screen before it replaces the
  // visible one (no flicker), and never more than one request in flight (a slow network just lowers fps).
  const FRAME_INTERVAL = 160;
  let hasFrame = false;
  let frameBusy = false;
  function loadFrame() {
    if (paused || !hasFrame || frameBusy || document.hidden || videoMode()) return;
    frameBusy = true;
    const next = new Image();
    const done = function () { frameBusy = false; };
    next.onload = function () { img.src = next.src; done(); };
    next.onerror = done;
    next.src = page.dataset.frameUrl + "?t=" + Date.now();
  }

  async function refresh() {
    if (paused) return;
    try {
      const sentAt = Date.now();
      const state = await RS.api(page.dataset.stateUrl);
      setStatus(state);
      draw(state);
      hasFrame = state.has_frame;
      if (state.video && state.status !== "OFFLINE") {
        clockOffset = state.server_time - (sentAt + Date.now()) / 2000;
        videoClock = { started_at: state.video.started_at, duration: state.video.duration };
        if (videoMode()) {
          img.classList.add("d-none");
          video.classList.remove("d-none");
          syncVideo();
        } else {
          setupVideo(state.video);
        }
      } else {
        stopVideo();
      }
      if (hasFrame && !videoMode() && !img.getAttribute("src")) loadFrame();
    } catch (err) {
      statusEl.textContent = "Server unreachable";
      statusEl.className = "cctv-status st-offline";
    }
  }

  const autoBtn = document.getElementById("cctvAutoDetect");
  if (autoBtn) {
    autoBtn.addEventListener("click", async function () {
      if (!confirm("Scan the camera picture for tables? Zones it finds replace the matching tables' zones.")) return;
      autoBtn.disabled = true;
      const originalText = autoBtn.innerHTML;
      autoBtn.innerHTML = '<span class="spinner-border spinner-border-sm" role="status"></span> Scanning...';
      try {
        const resp = await RS.api(autoBtn.dataset.url, { method: "POST" });
        if (resp.status === "ok") {
          alert(`Success! Auto-detected ${resp.tables_detected} table(s) with total capacity of ${resp.total_capacity} seats.`);
        } else {
          alert(resp.message || "No tables detected.");
        }
        refresh();
      } catch (err) {
        alert("Auto-detection failed: " + (err.message || err));
      } finally {
        autoBtn.disabled = false;
        autoBtn.innerHTML = originalText;
      }
    });
  }

  pauseButton.addEventListener("click", function () {
    paused = !paused;
    pauseButton.setAttribute("aria-pressed", String(paused));
    pauseButton.innerHTML = paused
      ? '<i class="bi bi-play-fill" aria-hidden="true"></i> Resume'
      : '<i class="bi bi-pause-fill" aria-hidden="true"></i> Pause';
    if (paused && videoMode()) video.pause();
    if (!paused) refresh();
  });
  document.getElementById("cctvFullscreen").addEventListener("click", function () {
    if (document.fullscreenElement) document.exitFullscreen();
    else if (stage.requestFullscreen) stage.requestFullscreen();
  });

  refresh();
  setInterval(refresh, 500);  // table states and labels
  setInterval(loadFrame, FRAME_INTERVAL);  // the picture
  setInterval(tickClock, 1000);
})();
