# RestaurantSpy

**Live CCTV-based restaurant table monitoring.** A Django web app that watches the dining room through its cameras, knows which tables are occupied, vacant or waiting to be cleaned, sends waiters to clean them, and keeps the booking desk in sync with the floor in real time.

A customer leaves Table 12. A waiter (or a camera service) records that the table is empty but still has dishes on it, so it shows **Vacant – needs clearing** on every screen at once. The manager assigns a cleaning task; the waiter sees it on their phone, starts it (the table shows **Cleaning in progress**), clears and cleans, and confirms the table check. Only when the check says the table is clear, clean, arranged and ready does it become **Ready**, and at that moment the receptionist at the entrance sees Table 12 free and can seat the next guests or book it.

> **What the camera can and cannot do.** The video worker reads real streams (RTSP/IP cameras, webcams, or a demo video file) with OpenCV and runs a detector on every sample. Out of the box that is OpenCV's built-in HOG **people** detector, so cameras decide **occupancy**; dishes are detected only if you install a dish-capable model (`pip install ultralytics`, COCO tableware classes). No camera ever marks a table *Ready*: a waiter or manager confirms that. Everything the console shows is labelled LIVE, DEMO VIDEO, DISCONNECTED or "AI detection: not running"; nothing is faked.

This repository's `main` branch holds the previous product (EquipWatch, an equipment-monitoring system). RestaurantSpy was built from it on the `restaurantspy` branch; `docs/TRANSFORMATION.md` records the audit and what was reused.

| | |
|---|---|
| Stack | Python 3.11–3.13, Django 5.2 LTS, Django REST Framework, Channels 4 + Daphne 4, SQLite (WAL), ReportLab, Pillow, qrcode |
| Front end | Server-rendered Django templates, Bootstrap 5.3, Bootstrap Icons, Chart.js 4, html5-qrcode 2.3.8 (CDN, pinned, with SRI) |
| Runs on | Windows from VS Code, with no paid services, Redis, Docker or Node |

---

## 1. Setup

Prerequisites: Python 3.11–3.13 (`py --version`), VS Code with the Python extension, internet access for the CDN files.

```powershell
py -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
python manage.py seed_demo
```

