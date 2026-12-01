"""
Operational analytics for one restaurant and period.

Every figure is labelled:
  MEASURED  counted or timed directly from recorded events (timestamps, counts)
  ESTIMATE  calculated from measured data with a stated assumption
"""
# This file calculates every number on the manager's Reports page. reports/views.py calls
# operations_report(restaurant, start_date, end_date) for the page and for the "Download PDF" button
# (reports/services.py then draws the same result into a PDF). It only READS data from other apps:
#   tables       -> TableStatusHistory (audit log of every table change) and RestaurantTable
#   reservations -> Reservation (bookings / walk-ins) and WaitlistEntry (queue at the door)
#   tasks        -> WaiterTask (clearing / cleaning jobs for waiters)
#   inspections  -> TableInspection (staff or camera checks of a table)
# Every query is limited to the one restaurant passed in, so a manager only sees their own restaurant.

# math.ceil rounds up (used for "waiters needed").
import math
# defaultdict = a dict that creates a starting value (0, 0.0, []) for a key the first time it is used.
from collections import defaultdict
# dataclass writes __init__ etc. for simple data classes; field(default_factory=list) gives each
# object its own new empty list (a plain "= []" default would be shared by all objects).
from dataclasses import dataclass, field
# datetime = date + time; time.min = 00:00; timedelta = a length of time (days, hours, minutes).
from datetime import datetime, time, timedelta
# groupby splits a SORTED list into runs of rows with the same key (here: rows of the same table).
from itertools import groupby
# mean = the arithmetic average of a list of numbers.
from statistics import mean

# Count is a Django ORM aggregation function: COUNT(...) in SQL, used with values() + annotate()
# to count rows per group (tasks per waiter, inspections per source).
from django.db.models import Count
# timezone helpers: make_aware (attach the configured time zone), localtime (convert to local time), now().
from django.utils import timezone

# The models this report reads (see the overview at the top of this file).
from inspections.models import TableInspection
from reservations.models import Reservation, WaitlistEntry
from tables.models import RestaurantTable, TableStatusHistory
from tasks.models import WaiterTask

# The two kinds of figure (see the module docstring); shown as "Measured" / "Estimate" on the page and PDF.
MEASURED = "measured"
ESTIMATE = "estimate"
# Longest allowed report period in days; the period form in views.py checks it.
MAX_DAYS = 31


# One figure on the Reports page / in the PDF summary table, e.g. Figure("Guests seated", 42).
# value can be a number or None (None is shown as "-" when there is no data).
@dataclass
class Figure:
    label: str
    value: object
    unit: str = ""
    kind: str = MEASURED
    note: str = ""


# Everything operations_report() calculates, packed in one object that the template and the PDF read.
@dataclass
class OperationsReport:
    start_date: object
    end_date: object
    days: int
    # List of Figure objects (the summary figures).
    figures: list = field(default_factory=list)
    # One dict per waiter: name, tasks assigned, completed, average minutes, late.
    waiters: list = field(default_factory=list)
    # One dict per day of the period (the "Daily summary" table).
    daily: list = field(default_factory=list)
    peak_hours: list = field(default_factory=list)  # [(hour, average occupied tables)], opening hours only
    capped_sittings: int = 0  # occupied stretches longer than the stale limit, counted only up to it
    busy_grid: dict = field(default_factory=dict)       # {weekday: {hour: average occupied tables}}
    busy_hours: list = field(default_factory=list)      # the opening hours, in order (grid columns)
    staffing: list = field(default_factory=list)        # per weekday: waiters needed per shift
    # [(source label, number of inspections)], e.g. [("Camera detection", 12), ...].
    inspections_by_source: list = field(default_factory=list)


# Date range handling: turns two dates into two time-zone-aware datetimes, [start, end).
# The end is midnight AFTER end_date, so the whole last day is included; queries use >= start and < end.
# Used by operations_report for the whole period and for each single day.
def period_bounds(start_date, end_date):
    """Local midnight at the start of start_date to local midnight after end_date."""
    # datetime.combine(date, 00:00) then make_aware attaches the project's time zone.
    start = timezone.make_aware(datetime.combine(start_date, time.min))
    end = timezone.make_aware(datetime.combine(end_date + timedelta(days=1), time.min))
    return start, end


