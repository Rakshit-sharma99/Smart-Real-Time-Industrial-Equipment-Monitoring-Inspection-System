"""Template filters for status badges and table tiles."""
from django import template

register = template.Library()

# Status value -> colour tone (see .tone-* in app.css). Table-status colours
# are reserved for table statuses; other workflows use the neutral tones.
STATUS_TONES = {
    # table status: four colours only (green free, blue seated, orange needs cleaning, grey unavailable)
    "READY": "ready",
    "OCCUPIED": "occupied",
    "RESERVED": "blocked",
    "VACANT_NEEDS_CLEARING": "clearing",
    "CLEANING_REQUIRED": "clearing",
    "CLEANING_IN_PROGRESS": "clearing",
    "BLOCKED": "blocked",
    "INACTIVE": "blocked",
    # display states
    "free": "ready",
    "seated": "occupied",
    "dirty": "clearing",
    "unavailable": "blocked",
    # waiter tasks
    "OPEN": "neutral",
    "ASSIGNED": "info",
    "IN_PROGRESS": "progress",
    "COMPLETED": "success",
    # priorities
    "LOW": "neutral",
    "NORMAL": "neutral",
    "HIGH": "warning",
    "URGENT": "danger",
    # reservations
    "PENDING": "neutral",
    "CONFIRMED": "reserved",
    "ARRIVED": "info",
    "SEATED": "occupied",
    "CANCELLED": "blocked",
    "NO_SHOW": "danger",
}

TONE_ICONS = {
    "ready": "bi-check-circle-fill",
    "occupied": "bi-people-fill",
    "reserved": "bi-bookmark-fill",
    "clearing": "bi-cup-straw",
    "dirty": "bi-exclamation-circle-fill",
    "progress": "bi-arrow-repeat",
    "blocked": "bi-slash-circle",
    "success": "bi-check-circle-fill",
    "info": "bi-person-check",
    "warning": "bi-exclamation-triangle-fill",
    "danger": "bi-x-octagon-fill",
    "neutral": "bi-circle",
}


@register.filter
def status_tone(value):
    return STATUS_TONES.get(str(value), "neutral")


@register.filter
def status_icon(value):
    return TONE_ICONS[status_tone(value)]


@register.filter
def humanize_status(value):
    """'VACANT_NEEDS_CLEARING' -> 'Vacant needs clearing'."""
    return str(value).replace("_", " ").capitalize()


@register.filter
def lookup(mapping, key):
    """{{ my_dict|lookup:key }} - dictionary access with a variable key."""
    return mapping.get(key, "") if mapping else ""


@register.filter
def person(user, fallback="—"):
    """Display name of a user that may be None: {{ task.assigned_to|person:"Unassigned" }}."""
    if user is None:
        return fallback
    return user.get_full_name() or user.username


@register.filter
def person_short(user, fallback="—"):
    """First name (or username) of a user that may be None."""
    if user is None:
        return fallback
    return user.first_name or user.username


def format_minutes(minutes):
    """42 -> '42 min', 125 -> '2 h 5 min', 3000 -> '2 days'. Mirrors RS.formatMinutes in app.js."""
    minutes = max(0, int(minutes))
    if minutes < 60:
        return f"{minutes} min"
    if minutes < 24 * 60:
        hours, rest = divmod(minutes, 60)
        return f"{hours} h {rest} min" if rest else f"{hours} h"
    days = minutes // (24 * 60)
    return f"{days} day{'s' if days != 1 else ''}"


@register.filter
def minutes_label(value):
    return format_minutes(value or 0)


