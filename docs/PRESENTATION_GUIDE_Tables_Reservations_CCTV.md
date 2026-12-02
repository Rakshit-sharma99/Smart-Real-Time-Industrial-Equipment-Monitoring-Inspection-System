# RestaurantSpy – Presentation Guide (Hinglish)

**Mera part:** Templates · Tables · Reservations · Live CCTV integration (video kaise aata hai, AI kaise detect karta hai)

Is guide ko top se bottom padho. Har section me pehle **"simple bhasha me"** samjhaya hai, phir **kaunsi file, kaunsa function**, phir **syllabus ka kaunsa topic** isse cover hota hai. Last me **demo script** aur **viva questions** hain.

> File links clickable hain (VS Code / Claude app me). `file.py:42` ka matlab hai: us file ki line 42.

---

## 0. Ek line me project

RestaurantSpy ek **Django web app** hai jo restaurant ke **CCTV camera** se dekhta hai ki kaunsi table pe guests baithe hain, kaunsi table pe jhoothe bartan (dishes) pade hain, aur kaunsi table free hai. Ye sab **live** har staff ki screen pe dikhta hai. Saath me **booking (reservation)** aur **door queue** bhi manage hoti hai.

```
CCTV video ──► run_cameras (AI: YOLO) ──► API /api/v1/cameras/<id>/frame/ ──► Database (table state)
                                                                                  │
Browser (Floor / Live CCTV page) ◄── WebSocket "table changed" ◄──────────────────┘
```

---

## 1. Project ka structure (sirf mere hisse ki files)