# Minutes between two datetimes, as a float (e.g. 12.5).
def minutes_between(earlier, later):
    return (later - earlier).total_seconds() / 60


# Average of the values that are not None, rounded to 1 decimal; None if there are no values at all
# (so the page shows "-" instead of crashing on an empty list).
def average(values):
    values = [v for v in values if v is not None]
    return round(mean(values), 1) if values else None


# Rebuilds every "sitting" (a stretch of time a table was occupied) from the TableStatusHistory audit log.
# Returns a list of (from, to) datetimes. Used for "Tables seated", "Average time guests stayed",
# utilisation and the busy-hours figures.
def occupied_intervals(restaurant, start, end):
    """
    [(from, to)] periods when a table was occupied, clipped to [start, end).
    Rebuilt from the audit log (each row stores is_occupied after the change).
    """
    # All history rows of this restaurant's tables before the end of the period. There is no start filter
    # on purpose: a table seated before the period began must still be known as occupied at the start.
    # Sorted by table, then time, so each table's rows come together in time order (needed by groupby).
    # values_list returns plain tuples (table_id, created_at, is_occupied) instead of full model objects.
    rows = (
        TableStatusHistory.objects.filter(table__restaurant=restaurant, created_at__lt=end)
        .order_by("table_id", "created_at", "id")
        .values_list("table_id", "created_at", "is_occupied")
    )
    intervals = []
    # Walk through each table's rows separately.
    for _table_id, events in groupby(rows, key=lambda row: row[0]):
        # When the current sitting began (None = the table is free right now in the walk).
        occupied_since = None
        for _, at, occupied in events:
            # Free -> occupied: a sitting starts.
            if occupied and occupied_since is None:
                occupied_since = at
            # Occupied -> free: the sitting ends; save it.
            elif not occupied and occupied_since is not None:
                intervals.append((occupied_since, at))
                occupied_since = None
        # Still occupied at the last row: the sitting runs until the end of the period, or until now if
        # the period has not finished yet.
        if occupied_since is not None:
            intervals.append((occupied_since, min(end, timezone.now())))
    # Cut every sitting to the period, then drop sittings that lie completely outside it.
    clipped = [(max(a, start), min(b, end)) for a, b in intervals]
    return [(a, b) for a, b in clipped if b > a]


# Measures how long tables stayed dirty: from "left with dishes" (VACANT_NEEDS_CLEARING) until READY again.
# Returns a list of minutes, one per clearing that finished inside the period ("Average time to clear a table").
def clearing_times(restaurant, start, end):
    """Minutes each table stood with dishes before it was ready again (left dirty -> ready), for
    tables cleared in [start, end). From the same audit log, so camera-seen clearing counts."""
    # Same query shape as occupied_intervals, but reading the new status of each change.
    rows = (
        TableStatusHistory.objects.filter(table__restaurant=restaurant, created_at__lt=end)
        .order_by("table_id", "created_at", "id")
        .values_list("table_id", "created_at", "to_status")
    )
    durations = []
    for _table_id, events in groupby(rows, key=lambda row: row[0]):
        # When the table became dirty (None = not dirty right now in the walk).
        dirty_since = None
        for _, at, status in events:
            # Guests left dishes: start the clock (only the first time, if it is logged twice).
            if status == "VACANT_NEEDS_CLEARING" and dirty_since is None:
                dirty_since = at
            # Ready again: stop the clock. Only counted if it became ready inside the period.
            elif status == "READY" and dirty_since is not None:
                if at >= start:
                    durations.append(minutes_between(dirty_since, at))
                dirty_since = None
            # New guests sat down before it was marked ready: no clearing time can be measured, so reset.
            elif status == "OCCUPIED":
                dirty_since = None
    return durations