@register.filter
def ago_label(value):
    """A datetime -> '8 days', '3 h 5 min', '42 min' (time elapsed since, without 'ago')."""
    if not value:
        return ""
    from django.utils import timezone
    return format_minutes((timezone.now() - value).total_seconds() // 60)


@register.filter
def due_label(task):
    """'Due 14:30', 'Due Tue 18 Nov 14:30' or 'Overdue by 8 days' - deadlines always carry their day."""
    from django.utils import timezone
    due = getattr(task, "due_at", None)
    if not due:
        return ""
    now = timezone.now()
    if getattr(task, "status", None) != "COMPLETED" and due < now:
        return f"Overdue by {format_minutes((now - due).total_seconds() // 60)}"
    local_due, today = timezone.localtime(due), timezone.localdate()
    if local_due.date() == today:
        return f"Due {clock(due)}"
    return f"Due {local_due:%a} {local_due.day} {local_due:%b}, {clock(due)}"


def clock(value):
    """A datetime -> '8:30 PM' in local time."""
    from django.utils import timezone
    return timezone.localtime(value).strftime("%I:%M %p").lstrip("0")


@register.filter(name="clock")
def clock_filter(value):
    return clock(value) if value else ""


@register.filter
def when(value):
    """A datetime -> '9 Nov, 11:44 PM' (or 'Today, 11:44 PM'). Used instead of '1 week, 1 day ago'."""
    if not value:
        return ""
    from django.utils import timezone
    local = timezone.localtime(value)
    day = "Today" if local.date() == timezone.localdate() else f"{local.day} {local:%b}"
    return f"{day}, {clock(value)}"


@register.filter
def timer_text(timer):
    """'Seated 42 min' / 'Dirty for 6 min' - the main line of a table card."""
    if not timer:
        return ""
    length = format_minutes(timer["minutes"])
    return f"Seated · {length}" if timer["kind"] == "seated" else f"Dirty · {length}"


# ---------------------------------------------------------------------------
# The small "?" next to a button or heading: what it is, why it exists, how it works.
# Usage: {% load ui %} ... {% help "walkin" %}
# ---------------------------------------------------------------------------
HELP_TOPICS = {
    "walkin": ("Walk-in", "Guests who arrive without a booking.", "Seat them fast on a table that is free right now.",
               "Enter the number of guests, pick a free table, press Seat now."),
    "queue": ("Door queue", "A waiting list for guests standing at the door.", "Gives each party an honest wait time.",
              "Add the party; the app quotes the table that frees up first."),
    "booking": ("New booking", "A table reserved for a future date and time.", "Holds the table and stops double booking.",
                "Choose date, time and guests, then pick one of the free tables."),
    "all_bookings": ("All bookings", "Every reservation, upcoming and past.", "Check, change or cancel a booking.",
                     "Filter by date or status, then open a booking."),
    "states": ("Table states", "How many tables are in each state right now.", "Shows the whole room at a glance.",
               "Click a number to show only those tables on the floor plan."),
    "door": ("Waiting at the door", "Parties in the queue, the longest wait first.", "So nobody waiting is forgotten.",
             "When their table is free, press Seat at that table."),
    "needs_you": ("Needs you now", "Problems a manager should handle now.",
                  "Dirty tables, late tasks and unserved guests never slip.",
                  "Press the button on a row to fix it; solved rows disappear."),
    "upcoming": ("Arriving soon", "Bookings due in the next hours.", "Have the table ready when the guests arrive.",
                 "Press Seat when the party is at the door."),
    "floor_plan": ("Floor plan", "Every table with its live state.",
                   "Cameras and staff update it the moment something changes.",
                   "Click a table for details, history and actions."),
    "cameras": ("Live cameras", "The camera picture with each table outlined.",
                "The AI decides which tables are taken or dirty.",
                "Watch the coloured outlines; open Table zones to adjust them."),
    "auto_detect": ("Find tables with AI", "The AI looks for tables and chairs in the picture.",
                    "Draws each table's zone and counts its seats for you.",
                    "Press it once; matching tables get new zones."),
    "zones": ("Table zones", "The part of the picture that belongs to each table.",
              "The camera only counts people inside a table's zone.",
              "Choose a table, then click its corners on the picture."),
    "labels": ("Labels", "Coloured outlines and names on the video.", "Lets you see which table the AI is reading.",
               "Turn them off for a clean picture."),
    "room": ("Room capacity", "Seats in view and how many are taken now.", "Tells you how full the room really is.",
             "Updated live from the camera."),
    "reports": ("Reports", "What happened in the dates you choose.", "Plan staff and spot slow service.",
                "Pick the dates, press Show report; download the PDF to share."),
    "measured": ("Measured or estimate", "Measured is counted from real events; estimate is calculated.",
                 "So you know how far to trust each number.", "Estimates always say what they assume."),
    "busy": ("Busy hours", "Average busy tables for each hour of each weekday.", "Shows when the rush really comes.",
             "Darker squares are busier hours."),
    "staffing": ("Staffing plan", "Waiters needed for each shift.", "Avoid too few or too many staff.",
                 "Based on the busiest hour and tables per waiter in Settings."),
    "peak": ("Peak occupancy", "Average tables in use, hour by hour.", "Shows the shape of a normal day.",
             "Rebuilt from the recorded table history."),
    "waiter_stats": ("Waiter tasks", "Tasks each waiter was given and finished.", "Fair feedback and spotting overload.",
                     "Late means finished after its deadline."),
    "table_pdf": ("Table history", "A PDF with everything about one table.", "Useful for complaints and audits.",
                  "Pick the table and download."),
    "tasks": ("Waiter tasks", "Jobs for waiters, mostly clearing tables.", "Every dirty table gets an owner and a deadline.",
              "Assign a waiter; they mark it done after checking the table."),
    "my_work": ("My work", "Your tasks and your tables.", "Shows only what you need to do.",
                "Press Done after the table is clear and clean."),
    "scanner": ("Scan table QR", "Opens a table by scanning its printed code.", "Quick checks without searching.",
                "Point the camera at the code, or type the table number."),
    "desk": ("Booking desk", "Free tables, today's bookings and the queue.",
             "Everything the front door needs on one screen.", "Seat walk-ins, take bookings, quote waits."),
    "settings_restaurant": ("Restaurant settings", "Opening hours, booking length and alert times.",
                            "The app's timings follow your restaurant.", "Change a value and press Save."),
    "settings_tables": ("Tables & QR codes", "Every table, its seats, section and code.",
                        "The floor and the cameras use this list.", "Add or edit tables; print QR codes for them."),
    "settings_sections": ("Sections", "Areas of the restaurant, like Terrace.", "Group tables on the floor plan.",
                          "Add a section, then put tables in it."),
    "settings_staff": ("Staff", "Everyone who can sign in, with their role.", "Each role sees only what it needs.",
                       "Add a person, choose their role and tables."),
    "settings_cameras": ("Cameras & AI", "The cameras watching your tables.", "Each camera drives the tables in its view.",
                         "Add a camera address, then draw its table zones."),
    "profile": ("My profile", "Your name and contact details.", "Shown to your team on tasks and alerts.",
                "Edit and press Save."),
    "password": ("Password", "The password you sign in with.", "Keeps your account safe.",
                 "Enter the old one once and the new one twice."),
    "live": ("Live updates", "Whether this page updates by itself.", "Green means changes appear instantly.",
             "If it turns amber the page checks every 10 seconds instead."),
    "notifications": ("Notifications", "Alerts meant for you.", "So you react quickly to tables and tasks.",
                      "Click one to open it; urgent ones also beep."),
}


@register.simple_tag
def help(topic):
    """A "?" button that opens a short explanation (positioned and animated by ui.js)."""
    from django.utils.html import format_html
    entry = HELP_TOPICS.get(topic)
    if not entry:
        return ""
    title, what, why, how = entry
    return format_html(
        '<span class="help"><button type="button" class="help-btn" data-help="{0}" aria-expanded="false" '
        'aria-label="What is {1}?">?</button><span class="help-pop" role="dialog" aria-label="{1}" hidden>'
        '<span class="help-pop-title"><i class="bi bi-lightbulb" aria-hidden="true"></i>{1}</span>'
        '<span class="help-row"><b>What</b><span>{2}</span></span>'
        '<span class="help-row"><b>Why</b><span>{3}</span></span>'
        '<span class="help-row"><b>How</b><span>{4}</span></span></span></span>',
        topic, title, what, why, how,
    )


NAV_HINTS = {
    "floor": "Live tables and the door",
    "tasks": "Jobs for waiters",
    "cctv": "AI camera view",
    "reports": "What happened, and when",
    "settings": "Restaurant, team, profile",
    "waiter": "Your tasks and tables",
    "scanner": "Open a table by its code",
    "bookings": "Every reservation",
}


@register.filter
def nav_hint(key):
    """The small line under a sidebar item."""
    return NAV_HINTS.get(key, "")


@register.filter
def initials(user):
    """'Meera Manager' -> 'MM'; falls back to the first letters of the username."""
    if user is None:
        return "?"
    parts = [p for p in (user.first_name, user.last_name) if p]
    if parts:
        return "".join(p[0] for p in parts).upper()[:2]
    return (user.username or "?")[:2].upper()