| Folder / File | Kya hai (simple bhasha) |
|---|---|
| [config/settings.py](../config/settings.py) | Poore project ki settings: apps, database, login URL, CSRF, sessions |
| [config/urls.py](../config/urls.py) | Main URL list – kaunsa URL kaunsi app me jaayega |
| [config/api_urls.py](../config/api_urls.py) | JSON API ke URLs (camera worker yahin data bhejta hai) |
| **tables/** | Restaurant, Section, Table, table ka status aur history |
| **reservations/** | Booking, walk-in, door queue (waitlist) |
| **cctv/** | Camera, table zones, AI detection, video worker |
| **templates/** | Saare HTML pages (Django Template Language) |
| [static/js/cctv.js](../static/js/cctv.js) | Live CCTV page: video chalana + table outlines draw karna |
| [static/js/zone_editor.js](../static/js/zone_editor.js) | Video pe table ka zone (polygon) draw karna |
| [static/js/live.js](../static/js/live.js) | WebSocket se live update lena |

Har Django app ke andar same pattern hai:

```
app/
  models.py     → database tables (ORM)
  views.py      → request aaya, kya karna hai, kaunsa page dikhana hai
  urls.py       → URL ↔ view mapping
  forms.py      → HTML forms + validation
  services.py   → asli business logic (views patle rakhe hain, logic yahan)
  admin.py      → Django Admin me model dikhana
  tests*.py     → automated tests
  migrations/   → database schema ke changes
```

**Teacher ko bolne layak point:** "Humne *fat services, thin views* pattern use kiya. View sirf request leta hai aur page dikhata hai; rules (jaise table kab Ready hogi) `services.py` me hain. Isse same logic camera, API aur web page teeno jagah reuse hota hai."

---

## 2. Syllabus Topic: **Models and Migrations and Django Admin**

### 2.1 Mere models (database tables)

**tables app** – [tables/models.py](../tables/models.py)

| Model | Line | Kya store karta hai |
|---|---|---|
| `Restaurant` | [:12](../tables/models.py) | Naam, opening hours, booking length, alert timings, `camera_marks_free` setting |
| `RestaurantSection` | [:67](../tables/models.py) | Restaurant ka area (Main hall, Terrace) |
| `RestaurantTable` | [:148](../tables/models.py) | Ek table: number, seats (`capacity`), `is_occupied`, `cleanliness`, `is_blocked`, assigned waiter, timers |
| `TableStatusHistory` | [:204](../tables/models.py) | Har change ka **audit log**: kab, kisne/kisne (camera/staff), purana → naya status |

**reservations app** – [reservations/models.py](../reservations/models.py)

| Model | Kya store karta hai |
|---|---|
| `Reservation` (line 53) | Booking: guest ka naam, phone, kitne log, `start_at`, `end_at`, status (Pending → Confirmed → Arrived → Seated → Completed / Cancelled / No-show) |
| `ReservationHistory` | Booking ke har status change ka log |
| `WaitlistEntry` | Door pe wait karne wale log (queue) |

**cctv app** – [cctv/models.py](../cctv/models.py)

| Model | Kya store karta hai |
|---|---|
| `Camera` (line 14) | Camera ka naam, source (RTSP URL / webcam number / video file), detection settings, live status |
| `TableZone` | Video ke andar ek table ka area (polygon points 0–1 ke beech) |

### 2.2 Foreign Keys (relations) – yeh zaroor bolna

```
Restaurant 1 ──── * RestaurantSection
Restaurant 1 ──── * RestaurantTable ──── * TableStatusHistory
RestaurantTable 1 ──── * Reservation ──── * ReservationHistory
Restaurant 1 ──── * Camera 1 ──── * TableZone * ──── 1 RestaurantTable
RestaurantTable * ──── 1 User (assigned_waiter)
```

Example (tables/models.py:149):
```python
restaurant = models.ForeignKey(Restaurant, on_delete=models.PROTECT, related_name="tables")
```
- `on_delete=PROTECT` → jis restaurant me tables hain usko galti se delete nahi kar sakte.
- `related_name="tables"` → ulta bhi access: `restaurant.tables.all()`.
- `assigned_waiter` me `on_delete=SET_NULL` → waiter delete ho to table bachegi, waiter khali ho jayega.

### 2.3 Constraints (database khud galat data rokta hai)

- `unique_table_number_per_restaurant` – ek restaurant me do "Table 5" nahi ho sakti ([tables/models.py:181](../tables/models.py))
- `one_zone_per_table_per_camera` – ek camera pe ek table ka ek hi zone ([cctv/models.py:126](../cctv/models.py))
- `reservation_ends_after_start` – booking ka end, start ke baad hi ([reservations/models.py:142](../reservations/models.py))

### 2.4 Status ko store nahi karte – calculate karte hain (important design point)

Table pe sirf **facts** store hote hain: `is_occupied`, `cleanliness`, `is_blocked`. Dikhne wala status (Free / Seated / Needs cleaning / Reserved / Blocked) har baar **calculate** hota hai – function `compute_status` ([tables/models.py:126](../tables/models.py)):

```
Blocked → Occupied → Cleaning in progress → Vacant (needs clearing) → Cleaning required → Reserved → Ready
(upar wala jeetta hai)
```

Isse kabhi galat combination nahi banta (jaise "free bhi aur jhoothe bartan bhi").

### 2.5 Migrations

Model badla → `makemigrations` → nayi file `migrations/` me → `migrate` se database update.

```powershell
.venv\Scripts\python.exe manage.py makemigrations
.venv\Scripts\python.exe manage.py migrate
.venv\Scripts\python.exe manage.py showmigrations tables
```

Example: humne `Restaurant` me "Cameras may mark a table free" setting add ki → file bani `tables/migrations/0006_camera_marks_free.py`.

### 2.6 Django Shell se models explore karna (Insert / Update / Delete) – demo ke liye

```powershell
.venv\Scripts\python.exe manage.py shell
```
```python
from tables.models import Restaurant, RestaurantTable
r = Restaurant.objects.get(name="The Copper Fork")       # SELECT
r.tables.count()                                            # reverse FK
t = RestaurantTable.objects.get(restaurant=r, number=6)
t.capacity = 6; t.save()                                    # UPDATE
RestaurantTable.objects.filter(restaurant=r, is_occupied=True)   # WHERE
from reservations.models import Reservation
Reservation.objects.filter(table__restaurant=r).order_by("-start_at")[:5]   # JOIN via __
```

### 2.7 ORM ke advanced use (sir/ma'am impress karne wala)

[tables/services.py:71](../tables/services.py) `live_tables()` **ek hi query** me har table ke saath extra info jodta hai:
- `Exists(...)` → kya koi cleaning task chal raha hai?
- `Subquery(...)` → agli booking kab hai, kiske naam pe hai (`reserved_for`), kitne log.

Yani 6 tables ke liye 6×3 alag queries nahi, sirf 1 query. Isse **N+1 query problem** se bachte hain.

### 2.8 Django Admin

- `/admin/` pe sirf superuser jaa sakta hai.
- Registration: [tables/admin.py](../tables/admin.py), [reservations/admin.py](../reservations/admin.py), [cctv/admin.py](../cctv/admin.py)
- `@admin.register(Model)` + `list_display` (columns) + `TabularInline` (Camera ke andar uske zones, Restaurant ke andar sections).

### 2.9 Database configuration

[config/settings.py](../config/settings.py) me `_build_databases()`:
- Local PC: **SQLite** file `restaurantspy.sqlite3` (WAL mode, taaki ek saath kai staff save kar sakein).
- Live site (Render): env variable `DATABASE_URL` → **PostgreSQL** (via `dj-database-url`).

---

## 3. Syllabus Topic: **Views and URLs**

### 3.1 URL ka safar (request flow)

```
Browser: GET /floor/12/
   │
   ▼
config/urls.py     path("floor/", include("tables.urls"))      ← pehla hissa match
   │
   ▼
tables/urls.py     path("<int:pk>/", views.table_detail, name="detail")   ← pk=12
   │
   ▼
tables/views.py    table_detail(request, pk=12)  → database se table → template render
   │
   ▼
HTML response (status 200)  — ya table na mile to 404
```

### 3.2 Mere URLs

**tables** ([tables/urls.py](../tables/urls.py)) – prefix `/floor/`

| URL | View | Kaam |
|---|---|---|
| `/floor/` | `floor` | Saari tables ka floor |
| `/floor/<int:pk>/` | `table_detail` | Ek table ki detail + history |
| `/floor/<int:pk>/override/` | `override` (POST) | Manager haath se state badle (audit log ke saath) |
| `/floor/<int:pk>/block/` | `block` (POST) | Table block/unblock |
| `/floor/<int:pk>/qr.png` | `qr_png` | Table ka QR code image |
| `/t/<uuid:public_id>/` | `qr_redirect` | QR scan karne pe table pe le jaata hai |

**reservations** ([reservations/urls.py](../reservations/urls.py)) – prefix `/reservations/`

| URL | View | Kaam |
|---|---|---|
| `desk/` | `desk` | Receptionist ki screen (floor + booking) |
| `book/` | `book` (POST) | Nayi booking save |
| `walk-in/` | `walk_in` (POST) | Bina booking aaye guests ko table dena |
| `queue/add/`, `queue/<pk>/seat/`, `queue/<pk>/left/` | waitlist views | Door queue |
| `<int:pk>/status/` | `change_status` (POST) | Booking ka status badalna |

**cctv** ([cctv/urls.py](../cctv/urls.py)) – prefix `/cctv/`

| URL | View | Kaam |
|---|---|---|
| `/cctv/` , `camera/<pk>/` | `console` | Live CCTV page |
| `camera/<pk>/state/` | `console_state` | JSON: har table ki live state (browser har 0.5 s maangta hai) |
| `camera/<pk>/frame.jpg` | `frame` | Latest camera picture |
| `camera/<pk>/video/` | `video` | Demo video file stream |
| `camera/<pk>/zones/`, `zones/save/` | `zones`, `save_zones` | Zone editor |
| `camera/<pk>/auto-detect/` | `auto_detect_zones` | AI se tables dhoondo |
| `settings/new/`, `settings/<pk>/` | `camera_edit` | Camera add/edit (video upload bhi) |

### 3.3 URL params & converters
- `<int:pk>` → sirf number match, view ko `pk` milta hai.
- `<uuid:public_id>` → QR code me table ka secret UUID (number guess karke koi table nahi khol sakta).
- **Regular expressions:** Django me `re_path(r"^...$")` se regex URLs ban sakte hain. Humne simple `path()` converters use kiye kyunki wo zyada readable hain; regex ki zaroorat table dhoondhne me padi — [inspections/api.py](../inspections/api.py) `find_table()` me `re.search(r"([0-9a-fA-F-]{36})")` QR ka UUID nikaalta hai aur `re.fullmatch(r"[Tt]?(\d{1,4})")` se "12" ya "T12" dono samajh aate hain.
- `name="detail"` + `app_name="tables"` → template me `{% url 'tables:detail' t.pk %}` (URL hard-code nahi karte).

### 3.4 Request & Response types (kaunsa view kya lautata hai)

| Response | Kahan |
|---|---|
| `render(...)` → HTML | zyada tar pages |
| `redirect(...)` | form save ke baad (PRG pattern) |
| `JsonResponse` | `console_state`, `save_zones` |
| `FileResponse` | `video` (MP4 stream) |
| `HttpResponse(jpeg, content_type="image/jpeg")` | `frame` |
| DRF `Response(..., status=201)` | camera API |

### 3.5 Error handling
- `get_object_or_404(...)` → galat id ya **dusre restaurant ki** table → 404.
- Role check fail → `PermissionDenied` → 403 page ([templates/403.html](../templates/403.html)).
- `@require_POST` → GET se try karo to 405.
- Custom pages: [templates/404.html](../templates/404.html), [templates/500.html](../templates/500.html).
- API errors hamesha same shape: `{"error": "...", "details": {...}}` (`core/api.py` ka exception handler).

### 3.6 Decorators (security on every view)
- `@manager_required`, `@staff_required`, `@booking_staff_required` ([core/permissions.py](../core/permissions.py)) – role check + restaurant check.
- Example: waiter `/reservations/` khole → 403. Dusre restaurant ki table khole → 404.

---

## 4. Syllabus Topic: **Templates, Debugging and Testing**

### 4.1 Template inheritance (sabse important)

```
base.html                      ← sidebar, topbar, notices, JS/CSS (ek baar)
 ├── core/floor.html           {% extends "base.html" %} {% block content %}...{% endblock %}
 ├── cctv/console.html
 ├── reservations/list.html
 └── base_settings.html        ← settings ka layout (left menu)
       ├── core/restaurant_settings.html   {% extends "base_settings.html" %}
       ├── tables/manage.html
       └── cctv/camera_form.html
base_minimal.html              ← login page (bina sidebar)
```

- [templates/base.html](../templates/base.html) – `{% block content %}` aur `{% block scripts %}`
- [templates/base_settings.html](../templates/base_settings.html) – 2-level inheritance ka example: `settings_heading`, `settings_content` blocks

### 4.2 `{% include %}` – reusable pieces (partials)

| Partial | Kahan use hota hai |
|---|---|
| [partials/table_tile.html](../templates/partials/table_tile.html) | Har table ka card (floor, waiter screen) |
| [partials/sidebar.html](../templates/partials/sidebar.html), [topbar.html](../templates/partials/topbar.html) | Har page |
| [partials/status_badge.html](../templates/partials/status_badge.html) | Coloured status pill |
| [partials/form_field.html](../templates/partials/form_field.html) | Har form field + error |
| [core/_drawers.html](../templates/core/_drawers.html) | Walk-in / Queue / Booking drawers |

### 4.3 DTL – variables, for loop, if-else (table card example)

[templates/partials/table_tile.html](../templates/partials/table_tile.html):
```django
{% if t.state == "free" %}Free
{% elif t.state == "seated" %}Guests seated
{% elif t.status == "RESERVED" %}Reserved
{% else %}Blocked{% endif %}

{% if is_waiter_user %}Booked guests{% else %}{{ t.reserved_for }}{% endif %}   {# waiter ko guest ka naam nahi dikhta #}
{{ t.reserved_at|clock }} · {{ t.reserved_party }} guest{{ t.reserved_party|pluralize }}
```
Floor pe loop: `{% for t in floor_tables %}{% include "partials/table_tile.html" %}{% endfor %}`

### 4.4 Custom template tags & filters (apna banaya)

[core/templatetags/ui.py](../core/templatetags/ui.py) – `{% load ui %}`:
- Filters: `clock` (8:30 PM), `minutes_label` (1 h 5 min), `when`, `person`, `initials`, `status_tone`
- Tag: `{% help "walkin" %}` → chhota **"?"** button jo What / Why / How samjhata hai

### 4.5 Dynamic templates – page apne aap update kaise hota hai

- Page ke hisson pe `data-live-fragment="/floor/live/"` likha hai.
- Server WebSocket pe chhota sa message bhejta hai: "tables badle".
- [static/js/live.js](../static/js/live.js) wo URL dobara fetch karke sirf wahi hissa badal deta hai. Pura page reload nahi.
- WebSocket na chale to har 10 s polling (fallback).

### 4.6 Debugging
- `DEBUG=True` (.env) → error pe Django ka yellow debug page (traceback, variables).
- Logs: `logs/app.log` (settings me `LOGGING`).
- `manage.py shell` me data check karna (upar section 2.6).
- Camera worker ka terminal log: `[Main hall] 32.0s of video | Table 2 -> READY` – har decision dikhta hai.
- Browser DevTools → Network → `state/` JSON dekh sakte ho.

### 4.7 Testing
```powershell
.venv\Scripts\python.exe manage.py test            # saare tests (156)
.venv\Scripts\python.exe manage.py test cctv        # sirf CCTV (45)
.venv\Scripts\python.exe manage.py test tables      # tables + bookings (73)
```
Example tests (bolne layak):
- `cctv/tests.py` → `test_salt_and_a_qr_stand_on_the_table_are_not_dishes`, `test_floor_shows_only_tables_a_camera_watches`, `test_camera_from_an_uploaded_video`
- `tables/tests_state.py` → `test_double_booking_is_prevented`, `test_reserved_until_the_booked_guests_sit_down`, `test_reserved_card_names_the_guest_except_for_waiters`

---

## 5. Syllabus Topic: **Forms in Django**

### 5.1 GET vs POST – humare project me
- **GET** = sirf dekhna/search: booking drawer me "Find free tables" (`?date=...&time=...&guests=4`), report ki dates.
- **POST** = data badalna: booking save, walk-in, override, camera save. Saare POST views pe `@require_POST`.

### 5.2 Mere forms

| Form | File | Kya validate karta hai |
|---|---|---|
| `BookingForm`, `WalkInForm`, `WaitlistForm` | [reservations/forms.py](../reservations/forms.py) | Guests 1–30, phone format, sirf is restaurant ki (aur camera pe dikhne wali) tables |
| `TableForm` | [tables/forms.py](../tables/forms.py) | Table number restaurant me unique |
| `CameraForm` | [cctv/forms.py](../cctv/forms.py) | Naam unique, RTSP URL sahi, video file MP4/WebM ≤ 300 MB, path exist karta hai |

**Data validation 3 level pe:** form (`clean_...`) → model (`clean()`) → database constraint.

Example – [cctv/forms.py](../cctv/forms.py):
```python
def clean_video(self):            # ek field ka validation
def clean(self):                  # poore form ka validation (video diya ya source?)
def save(self, commit=True):      # upload file ko media/cctv_videos/ me save
```

### 5.3 CSRF (Cross Site Request Forgery)
- **Kya hai:** koi dusri website user ke browser se chupke se humare site pe POST na kar de.
- **Kaise roka:** har form me `{% csrf_token %}`; `CsrfViewMiddleware` (settings) check karta hai.
- JavaScript fetch me header `X-CSRFToken` ([static/js/app.js](../static/js/app.js) `RS.api`) – zone save, auto-detect.
- **Camera worker pe CSRF nahi**: wo browser nahi, machine hai; wo secret **token** bhejta hai (`Authorization: Token ...`), cookie nahi.

### 5.4 POST → Redirect → GET (PRG)
Booking save hone ke baad `redirect(...)` – taaki refresh dabane pe booking dobara na ban jaaye. Example: `camera_edit` save ke baad seedha zone editor pe redirect.

### 5.5 Double booking kaise roka (strong point)
[reservations/services.py](../reservations/services.py) `create_reservation()`:
1. `transaction.atomic()` shuru
2. `select_for_update()` se table ki row **lock**
3. `conflicts()` – usi time koi aur booking? → `BookingConflict` error (API pe 409)
4. Save
Do receptionist ek saath same table book karein → doosra wait karega, phir error milega.

---

## 6. Syllabus Topic: **Cookies, Sessions, Users and Authentication**

| Cheez | Kahan / kaise |
|---|---|
| Login / Logout URLs | `/accounts/login/`, `/accounts/logout/` – [accounts/views.py](../accounts/views.py) `LoginView` (Django ka built-in, extend kiya) |
| Har page pe login zaroori | `LoginRequiredMiddleware` (settings `MIDDLEWARE`) |
| Session cookie | 8 ghante (`SESSION_COOKIE_AGE`), `HttpOnly` (JavaScript nahi padh sakta) |
| Galat password 5 baar | 15 min lock (`cache` me counter) – `LoginView` |
| Roles | Manager / Waiter / Receptionist – `StaffProfile` (accounts app) |
| Request pe restaurant | [core/middleware.py](../core/middleware.py) `RestaurantMiddleware` → `request.role`, `request.restaurant` |
| **Session ka asli use (mere part me)** | Manager 2 restaurant chalata hai → switch karne pe `request.session[SESSION_RESTAURANT] = id` ([core/views.py](../core/views.py) `switch_restaurant`); `get_restaurant()` ([core/permissions.py](../core/permissions.py)) har request pe session se padhta hai |
| Light/Dark theme | Browser ki `localStorage` (cookie nahi) – per-browser yaad rehta hai |

---

## 7. ⭐ LIVE CCTV INTEGRATION – poora flow (mera main part)

### 7.1 Badi picture – 3 programs milke kaam karte hain

```
┌────────────────────┐        HTTP POST (token)        ┌─────────────────────┐
│ 1. CAMERA WORKER   │ ──────────────────────────────► │ 2. DJANGO SERVER    │
│ manage.py          │   /api/v1/cameras/7/frame/      │ (Daphne)            │
│   run_cameras      │   {zones, changes, frame}       │ cctv/api.py         │
│ OpenCV + YOLO (AI) │                                 │ → table state DB    │
└────────────────────┘                                 └──────────┬──────────┘
        ▲ video                                                   │ WebSocket
        │                                                         ▼
  CCTV / webcam / MP4                                  ┌─────────────────────┐
                                                       │ 3. BROWSER          │
                                                       │ cctv.js, live.js    │
                                                       │ video + outlines    │
                                                       └─────────────────────┘
```

**Kyun alag program?** AI heavy hai (1 frame = ~0.2–1 s). Agar web request me chalate to website slow ho jaati. Isliye worker alag process me chalta hai: `python manage.py run_cameras`.

### 7.2 Step 1 – Camera add karna
- Settings → Cameras & AI → Add a camera ([cctv/forms.py](../cctv/forms.py) `CameraForm`)
- Source 3 tarah ka: `rtsp://...` (IP camera), `0` (webcam), ya **video file upload**
- Save → seedha **Table zones** page

### 7.3 Step 2 – Table zones (video me kaunsi jagah kaunsi table)
- Zone = polygon, points **0 se 1** ke beech (normalised) → video ka size badle to bhi sahi rahe.
- Haath se: [templates/cctv/zones.html](../templates/cctv/zones.html) + [static/js/zone_editor.js](../static/js/zone_editor.js) → corners pe click → `POST zones/save/` (JSON)
- **AI se (Find tables with AI):** `auto_calibrate_zones()` [cctv/services.py](../cctv/services.py) →
  1. YOLO tables aur chairs dhoondhta hai
  2. Duplicate tables merge (`_merge_duplicate_tables`)
  3. Har chair apni sabse paas wali table ko (`_zones_around`) → zone = table + chairs, upar 15% extra (sir ke liye)
  4. Shape: circularity `4π·Area / Perimeter²` ≥ 0.82 → round, warna rectangular ([cctv/analysis.py](../cctv/analysis.py) `classify_table_shape`)
  5. Seats = chairs ginti
  6. Purane table numbers bachaye (`_match_tables`) – Table 1 Table 1 hi rahe

### 7.4 Step 3 – Worker video padhta hai
[cctv/management/commands/run_cameras.py](../cctv/management/commands/run_cameras.py)
- `Command.handle()` → saare active cameras ke liye ek `CameraRunner`
- **Har 10 s** camera list dobara padhta hai (`sync()`) → naya camera / delete / source change bina restart ke
- `claim_cameras()` → ek camera ek hi worker chalaye (local port lock), warna video do jagah se kudta
- `ApiClient.post()` → server ko JSON bhejta hai, `Authorization: Token <DETECTION_API_TOKEN>`

### 7.5 Step 4 – AI detection (YOLO)
[cctv/detectors.py](../cctv/detectors.py)

| Detector | Kab |
|---|---|
| `UltralyticsDetector` (YOLOv8n-seg, 1280 px) | `ultralytics` installed → **people + dishes + tables + chairs** |
| `HogPersonDetector` (OpenCV) | fallback → sirf people |
| `ReplayDetector` | live site (Render) pe, jahan AI model nahi – pehle se analyse kiya video replay |

Har detection = `Detection(label, box, confidence)`; dishes = cup, bowl, bottle, wine glass, fork, knife, spoon.

### 7.6 Step 5 – Kaun kis table pe hai? (`assign_to_zones`)
[cctv/analysis.py](../cctv/analysis.py) `assign_to_zones()`:
- Har person/dish ka ek **anchor point** → kis zone polygon ke andar? (`point_in_polygon` – ray casting)
- **Baitha hai ya khada?** Upar se camera – agar sir table zone ke upar 30% se zyada → **standing** (waiter / jaata hua aadmi) → table occupied nahi hoti.
  `HEAD_ABOVE_ZONE = 0.30`, `VERY_TALL = 1.4`
- Result per zone: `{"people", "standing", "dishes", "confidence"}`

### 7.7 Step 6 – Galti se bachna (smoothing + real-world rules)
**Live camera:** `ZoneTracker` ([cctv/analysis.py](../cctv/analysis.py))
- Naya state **3 baar lagataar** dikhe tabhi publish (`frames_to_confirm`) → ek kharab frame se kuch nahi badalta
- **Salt / QR stand dishes nahi:** saaf khaali table pe jo cheezein hamesha rehti hain, unki ginti yaad (`fixtures`) → sirf usse *zyada* cheezein = dishes (`dishes_from_count`)
- **Dishes apne aap gayab nahi hote:** guests dishes chhod gaye → "no dishes" tabhi maana jab koi (waiter) table pe aaya ho
- **Napkin holder rule:** jis table pe koi baitha hi nahi, us pe "dish" = napkin holder

**Recorded video:** [cctv/timeline.py](../cctv/timeline.py)
- Video **ek baar pehle hi poora** analyse (har 0.25 s) → cache `media/cctv_cache/*.json` (ya demo ke liye `cctv/demo/*.timeline.json`)
- `smoothed_state()` – aage-peeche ±2 samples ka majority vote
- `drop_short_sittings()` – 2 s se kam "baitha" = koi jhuka tha, guest nahi
- `zone_states()` – upar wale rules + table ke "usual items" (salt) seekhna
- Fayda: video ki picture aur table ka colour **bilkul ek saath** badalte hain

### 7.8 Step 7 – Server pe kya hota hai
[cctv/api.py](../cctv/api.py) `CameraFrameView.post()` →
1. Token check (`DetectionTokenAuthentication`), JPEG check
2. `services.store_frame` / `store_results` → latest picture + results **cache** me (DB me nahi – har second ka data)
3. `services.apply_zone_changes()` → har confirmed change pe
4. [inspections/services.py](../inspections/services.py) `record_detection()` – **asli faisla:**

| Camera ne dekha | Table ka naya state |
|---|---|
| Guests baithe | **Occupied** (+ agar booking thi to booking **Seated**) |
| Guests gaye, dishes dikhe | **Vacant – needs clearing** + waiter ko alert |
| Khaali, sirf usual items (salt/QR) | **Free** (setting "Cameras may mark a table free" ON) |
| Setting OFF + guests gaye | **Cleaning required** – waiter confirm karega |
| 1 min se kam "baitha", koi dish nahi | **Free hi rahe** (waiter jhuka tha) |

5. [tables/services.py](../tables/services.py) `change_table_state()` → row lock, facts update, **TableStatusHistory** me log, notifications, WebSocket event
6. Confidence `DETECTION_MIN_CONFIDENCE` (0.6) se kam → store hota hai par table nahi badalti

### 7.9 Step 8 – Browser me dikhna
[templates/cctv/console.html](../templates/cctv/console.html) + [static/js/cctv.js](../static/js/cctv.js)
- Har **0.5 s** `camera/<pk>/state/` (JSON) maangta hai
- Recorded video: browser **khud MP4 chalata hai** (smooth 25 fps); worker ne bataya video kab shuru hua (`video_started_at`) → `syncVideo` 0.35 s se zyada farak ho to seek
- SVG overlay pe har zone ka coloured outline + chip ("Table 3 · Guests seated")
- Upar cards: Seats in view / taken / free / tables watched – **sirf zone wali tables** ki ginti
- Live camera (RTSP): har ~0.15 s preview JPEG

### 7.10 Floor camera ke hisaab se
`on_floor()` ([tables/services.py](../tables/services.py)) – agar restaurant me camera zones hain to Floor pe **sirf wahi tables** jo camera dekh raha hai (counts, alerts, queue, walk-in choices bhi). Note dikhta hai: "5 more tables not seen by any camera".

---

## 8. ⭐ TABLES + RESERVATIONS – flow

### 8.1 Table ki life (ek shaam)
```
Free ──(guests baithe: camera/Seat button)──► Seated (timer chalta)
  ▲                                              │ (guests gaye)
  │                                              ▼
  └──(camera ne saaf dekha / waiter Done)── Needs cleaning ──(waiter task)── Cleaning in progress
```
Har badlav = `change_table_state()` + `TableStatusHistory` row (kaun, kab, kyun).

### 8.2 Booking ki life
```
New booking (drawer)  ──►  CONFIRMED  ──►  table "Reserved for Rahul · 9:00 PM · 4 guests"
                                              │ (aaj ki booking: book hote hi Reserved)
guests table pe baithe (camera)  ──►  SEATED (seat_arriving_booking)  ──►  table Occupied
guests uthe (camera)             ──►  COMPLETED (finish_seated_reservations) ──► table Needs cleaning / Free
```
- `hold_cutoff()` [tables/services.py](../tables/services.py) – aaj ki booking poore din table hold karti hai; kal ki booking aaj block nahi karti
- `seat_arriving_booking()` [reservations/services.py](../reservations/services.py) – booking time ke aas-paas (30 min pehle se end tak) baithe log = wahi guests. Dopahar 12 baje koi aur baith gaya to raat 9 ki booking waiting hi rehti hai.
- Waiter ko guest ka naam nahi dikhta (privacy)

### 8.3 Free table dhoondhna
`available_tables()` [reservations/services.py](../reservations/services.py): active + blocked nahi + seats ≥ guests + us time koi overlapping booking nahi; walk-in ke liye abhi **Ready** bhi. Chhoti table pehle (badi tables bade groups ke liye bachti hain).

### 8.4 Door queue
[reservations/waitlist.py](../reservations/waitlist.py) `plan()` / `forecast_tables()`: har baithi table ke liye "kitni der me free hogi" = log aam taur pe kitna baithte hain (camera history se median) − kitni der se baithe hain + cleaning time. Queue me har party ko pehli free hone wali table quote hoti hai.

---

## 9. Demo script (kal ke liye – 5 minute)

1. **Do terminals** start karo:
   ```powershell
   .venv\Scripts\python.exe manage.py runserver
   ```
   ```powershell
   .venv\Scripts\python.exe manage.py run_cameras
   ```
2. Browser: `http://127.0.0.1:8000` → manager se login
3. **Floor** dikhao: counts, table cards, "?" button dabake explanation
4. **Cameras** page: video + coloured outlines; worker terminal me log dikhao `Table 3 -> OCCUPIED`
5. **Table zones** → ek zone hatao → Floor pe wo table gayab, counts kam (camera = floor)
6. **New booking** aaj raat ki → table violet **"Reserved for ..."**
7. **Settings → Restaurant** → "Cameras may mark a table free" samjhao
8. **Admin** `/admin/` → Reservation list (Django Admin topic)
9. Terminal: `manage.py test cctv` → sab pass (Testing topic)
10. Shell me 2 ORM queries (Models topic)

---

## 10. Viva / sawaal-jawab (ready answers)

**Q: Worker alag kyun hai, view me AI kyun nahi chalaya?**
A: AI ek frame pe 0.2–1 s leta hai. View me chalate to har page slow ho jaata. Worker background me chalta hai aur sirf result API se bhejta hai.

**Q: Camera worker CSRF token kyun nahi bhejta?**
A: CSRF browser + cookie wale attack ke liye hai. Worker machine hai, cookie use nahi karta; wo secret `DETECTION_API_TOKEN` header me bhejta hai, jo `DetectionTokenAuthentication` check karta hai.

**Q: Waiter khada ho to table occupied kyun nahi hoti?**
A: `assign_to_zones` sir ki height zone ke top se compare karta hai. 30% se zyada upar = standing.

**Q: Salt shaker ko dish kyun nahi maana?**
A: Saaf khaali table pe jo cheezein hamesha dikhti hain, unki ginti yaad rakhte hain (`fixtures`). Sirf usse zyada cheezein dishes hain.

**Q: Ek hi table do log ek saath book karein to?**
A: `transaction.atomic()` + `select_for_update()` row lock + `conflicts()` check → doosre ko error (409).

**Q: Status DB me store kyun nahi?**
A: Facts store karte hain (occupied, cleanliness, blocked), status `compute_status()` se nikalta hai. Isse invalid combinations ban hi nahi sakte.

**Q: Page bina refresh kaise update hota hai?**
A: Django Channels WebSocket (`/ws/live/`) pe server "tables changed" bhejta hai; `live.js` sirf wo fragment dobara fetch karta hai. WebSocket fail → 10 s polling.

**Q: Recorded video aur colours sync kaise?**
A: Video ek baar pehle analyse (timeline cache). Worker batata hai video kab shuru hua; browser khud video chalata hai aur us clock se sync rehta hai.

**Q: Dusre restaurant ka data kaise chhupta hai?**
A: `RestaurantMiddleware` har request pe `request.restaurant` set karta hai; har query `restaurant=request.restaurant` se filter hoti hai; galat id → 404.

**Q: Zone points 0–1 me kyun?**
A: Normalised coordinates – camera resolution badle (720p → 1080p) to bhi zone sahi jagah rahe.

---

## 11. Ek nazar me – "kaunsi file kholu?" cheat sheet

| Sawaal | File |
|---|---|
| Table ke fields | `tables/models.py` |
| Table ka status kaise banta hai | `tables/models.py` `compute_status` |
| Table state kaise badalti hai + history | `tables/services.py` `change_table_state` |
| Floor pe kaunsi tables | `tables/services.py` `on_floor`, `core/floor.py` |
| Booking save + double booking rok | `reservations/services.py` `create_reservation` |
| Reserved kab tak | `tables/services.py` `hold_cutoff` |
| Booking auto-seated | `reservations/services.py` `seat_arriving_booking` |
| Camera form + video upload | `cctv/forms.py` |
| Camera API (worker → server) | `cctv/api.py` `CameraFrameView` |
| Camera ka faisla (free/dirty) | `inspections/services.py` `record_detection` |
| AI model | `cctv/detectors.py` |
| Person kis table pe / standing | `cctv/analysis.py` `assign_to_zones` |
| Smoothing + salt rule (live) | `cctv/analysis.py` `ZoneTracker` |
| Recorded video rules | `cctv/timeline.py` |
| Worker program | `cctv/management/commands/run_cameras.py` |
| AI se zones | `cctv/services.py` `auto_calibrate_zones` |
| Live CCTV page | `templates/cctv/console.html`, `static/js/cctv.js` |
| Table card design | `templates/partials/table_tile.html` |
| Base layout | `templates/base.html`, `templates/base_settings.html` |
| Custom tags ("?" help) | `core/templatetags/ui.py` |

**All the best for the presentation!**