# "Tables left with dishes": how many times in the period a table changed INTO VACANT_NEEDS_CLEARING.
# exclude() skips rows that were already in that status before (e.g. a repeated log), so each counts once.
# .count() makes the database do COUNT(*) instead of loading the rows.
def tables_left_dirty(restaurant, start, end):
    return TableStatusHistory.objects.filter(
        table__restaurant=restaurant, to_status="VACANT_NEEDS_CLEARING", created_at__gte=start, created_at__lt=end
    ).exclude(from_status="VACANT_NEEDS_CLEARING").count()


# The hours of the day shown in the busy-hours chart and grid: the opening hours plus any other hour that
# had occupied tables. Sorted in clock order starting at opening time (so 23, 0, 1 come after 22).
def active_hours(restaurant, intervals):
    """The opening hours, plus any other hour in which tables were recorded busy (a camera running
    outside the configured hours still shows up), in clock order from opening time."""
    hours = opening_hours_of_day(restaurant)
    # Hours with any occupancy at all (days=1 because only "more than zero" matters here).
    busy = {hour for hour, value in hourly_occupancy(intervals, 1) if value > 0}
    # Busy hours that are not opening hours. (h - opening hour) % 24 = hours since opening, used as sort key.
    extra = sorted(busy - set(hours), key=lambda h: (h - restaurant.opens_at.hour) % 24)
    return sorted(hours + extra, key=lambda h: (h - restaurant.opens_at.hour) % 24)


# The opening times of every day in the period, as a list of (open, close) datetimes cut to [start, end).
# Used so that utilisation only counts table time inside opening hours.
def opening_windows(restaurant, start, end):
    """[(open, close)] for every day of the period (a closing time after midnight belongs to the day it opened)."""
    windows = []
    # Start one day early: if the restaurant closes after midnight, the evening before the period can
    # still reach into its first day.
    day = timezone.localtime(start).date() - timedelta(days=1)
    last = timezone.localtime(end).date()
    while day <= last:
        opened = timezone.make_aware(datetime.combine(day, restaurant.opens_at))
        closed = timezone.make_aware(datetime.combine(day, restaurant.closes_at))
        # Closing time not after opening time (e.g. 18:00-02:00) means it closes the next day.
        if closed <= opened:
            closed += timedelta(days=1)
        # Cut the window to the period and keep it only if something is left.
        a, b = max(opened, start), min(closed, end)
        if b > a:
            windows.append((a, b))
        day += timedelta(days=1)
    return windows


# Keeps only the parts of each sitting that overlap an opening window (overlap of two time ranges:
# the later of the two starts to the earlier of the two ends; it exists only if that end is after that start).
def within_opening_hours(intervals, windows):
    """The parts of each interval that fall inside opening hours."""
    result = []
    for a, b in intervals:
        for wa, wb in windows:
            lo, hi = max(a, wa), min(b, wb)
            if hi > lo:
                result.append((lo, hi))
    return result


# Protects the figures from tables nobody marked free (e.g. "occupied" for 20 hours). Every sitting is
# counted only up to the restaurant's stale limit (stale_after_minutes). Returns the capped sittings and
# how many sittings were cut (shown on the Reports page as a warning).
def cap_unverified(intervals, limit_minutes):
    """A table 'occupied' for longer than the stale limit was most likely never marked free: count it only up to the limit."""
    limit = timedelta(minutes=limit_minutes)
    capped = [(a, min(b, a + limit)) for a, b in intervals]
    return capped, sum(1 for a, b in intervals if b - a > limit)