Edit `.env`: set `SECRET_KEY` (generate with `python -c "import secrets; print(secrets.token_urlsafe(50))"`), `DETECTION_API_TOKEN` (any secret), and `SITE_BASE_URL` / `ALLOWED_HOSTS` / `CSRF_TRUSTED_ORIGINS` with your LAN IP if phones will use the app. The database file is `restaurantspy.sqlite3` (so it never collides with the `main` branch's `db.sqlite3`).

Optional: `python manage.py createsuperuser` for `/admin/` (superusers only).

## 2. Running

```powershell
python manage.py runserver        # or the VS Code task "Run server"
```

Open <http://127.0.0.1:8000>. Ctrl+C stops it. The server handles pages, the API and WebSockets (Daphne).

For Live CCTV, run the **video worker** in a second terminal (VS Code task "Run camera worker"):

```powershell
python manage.py run_cameras            # all active cameras; --camera ID for one; --once to test
```

It never runs inside a web request: it reads the cameras, runs the detector every few seconds, smooths the result over time and posts frames + results to the server. Stop it with Ctrl+C; while it is stopped the console says DISCONNECTED and no table changes.

### Demo accounts (`python manage.py seed_demo`, DEBUG only; `--reset` wipes and recreates)

Two restaurants, each built from its own CCTV video in `cctv/demo/` (6 four-seat tables each, T1–T3 at the back and T4–T6 at the front, left to right, and the 2 staff seen in the video). Nothing is invented: no past bookings, tasks or inspections. Every figure (live floor, tables seated, time guests stay, time to clear, peak hours, staffing plan, queue wait estimates) comes from what the cameras record as the videos play; `python manage.py seed_demo --clear-history` starts that record again from zero. Each restaurant's "Main hall" camera plays its video in a loop with one zone per table; start `run_cameras` and the cameras drive the live floors. Password for all: `DEMO_PASSWORD` from `.env` (default `RestaurantSpy@2026`).

| Restaurant | Video | What happens in it |
|---|---|---|
| **The Copper Fork** | `restaurant_cctv.mp4` (43 s, real ceiling camera) | Opens empty before service; a couple sits at T3, a group of four at T4 |
| **The Corner Kitchen** | `restaurant_6tables.mp4` (10 s, AI-generated) | Busy: guests leave dishes at T6 and T2, a waiter clears T2, T4 waits to be cleared, guests sit at T5 |

| Account | Role | Restaurant · tables |
|---|---|---|
| `manager_demo` (Meera) | Manager | Runs **both**: switch between them at the top of the **Cameras** page (the whole app follows: floor, tasks, reports) |
| `waiter_demo` (Wasim), `waiter2_demo` (Wren) | Waiters | Copper Fork · Wasim T1, T4, T5 · Wren T2, T3, T6 |
| `reception_demo` (Riya), `reception2_demo` (Rohan) | Receptionists | Copper Fork |
| `waiter3_demo` (Kabir), `waiter4_demo` (Kiran) | Waiters | Corner Kitchen · Kabir T1, T2, T4 · Kiran T3, T5, T6 |
| `reception3_demo` (Neha) | Receptionist | Corner Kitchen |

A manager runs more restaurants through *Also manages* on their staff profile (Django admin); the restaurant switcher appears only for managers with more than one.

On Live CCTV a demo video plays in the browser at full frame rate. The worker analyses a recorded video once ahead (about a minute on a CPU, cached in `media/cctv_cache/`) and then publishes every table's state at the moment the video shows it. Live cameras show pictures several times a second and confirm changes over a few samples.

**How the camera decides** (`cctv/analysis.py`, `cctv/timeline.py`):
- Only **seated** people occupy a table. A person whose head is well above the table area (a waiter wiping or serving, someone walking past or just arriving) is counted as *standing*.
- Guests who leave dishes make the table **Needs cleaning**; once someone has come and cleared it, it shows **Cleaning required** until a waiter or manager confirms it **Ready**. Dishes don't vanish by themselves (a missed detection keeps the table dirty) and don't appear on a clean table nobody sat at (a napkin holder is not a cup).
- A "seated" shorter than 2 s (someone bending over) is ignored.

**Service alerts:**
- **No waiter yet:** guests seated for `waiter_response_minutes` (default 5, in Settings) and the camera hasn't seen anyone standing at the table (or no staff check): the table's waiter and the managers are alerted once, the table card turns red ("No waiter yet") and the manager's *Needs you now* gets a one-tap **Call** button.
- **Needs cleaning:** the table's waiter is alerted the moment guests leave dishes.
- Urgent alerts beep, vibrate on phones and pop up in red on every open screen of the right person; with the tab in the background, a system notification appears where the browser allows it (HTTPS or localhost). Real push to a locked phone needs the app served over HTTPS and is not set up.

**Door queue:** *+ Queue* on the Floor adds waiting parties. Each one is quoted the table that frees up first for its size, predicted from how long each group has been eating against how long groups usually stay here (median of the last 30 days) plus the usual reset time; *Seat at T3* appears as soon as it is free.

**Staffing plan:** Reports show how busy each hour of each weekday is and, per weekday and shift (lunch / dinner), how many waiters the busiest hour needs at `tables_per_waiter` busy tables each (Settings).

## 3. The three roles

Each role has its own short menu. Manager: **Overview, Live CCTV, Tables, Waiter Tasks, Reservations, Staff, Settings**. Waiter: **My tasks, Scan table QR, Settings**. Receptionist: **Booking desk, Reservations, Settings**. Table checks, QR codes and history live on each table's page; reports are a link on the Overview; notifications are the bell.

| Action | Manager | Waiter | Receptionist |
|---|---|---|---|
| Floor view, table details, notifications, own profile | ✓ | ✓ | ✓ |
| Create / edit / deactivate / block tables, override a table's state (audited), assign responsible waiters | ✓ | ✗ | ✗ |
| Inspect a table | any table | own tables, unassigned tables, tables of own tasks | ✗ |
| Create, assign, reassign, re-prioritise waiter tasks | ✓ | ✗ | ✗ |
| Accept / start / progress-note / complete tasks | ✓ | own tasks | ✗ |
| See customer names and phone numbers | ✓ | ✗ | ✓ |
| Booking desk, create / update / cancel reservations, seat walk-ins | ✓ | ✗ | ✓ |
| Staff management, restaurant settings, sections, reports and PDFs | ✓ | ✗ | ✗ |
| QR codes: view / download / print | ✓ / ✓ / ✓ | view | view |

Every rule is enforced on the server (role checks plus restaurant scoping on every query). Hidden buttons are a convenience, not the protection: a waiter opening `/tasks/` gets **403**, another restaurant's table gives **404**.

## 4. Table state

A table stores only facts: `is_occupied`, `cleanliness` (clean / dishes on table / needs cleaning), `is_blocked`, `is_active`. The displayed status is computed, in this priority order:

`Blocked` → `Occupied` → `Cleaning in progress` (a task is in progress) → `Vacant – needs clearing` → `Cleaning required` → `Reserved` (a booking holds the table now) → `Ready`

A vacant table with dishes on it is never Ready. Every change goes through `tables.services`, which locks the row, writes a `TableStatusHistory` audit row, sends notifications and publishes a real-time event after the transaction commits.

**Inspections** answer seven questions (customers seated, plates, glasses, leftovers, surface clean, chairs arranged, ready for next). Contradictions are rejected (a table cannot be "ready" with plates on it). Completing a waiter task records the same check, so the table becomes Ready only when the waiter confirms it really is.

**Camera detections** (`POST /api/v1/detections/`, token auth) can report people and dishes. They are stored always and applied only above `DETECTION_MIN_CONFIDENCE` (0.6). A camera can never declare a table clean: dishes gone moves the table to *Cleaning required*, and a person confirms Ready. Try it with the server running:

```powershell
python manage.py send_test_detection --table 4 --people 0 --dishes 1
```

**Reservations** occupy a time slot `[start, end)` on one table (default 90 minutes). Two active bookings of the same table can never overlap; the check and the insert run in one locked transaction, and the API answers **409** on a conflict. A future booking does not block the table now: it shows as *Reserved* only during the hold window (30 minutes before the start, until the end). Statuses: Pending → Confirmed → Arrived → Seated → Completed, plus Cancelled and No show. Seating needs a clean table; "Guests left" marks it for clearing. An inspection that finds the table empty also completes its seated booking.

**Waiter tasks** (`WT-0001`…): Open → Assigned → In progress → Completed, with accept, progress notes, reassignment and priority changes; every action is logged in `WaiterTaskHistory`. Deadlines default to the restaurant's cleaning deadline; overdue tasks notify managers and the waiter once (checked when dashboards refresh, or via `python manage.py check_overdue_tasks` from a scheduler).

## 5. Live CCTV

**Settings > Cameras & AI** holds the cameras: name, source (`rtsp://user:pass@host/stream`, an `http(s)://` URL, a webcam index such as `0`, or a video file path = **demo**), detection interval, minimum confidence and how many consecutive samples must agree before a table changes. Credentials are stored on the server and shown masked everywhere.

**Live CCTV** (managers) shows the latest frame at about one frame per second with every table zone drawn over it and labelled with table number, shape icon (`○` Circular / `□` Rectangular), seating capacity, live status, and assigned waiter name (`🧑‍🍳 Waiter: Name`), plus counts for people and dishes. A live top KPI banner displays **Room Capacity**, **Seats Occupied**, **Seats Available**, and **Monitored Tables**. Features camera picker, pause, full screen, last-frame time, detector name, and status (LIVE, DEMO VIDEO, DISCONNECTED).

**AI Auto-Floor Calibration & Zone Detection**:
Instead of manually drawing polygons, the system uses YOLO instance segmentation to automatically detect dining tables and generate precise boundary polygons.
- **Table Shape Classification**: Geometric analysis computes the circularity index ($C = \frac{4\pi \cdot \text{Area}}{\text{Perimeter}^2}$) and vertex approximation to distinguish **circular tables** ($C \ge 0.82$) from **rectangular tables** ($C < 0.82$).
- **Chair Proximity & Seating Capacity**: Detects chairs in the frame, maps them to the nearest table via expanded buffer zones, and computes individual table capacities (e.g., 2, 4, 6 seats) as well as the aggregate total room capacity.
- **One-Click Auto-Detection**: Click **Auto-Detect Tables (AI)** on the Live CCTV console or Zone Editor, or run via CLI:
  ```powershell
  python manage.py auto_detect_tables --camera 1
  ```

**Table zones (Manual Adjustment)**: on the camera's picture, you can still manually adjust or create custom polygonal zones. Zones are stored per camera in normalised coordinates, so they survive restarts and resolution changes.

**How a detection becomes a table status** (`cctv/analysis.py`, `cctv/services.py`, `inspections/services.py`):

1. The worker grabs a frame and runs the detector (`detect_scene`), detecting tables, chairs, people, and tableware.
2. A zone's observation (occupied? dishes?) must repeat for `frames_to_confirm` samples before it is published, filtering out passing pedestrians or brief occlusions.
3. State transitions reflect automatically in real-time:
   - **Customer Seated** $\rightarrow$ **Occupied** (blocks new bookings from taking the table, shows assigned waiter).
   - **Dishes / Leftovers remaining** $\rightarrow$ **Clean the table / Needs clearing** (dispatches a cleaning alert notification to the assigned waiter).
   - **Guests leave, no dishes seen** $\rightarrow$ **Cleaning required**. The camera never marks a table clean: a waiter or manager confirms **Ready** with a table check or by completing the cleaning task, and receptionist and manager screens update over WebSockets.
4. If the stream drops, the worker reports DISCONNECTED and tables keep their last known state until a person or a reconnected camera says otherwise. Managers can always override, with a reason, and the audit log records the source of every change (camera, staff check, task, booking, override).

## 6. Real-time synchronisation

Pages mark the parts that must stay current as *live fragments*. A WebSocket (`ws/live/`, session-authenticated, scoped to the user's restaurant, role and person) delivers small events such as `{"type": "table.changed", "topics": ["tables"]}`; the browser then re-fetches those fragments from ordinary permission-checked views, so the socket never carries customer data to someone who may not see it. Events carry an id, so duplicates are dropped, and an older response never overwrites a newer one.

If the socket fails, the fragments are polled every 10 s and the top bar shows **Live updates: polling**; the socket is retried with back-off. Test it with DevTools → Network → WS, or add `?transport=poll` to any URL, or run `RestaurantSpy.live.close()` in the console.

## 7. QR codes

Every table has a QR code encoding `{SITE_BASE_URL}/t/<public uuid>/`. Opening it requires a staff login of the same restaurant: staff who may inspect go straight to the inspection form, others to the table page. Holding a QR code grants nothing. Managers download single PNGs or print a sheet (**Tables & QR codes**). The scanner page (**Scan table QR**) uses the camera, a photo of the code, or the typed table number.

Camera notes: the live camera works on `http://localhost` and `https://`. On a phone using the PC's LAN address (plain http), browsers block the camera; use "Scan from photo" or type the table number.

## 8. Reports

**Reports** (managers) shows a 1–31 day period: parties and guests seated, walk-ins, cancellations, no-shows, average reservation waiting time, cleaning tasks, average cleaning and response time, late tasks, inspections, per-waiter statistics, a daily summary with weekly totals, peak occupancy per hour and inspections by source. Each figure is tagged **Measured** (timed or counted from recorded events) or **Estimate** (table utilisation, with its assumption printed). PDF export: the operations report and a per-table history (inspections, audit log, tasks, bookings).

## 9. API (`/api/v1/`)

| Method | Path | Who |
|---|---|---|
| POST | `detections/` | any camera/vision service: one table result (`Authorization: Token <DETECTION_API_TOKEN>`, 120/min) |
| POST | `cameras/<id>/frame/` and `cameras/<id>/status/` | the video worker: latest frame + zone results, or a lost stream |
| GET | `floor/` | staff |
| GET | `tables/lookup/?q=T12` | staff |
| GET | `reservations/availability/?start_at=…&guests=4` | manager, receptionist |
| POST | `reservations/` | manager, receptionist (30/min, 409 on conflict) |
| GET | `notifications/` · POST `notifications/read/` | staff |

Browser calls use the session cookie plus the CSRF token. Errors are always `{"error": "...", "details": {...}}`.

## 10. Security

Session auth (HttpOnly cookies, 8 h), CSRF on every form and API POST, login lock-out after 5 failed attempts per username and IP (15 minutes), role checks and restaurant scoping on every view and WebSocket, object-level checks (own tasks, inspectable tables), input validation in forms and services, photo uploads validated with Pillow (JPEG/PNG/WebP, 5 MB, EXIF stripped, UUID file names, served only through a permission-checked view), audit logs for tables, tasks and reservations, locked transactions for booking and task completion, DRF throttling on the detection and booking endpoints, custom 403/404/500 pages, logs in `logs/app.log`.

## 11. Testing

```powershell
python manage.py test          # 80 tests
```

CCTV (`cctv/tests.py`): zone matching, temporal smoothing, the detector interface on a real frame, the worker API (token, JPEG validation, confirmed changes to table status, offline never changes tables), zone editor validation, camera settings, manager-only console. Business rules (`tables/tests_state.py`): status priority, inspections, camera detections, task workflow and permissions, reservation conflicts, time-based availability, hold window, cancellation, seating rules. Pages and APIs (`core/tests.py`): role matrix for all three roles, login lock-out, the complete Table 12 story through the real pages, overrides and audit log, history after deactivation, booking and double booking, customer-data isolation, detection token, floor and lookup APIs, CSRF, WebSocket groups (anonymous rejected; events reach the right restaurant and roles), seed command, PWA files.

The 16 acceptance items from the specification were also run in three live browsers (manager, waiter, receptionist) against the dev server; all pass. The script is `docs/acceptance_walkthrough.py` (needs Playwright and Edge; run with the server on port 8765 after `seed_demo --reset`).

## 12. Troubleshooting

| Problem | Fix |
|---|---|
| PowerShell blocks `activate` | `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once, or call `.venv\Scripts\python.exe manage.py …` directly (the VS Code tasks do). |
| Port 8000 in use | `netstat -ano \| findstr :8000`, close the owner, or `python manage.py runserver 8001` (add the origin to `CSRF_TRUSTED_ORIGINS`). |
| "database is locked" | WAL mode with a 20 s timeout is on; close DB browser tools and run a single server. |
| Live dot stays amber ("polling") | `daphne` must be first in `INSTALLED_APPS` (it is); check the terminal says *Starting ASGI/Daphne*; check the host is in `ALLOWED_HOSTS`. |
| Camera blocked | Allow it in the site settings, close other apps using it, or scan from a photo / type the table number. |
| Live CCTV says "Waiting for the first frame" | Start `python manage.py run_cameras`; check its terminal for "Cannot open the video source" (wrong URL or index, or the camera is used by another app). |
| Console says DISCONNECTED | The worker stopped or the stream dropped; tables are unchanged. Fix the source and restart the worker. |
| Zero people detected although someone sits at the table | The built-in HOG detector needs the whole body roughly upright and well lit; a top-down or far camera may miss seated people. Lower *minimum confidence*, move the camera, or install `ultralytics` for a stronger model. |
| Detection client says token rejected | Server and client read the same `.env`; restart the server after editing it. |

## 13. Production notes

`DEBUG=False` with a real `SECRET_KEY` (the app refuses to start without one), HTTPS with secure cookies and HSTS, PostgreSQL, the Redis channel layer (`channels-redis`) for several server processes, `collectstatic` behind Nginx/WhiteNoise, private object storage for photos, a scheduler for `check_overdue_tasks`, run the video worker as a service (one per camera group) with a GPU-capable detector, and keep camera credentials in a secrets store.

## 13a. Deploying to Render (free)

`render.yaml` sets up one free web service and one free PostgreSQL database. In Render: **New > Blueprint**, pick this repository, enter a `DEMO_PASSWORD`, and apply. The service installs `requirements-render.txt` (no PyTorch: too big for the free plan), then `scripts/render_start.sh` migrates, runs `seed_demo` (allowed by `ALLOW_DEMO_SEED=true`), starts the camera worker in the background and serves the site with Daphne.

On the server the worker runs with `CCTV_REPLAY_ONLY=true`: the demo videos are replayed from the analyses shipped next to them (`cctv/demo/*.timeline.json`, made once with YOLO), so the tables change exactly as they do locally. Live cameras and the *Auto-Detect Tables (AI)* button need the AI model and only work on a machine with `requirements.txt` installed. After changing a demo video, run `run_cameras` locally once and copy the new file from `media/cctv_cache/` to `cctv/demo/<video name>.timeline.json`.

Free-plan limits: the service sleeps after 15 minutes without visitors (the first visit then takes about a minute), and Render's free database expires after 30 days.

## 14. Layout

```
config/          settings, urls, api_urls, asgi, wsgi
core/            layout, permissions, middleware (request.restaurant), realtime bus + consumer, manager dashboard, PWA, seed_demo
accounts/        StaffProfile (role, restaurant), login with lock-out, staff management
tables/          Restaurant, sections, tables, status rule + audit log, floor views, QR codes
inspections/     table inspections, photos, detection API, scanner page
tasks/           waiter tasks, transition table, history, waiter dashboard
reservations/    bookings, availability, booking desk, APIs
notifications/   in-app notifications
cctv/            cameras, table zones, detector layer, video worker (run_cameras), live console, zone editor
reports/         analytics (measured vs estimate) and PDFs
templates/       base layout, partials/, one folder per app   static/  css, js, icons
docs/            TRANSFORMATION.md (audit, plan, decisions, acceptance run)
```

<!-- Backdating demo: this comment was committed with its date set to 2026-11-28. -->