# The clock hours (0-23) that the restaurant is open, starting with the opening hour. Example: open
# 11:30-23:00 -> 11, 12, ..., 22. Used for the busy-hours columns and the staffing shifts.
def opening_hours_of_day(restaurant):
    """Hours of the day (0-23) that overlap opening hours, in opening order (11:00-23:00 -> 11..22)."""
    # Minutes from the start of the opening hour (e.g. 11:00 for 11:30) to closing time.
    minutes_from_first_hour = restaurant.open_hours_per_day * 60 + restaurant.opens_at.minute
    # Round up to whole hours (-(-x // 60) is a ceiling division), at most 24.
    count = min(24, int(-(-minutes_from_first_hour // 60)))  # ceil
    # % 24 wraps past midnight (e.g. 23 + 2 -> 1).
    return [(restaurant.opens_at.hour + i) % 24 for i in range(count)]


# Peak occupancy: for each hour of the day (0-23), the average number of occupied tables in that hour.
# Each sitting is split at the hour boundaries and its minutes are added to the hour they fall in.
# total occupied minutes in hour H / (60 minutes x number of days) = average tables occupied during H.
# Returns [(hour, average)] for all 24 hours.
def hourly_occupancy(intervals, days):
    """Average number of occupied tables for each hour of the day (local time)."""
    minutes_per_hour = defaultdict(float)
    for begin, finish in intervals:
        # Work in local time so the hours match the restaurant's clock.
        cursor = timezone.localtime(begin)
        finish = timezone.localtime(finish)
        while cursor < finish:
            # The next full hour (e.g. 19:40 -> 20:00); the piece ends there or at the end of the sitting.
            next_hour = cursor.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
            step_end = min(next_hour, finish)
            minutes_per_hour[cursor.hour] += minutes_between(cursor, step_end)
            cursor = step_end
    return [(hour, round(minutes_per_hour[hour] / (60 * days), 2)) for hour in range(24)]


# Names for weekday numbers (Python's weekday(): Monday = 0 ... Sunday = 6).
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
SHIFT_SPLIT_HOUR = 16  # lunch shift until 16:00, dinner shift after


# The busy-hours grid: like hourly_occupancy, but separately for each weekday. Used for the heat map on
# the Reports page and for the staffing plan. Returns {weekday: {hour: average occupied tables}}.
def busy_by_weekday(intervals, start_date, days, hours):
    """
    {weekday 0-6: {hour: average occupied tables}} for the opening hours: how busy each hour of each
    weekday is, averaged over the weekdays in the period (two Fridays -> the mean of both).
    """
    minutes = defaultdict(float)  # (date, hour) -> occupied table-minutes
    # Split each sitting at hour boundaries (same method as hourly_occupancy), but keyed by date and hour.
    for begin, finish in intervals:
        cursor, finish = timezone.localtime(begin), timezone.localtime(finish)
        while cursor < finish:
            next_hour = cursor.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
            step_end = min(next_hour, finish)
            minutes[(cursor.date(), cursor.hour)] += minutes_between(cursor, step_end)
            cursor = step_end
    # How many times each weekday occurs in the period (e.g. 14 days -> each weekday twice).
    occurrences = defaultdict(int)
    for offset in range(days):
        occurrences[(start_date + timedelta(days=offset)).weekday()] += 1
    grid = {}
    for weekday in range(7):
        # Weekdays not in the period get no row (e.g. a 3-day period has only 3 rows).
        if not occurrences[weekday]:
            continue
        # All dates in the period that fall on this weekday.
        dates = [start_date + timedelta(days=o) for o in range(days) if (start_date + timedelta(days=o)).weekday() == weekday]
        # Average over those dates: total minutes in that hour / (60 x number of such dates), 1 decimal.
        grid[weekday] = {hour: round(sum(minutes[(d, hour)] for d in dates) / (60 * len(dates)), 1) for hour in hours}
    return grid


# Splits the day's hours into shifts for the staffing plan:
# "Lunch" = clock hours 6 to 15 (they start from 06:00 and before 16:00),
# "Dinner" = all the others. If one of them would be empty, the whole day is one "All day" shift.
def shifts_of(hours):
    """Split the opening hours into a lunch and a dinner shift (one shift if the day doesn't cross 16:00)."""
    lunch = [h for h in hours if h < SHIFT_SPLIT_HOUR and h >= 6]
    dinner = [h for h in hours if h not in lunch]
    if not lunch or not dinner:
        return [("All day", hours)]
    return [("Lunch", lunch), ("Dinner", dinner)]


# Staffing plan (ESTIMATE): for each weekday and shift, find the busiest hour and work out how many
# waiters are needed so each serves at most `tables_per_waiter` busy tables (a restaurant setting).
# Returns [{"weekday": "Mon", "shifts": [{name, peak_hour, peak_tables, waiters}, ...]}, ...].
def staffing_plan(grid, hours, tables_per_waiter):
    """
    For every weekday and shift: the busiest hour, how many tables were busy then on average, and the
    waiters needed so that nobody serves more than `tables_per_waiter` busy tables (at least one).
    """
    plan = []
    for weekday, by_hour in sorted(grid.items()):
        row = {"weekday": WEEKDAYS[weekday], "shifts": []}
        for name, shift_hours in shifts_of(hours):
            # The hour of this shift with the most occupied tables on average.
            peak_hour = max(shift_hours, key=lambda h: by_hour.get(h, 0))
            peak = by_hour.get(peak_hour, 0)
            # Waiters = busy tables / tables per waiter, rounded up, and never fewer than 1.
            row["shifts"].append({"name": name, "peak_hour": peak_hour, "peak_tables": peak,
                                  "waiters": max(1, math.ceil(peak / tables_per_waiter))})
        plan.append(row)
    return plan


# The main function of this file. Called by views.reports_home (Reports page) and views.operations_pdf
# ("Download PDF") with request.restaurant and the chosen dates. Returns a filled OperationsReport.
def operations_report(restaurant, start_date, end_date):
    # Number of days, counting both ends (1 Nov to 7 Nov = 7 days).
    days = (end_date - start_date).days + 1
    # Date range as aware datetimes [start, end) for the database filters below.
    start, end = period_bounds(start_date, end_date)
    report = OperationsReport(start_date=start_date, end_date=end_date, days=days)

    # Data loading. for_restaurant() is a custom manager method in each app that filters to one
    # restaurant: this is the restaurant scoping of every figure.
    bookings = Reservation.objects.for_restaurant(restaurant)
    # Reservations (bookings and walk-ins) seated during the period; list() runs the query once.
    seated = list(bookings.filter(seated_at__gte=start, seated_at__lt=end))
    # Waiter tasks completed in the period; select_related loads the assigned waiter in the same query
    # (a JOIN) so the per-waiter loop below does not run one extra query per task.
    tasks = list(
        WaiterTask.objects.for_restaurant(restaurant).filter(completed_at__gte=start, completed_at__lt=end)
        .select_related("assigned_to")
    )
    # Inspections in the period. Kept as a lazy QuerySet: it is filtered and counted again further down.
    inspections = TableInspection.objects.for_restaurant(restaurant).filter(created_at__gte=start, created_at__lt=end)
    # Number of tables in use (not switched off), for the utilisation formula.
    active_tables = RestaurantTable.objects.filter(restaurant=restaurant, is_active=True).count()
    # All sittings in the period, rebuilt from the audit log.
    sittings = occupied_intervals(restaurant, start, end)
    # Sittings capped at the stale limit (raw), and how many had to be capped (shown as a warning).
    raw, report.capped_sittings = cap_unverified(sittings, restaurant.stale_after_minutes)
    # Capped sittings, keeping only the parts inside opening hours (used for utilisation).
    intervals = within_opening_hours(raw, opening_windows(restaurant, start, end))
    clearing = clearing_times(restaurant, start, end)
    # Total table-minutes occupied during opening hours.
    occupied_minutes = sum(minutes_between(a, b) for a, b in intervals)
    # Minutes the restaurant was open in the period (days x open hours per day x 60).
    open_minutes = days * restaurant.open_hours_per_day * 60

    # Cleaning time of each task: started -> completed (only tasks that have a start time).
    cleaning = [minutes_between(t.started_at, t.completed_at) for t in tasks if t.started_at]
    # Response time of each task: assigned to a waiter -> waiter started it.
    response = [minutes_between(t.assigned_at, t.started_at) for t in tasks if t.assigned_at and t.started_at]
    # Tasks finished after their deadline (due_at).
    late = [t for t in tasks if t.due_at and t.completed_at > t.due_at]
    # Waiting time (arrival -> seated) of real bookings only, not walk-ins; waiting_minutes is None if
    # the arrival time is missing, and average() skips those.
    waiting = [r.waiting_minutes for r in seated if r.source == Reservation.Source.BOOKING]
    # Utilisation % = occupied table-minutes / (tables x open minutes) x 100. None if there are no
    # tables or no opening time, to avoid dividing by zero.
    utilization = occupied_minutes / (active_tables * open_minutes) * 100 if active_tables and open_minutes else None

    # The summary figures, in the order they are shown. Figure(label, value, unit, kind, note).
    report.figures = [
        # Number of sittings (each time a table filled), from the audit log.
        Figure("Tables seated", len(sittings), note="every time a table filled, seen by the camera or set by staff"),
        # Mean length of the sittings (not capped), in minutes. A generator is passed; average() makes a list.
        Figure("Average time guests stayed", average(minutes_between(a, b) for a, b in sittings), "min",
               note="seated to leaving"),
        Figure("Tables left with dishes", tables_left_dirty(restaurant, start, end), note="guests left, table needed clearing"),
        Figure("Average time to clear a table", average(clearing), "min", note="left with dishes to ready again"),
        # Reservations seated in the period, and the total number of guests in those parties.
        Figure("Bookings seated", len(seated)),
        Figure("Guests seated", sum(r.party_size for r in seated)),
        # Seated reservations that were walk-ins (no booking in advance).
        Figure("Walk-ins", sum(1 for r in seated if r.source == Reservation.Source.WALK_IN)),
        # Bookings cancelled during the period (by cancellation time); counted in the database with COUNT.
        Figure("Cancellations", bookings.filter(cancelled_at__gte=start, cancelled_at__lt=end).count()),
        # Bookings marked No-show whose booked start time was in the period.
        Figure("No-shows", bookings.filter(status=Reservation.Status.NO_SHOW, start_at__gte=start, start_at__lt=end).count()),
        Figure("Average reservation waiting time", average(waiting), "min", note="arrival to seating"),
        Figure("Cleaning tasks completed", len(tasks)),
        Figure("Average cleaning time", average(cleaning), "min", note="task started to completed"),
        Figure("Average task response time", average(response), "min", note="assigned to started"),
        Figure("Tasks completed late", len(late), note="completed after the deadline"),
        # How late the late tasks were on average: deadline -> completed.
        Figure("Average delay of late tasks", average(minutes_between(t.due_at, t.completed_at) for t in late), "min"),
        # Not limited to the period: open tasks whose deadline has already passed at this moment.
        Figure("Tasks overdue right now", WaiterTask.objects.for_restaurant(restaurant).overdue().count()),
        Figure("Inspections recorded", inspections.count()),
        # The only ESTIMATE figure here; the note shows the formula with this restaurant's own numbers.
        Figure("Table utilisation", round(utilization, 1) if utilization is not None else None, "%", ESTIMATE,
               note=f"occupied table-minutes within opening hours ÷ ({active_tables} tables × {restaurant.open_hours_per_day:g} "
                    f"opening hours/day); a sitting is counted for at most {restaurant.stale_after_minutes} min (stale limit)"),
    ]
    # Busy hours count every recorded sitting, also outside the configured opening hours.
    # by_hour = {hour: average occupied tables}, from the capped sittings.
    by_hour = dict(hourly_occupancy(raw, days))
    # Columns of the chart and grid, then the chart data for just those hours.
    report.busy_hours = active_hours(restaurant, raw)
    report.peak_hours = [(hour, by_hour[hour]) for hour in report.busy_hours]
    report.busy_grid = busy_by_weekday(raw, start_date, days, report.busy_hours)
    report.staffing = staffing_plan(report.busy_grid, report.busy_hours, restaurant.tables_per_waiter)
    # Parties added to the door queue (waitlist) during the period. The QuerySet runs once and is then
    # cached, so the two list comprehensions and len() below do not query again.
    queue = WaitlistEntry.objects.filter(restaurant=restaurant, created_at__gte=start, created_at__lt=end)
    # Parties that gave up and left, and parties that got a table.
    walked_out = [e for e in queue if e.status == WaitlistEntry.Status.LEFT]
    seated_from_queue = [e for e in queue if e.status == WaitlistEntry.Status.SEATED]
    report.figures += [
        Figure("Parties that queued at the door", len(queue)),
        Figure("Parties that left the queue", len(walked_out), note="walked out before getting a table"),
        # waited_minutes = minutes from joining the queue until finished (seated).
        Figure("Average wait at the door", average(e.waited_minutes for e in seated_from_queue), "min",
               note="added to the queue to seated"),
    ]

    # Waiter task statistics: group the completed tasks by waiter (None = task had no waiter).
    by_waiter = defaultdict(list)
    for task in tasks:
        by_waiter[task.assigned_to].append(task)
    # Tasks ASSIGNED in the period per waiter, counted by the database (ORM aggregation):
    # values_list("assigned_to") + annotate(n=Count("id")) means in SQL:
    #   SELECT assigned_to, COUNT(id) ... GROUP BY assigned_to
    # The result becomes a dict {waiter id: number of tasks}.
    assigned_counts = dict(
        WaiterTask.objects.for_restaurant(restaurant).filter(assigned_at__gte=start, assigned_at__lt=end)
        .values_list("assigned_to").annotate(n=Count("id")).values_list("assigned_to", "n")
    )
    # One row per waiter who completed tasks, the waiter with the most completed tasks first.
    for waiter, done in sorted(by_waiter.items(), key=lambda item: -len(item[1])):
        report.waiters.append({
            # Full name, or the username if no name was entered.
            "name": (waiter.get_full_name() or waiter.username) if waiter else "Unassigned",
            "assigned": assigned_counts.get(waiter.pk if waiter else None, 0),
            "completed": len(done),
            "avg_minutes": average(minutes_between(t.started_at, t.completed_at) for t in done if t.started_at),
            "late": sum(1 for t in done if t.due_at and t.completed_at > t.due_at),
        })

    # Daily summary: one row per day. The lists loaded above are filtered in Python by that day's bounds;
    # inspections and cancellations are counted with one small database query per day.
    for offset in range(days):
        day = start_date + timedelta(days=offset)
        day_start, day_end = period_bounds(day, day)
        day_tasks = [t for t in tasks if day_start <= t.completed_at < day_end]
        report.daily.append({
            "date": day,
            # Sittings that started on this day.
            "sittings": sum(1 for a, _ in sittings if day_start <= a < day_end),
            "seated": sum(1 for r in seated if day_start <= r.seated_at < day_end),
            "guests": sum(r.party_size for r in seated if day_start <= r.seated_at < day_end),
            "tasks": len(day_tasks),
            "avg_cleaning": average(minutes_between(t.started_at, t.completed_at) for t in day_tasks if t.started_at),
            "inspections": inspections.filter(created_at__gte=day_start, created_at__lt=day_end).count(),
            "cancelled": bookings.filter(cancelled_at__gte=day_start, cancelled_at__lt=day_end).count(),
        })

    # Inspections per source. values("source").annotate(n=Count("id")) = GROUP BY source with a count.
    # sources maps the stored code to its readable label (from the model's choices).
    sources = dict(TableInspection.Source.choices)
    report.inspections_by_source = [
        (sources[row["source"]], row["n"]) for row in inspections.values("source").annotate(n=Count("id")).order_by("source")
    ]
    return report


# Adds up the daily rows. Called by views.reports_home; shown as "week total" in the Daily summary header.
def weekly_totals(report):
    """Totals of the daily rows (used as the weekly summary when the period is a week)."""
    return {
        "seated": sum(d["seated"] for d in report.daily),
        "guests": sum(d["guests"] for d in report.daily),
        "tasks": sum(d["tasks"] for d in report.daily),
        "inspections": sum(d["inspections"] for d in report.daily),
        "cancelled": sum(d["cancelled"] for d in report.daily),
    }
