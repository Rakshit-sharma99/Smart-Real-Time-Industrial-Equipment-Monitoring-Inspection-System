"""
Operational analytics for one restaurant and period.

Every figure is labelled:
  MEASURED  counted or timed directly from recorded events (timestamps, counts)
  ESTIMATE  calculated from measured data with a stated assumption
"""
import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from itertools import groupby
from statistics import mean

from django.db.models import Count
from django.utils import timezone

from inspections.models import TableInspection
from reservations.models import Reservation, WaitlistEntry
from tables.models import RestaurantTable, TableStatusHistory
from tasks.models import WaiterTask

MEASURED = "measured"
ESTIMATE = "estimate"
MAX_DAYS = 31


@dataclass
class Figure:
    label: str
    value: object
    unit: str = ""
    kind: str = MEASURED
    note: str = ""


@dataclass
class OperationsReport:
    start_date: object
    end_date: object
    days: int
    figures: list = field(default_factory=list)
    waiters: list = field(default_factory=list)
    daily: list = field(default_factory=list)
    peak_hours: list = field(default_factory=list)  # [(hour, average occupied tables)], opening hours only
    capped_sittings: int = 0  # occupied stretches longer than the stale limit, counted only up to it
    busy_grid: dict = field(default_factory=dict)       # {weekday: {hour: average occupied tables}}
    busy_hours: list = field(default_factory=list)      # the opening hours, in order (grid columns)
    staffing: list = field(default_factory=list)        # per weekday: waiters needed per shift
    inspections_by_source: list = field(default_factory=list)


def period_bounds(start_date, end_date):
    """Local midnight at the start of start_date to local midnight after end_date."""
    start = timezone.make_aware(datetime.combine(start_date, time.min))
    end = timezone.make_aware(datetime.combine(end_date + timedelta(days=1), time.min))
    return start, end


def minutes_between(earlier, later):
    return (later - earlier).total_seconds() / 60


def average(values):
    values = [v for v in values if v is not None]
    return round(mean(values), 1) if values else None


def occupied_intervals(restaurant, start, end):
    """
    [(from, to)] periods when a table was occupied, clipped to [start, end).
    Rebuilt from the audit log (each row stores is_occupied after the change).
    """
    rows = (
        TableStatusHistory.objects.filter(table__restaurant=restaurant, created_at__lt=end)
        .order_by("table_id", "created_at", "id")
        .values_list("table_id", "created_at", "is_occupied")
    )
    intervals = []
    for _table_id, events in groupby(rows, key=lambda row: row[0]):
        occupied_since = None
        for _, at, occupied in events:
            if occupied and occupied_since is None:
                occupied_since = at
            elif not occupied and occupied_since is not None:
                intervals.append((occupied_since, at))
                occupied_since = None
        if occupied_since is not None:
            intervals.append((occupied_since, min(end, timezone.now())))
    clipped = [(max(a, start), min(b, end)) for a, b in intervals]
    return [(a, b) for a, b in clipped if b > a]


def clearing_times(restaurant, start, end):
    """Minutes each table stood with dishes before it was ready again (left dirty -> ready), for
    tables cleared in [start, end). From the same audit log, so camera-seen clearing counts."""
    rows = (
        TableStatusHistory.objects.filter(table__restaurant=restaurant, created_at__lt=end)
        .order_by("table_id", "created_at", "id")
        .values_list("table_id", "created_at", "to_status")
    )
    durations = []
    for _table_id, events in groupby(rows, key=lambda row: row[0]):
        dirty_since = None
        for _, at, status in events:
            if status == "VACANT_NEEDS_CLEARING" and dirty_since is None:
                dirty_since = at
            elif status == "READY" and dirty_since is not None:
                if at >= start:
                    durations.append(minutes_between(dirty_since, at))
                dirty_since = None
            elif status == "OCCUPIED":
                dirty_since = None
    return durations


def tables_left_dirty(restaurant, start, end):
    return TableStatusHistory.objects.filter(
        table__restaurant=restaurant, to_status="VACANT_NEEDS_CLEARING", created_at__gte=start, created_at__lt=end
    ).exclude(from_status="VACANT_NEEDS_CLEARING").count()


def active_hours(restaurant, intervals):
    """The opening hours, plus any other hour in which tables were recorded busy (a camera running
    outside the configured hours still shows up), in clock order from opening time."""
    hours = opening_hours_of_day(restaurant)
    busy = {hour for hour, value in hourly_occupancy(intervals, 1) if value > 0}
    extra = sorted(busy - set(hours), key=lambda h: (h - restaurant.opens_at.hour) % 24)
    return sorted(hours + extra, key=lambda h: (h - restaurant.opens_at.hour) % 24)


def opening_windows(restaurant, start, end):
    """[(open, close)] for every day of the period (a closing time after midnight belongs to the day it opened)."""
    windows = []
    day = timezone.localtime(start).date() - timedelta(days=1)
    last = timezone.localtime(end).date()
    while day <= last:
        opened = timezone.make_aware(datetime.combine(day, restaurant.opens_at))
        closed = timezone.make_aware(datetime.combine(day, restaurant.closes_at))
        if closed <= opened:
            closed += timedelta(days=1)
        a, b = max(opened, start), min(closed, end)
        if b > a:
            windows.append((a, b))
        day += timedelta(days=1)
    return windows


def within_opening_hours(intervals, windows):
    """The parts of each interval that fall inside opening hours."""
    result = []
    for a, b in intervals:
        for wa, wb in windows:
            lo, hi = max(a, wa), min(b, wb)
            if hi > lo:
                result.append((lo, hi))
    return result


def cap_unverified(intervals, limit_minutes):
    """A table 'occupied' for longer than the stale limit was most likely never marked free: count it only up to the limit."""
    limit = timedelta(minutes=limit_minutes)
    capped = [(a, min(b, a + limit)) for a, b in intervals]
    return capped, sum(1 for a, b in intervals if b - a > limit)


def opening_hours_of_day(restaurant):
    """Hours of the day (0-23) that overlap opening hours, in opening order (11:00-23:00 -> 11..22)."""
    minutes_from_first_hour = restaurant.open_hours_per_day * 60 + restaurant.opens_at.minute
    count = min(24, int(-(-minutes_from_first_hour // 60)))  # ceil
    return [(restaurant.opens_at.hour + i) % 24 for i in range(count)]


def hourly_occupancy(intervals, days):
    """Average number of occupied tables for each hour of the day (local time)."""
    minutes_per_hour = defaultdict(float)
    for begin, finish in intervals:
        cursor = timezone.localtime(begin)
        finish = timezone.localtime(finish)
        while cursor < finish:
            next_hour = cursor.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
            step_end = min(next_hour, finish)
            minutes_per_hour[cursor.hour] += minutes_between(cursor, step_end)
            cursor = step_end
    return [(hour, round(minutes_per_hour[hour] / (60 * days), 2)) for hour in range(24)]


WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
SHIFT_SPLIT_HOUR = 16  # lunch shift until 16:00, dinner shift after


def busy_by_weekday(intervals, start_date, days, hours):
    """
    {weekday 0-6: {hour: average occupied tables}} for the opening hours: how busy each hour of each
    weekday is, averaged over the weekdays in the period (two Fridays -> the mean of both).
    """
    minutes = defaultdict(float)  # (date, hour) -> occupied table-minutes
    for begin, finish in intervals:
        cursor, finish = timezone.localtime(begin), timezone.localtime(finish)
        while cursor < finish:
            next_hour = cursor.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
            step_end = min(next_hour, finish)
            minutes[(cursor.date(), cursor.hour)] += minutes_between(cursor, step_end)
            cursor = step_end
    occurrences = defaultdict(int)
    for offset in range(days):
        occurrences[(start_date + timedelta(days=offset)).weekday()] += 1
    grid = {}
    for weekday in range(7):
        if not occurrences[weekday]:
            continue
        dates = [start_date + timedelta(days=o) for o in range(days) if (start_date + timedelta(days=o)).weekday() == weekday]
        grid[weekday] = {hour: round(sum(minutes[(d, hour)] for d in dates) / (60 * len(dates)), 1) for hour in hours}
    return grid


def shifts_of(hours):
    """Split the opening hours into a lunch and a dinner shift (one shift if the day doesn't cross 16:00)."""
    lunch = [h for h in hours if h < SHIFT_SPLIT_HOUR and h >= 6]
    dinner = [h for h in hours if h not in lunch]
    if not lunch or not dinner:
        return [("All day", hours)]
    return [("Lunch", lunch), ("Dinner", dinner)]


def staffing_plan(grid, hours, tables_per_waiter):
    """
    For every weekday and shift: the busiest hour, how many tables were busy then on average, and the
    waiters needed so that nobody serves more than `tables_per_waiter` busy tables (at least one).
    """
    plan = []
    for weekday, by_hour in sorted(grid.items()):
        row = {"weekday": WEEKDAYS[weekday], "shifts": []}
        for name, shift_hours in shifts_of(hours):
            peak_hour = max(shift_hours, key=lambda h: by_hour.get(h, 0))
            peak = by_hour.get(peak_hour, 0)
            row["shifts"].append({"name": name, "peak_hour": peak_hour, "peak_tables": peak,
                                  "waiters": max(1, math.ceil(peak / tables_per_waiter))})
        plan.append(row)
    return plan


def operations_report(restaurant, start_date, end_date):
    days = (end_date - start_date).days + 1
    start, end = period_bounds(start_date, end_date)
    report = OperationsReport(start_date=start_date, end_date=end_date, days=days)

    bookings = Reservation.objects.for_restaurant(restaurant)
    seated = list(bookings.filter(seated_at__gte=start, seated_at__lt=end))
    tasks = list(
        WaiterTask.objects.for_restaurant(restaurant).filter(completed_at__gte=start, completed_at__lt=end)
        .select_related("assigned_to")
    )
    inspections = TableInspection.objects.for_restaurant(restaurant).filter(created_at__gte=start, created_at__lt=end)
    active_tables = RestaurantTable.objects.filter(restaurant=restaurant, is_active=True).count()
    sittings = occupied_intervals(restaurant, start, end)
    raw, report.capped_sittings = cap_unverified(sittings, restaurant.stale_after_minutes)
    intervals = within_opening_hours(raw, opening_windows(restaurant, start, end))
    clearing = clearing_times(restaurant, start, end)
    occupied_minutes = sum(minutes_between(a, b) for a, b in intervals)
    open_minutes = days * restaurant.open_hours_per_day * 60

    cleaning = [minutes_between(t.started_at, t.completed_at) for t in tasks if t.started_at]
    response = [minutes_between(t.assigned_at, t.started_at) for t in tasks if t.assigned_at and t.started_at]
    late = [t for t in tasks if t.due_at and t.completed_at > t.due_at]
    waiting = [r.waiting_minutes for r in seated if r.source == Reservation.Source.BOOKING]
    utilization = occupied_minutes / (active_tables * open_minutes) * 100 if active_tables and open_minutes else None

    report.figures = [
        Figure("Tables seated", len(sittings), note="every time a table filled, seen by the camera or set by staff"),
        Figure("Average time guests stayed", average(minutes_between(a, b) for a, b in sittings), "min",
               note="seated to leaving"),
        Figure("Tables left with dishes", tables_left_dirty(restaurant, start, end), note="guests left, table needed clearing"),
        Figure("Average time to clear a table", average(clearing), "min", note="left with dishes to ready again"),
        Figure("Bookings seated", len(seated)),
        Figure("Guests seated", sum(r.party_size for r in seated)),
        Figure("Walk-ins", sum(1 for r in seated if r.source == Reservation.Source.WALK_IN)),
        Figure("Cancellations", bookings.filter(cancelled_at__gte=start, cancelled_at__lt=end).count()),
        Figure("No-shows", bookings.filter(status=Reservation.Status.NO_SHOW, start_at__gte=start, start_at__lt=end).count()),
        Figure("Average reservation waiting time", average(waiting), "min", note="arrival to seating"),
        Figure("Cleaning tasks completed", len(tasks)),
        Figure("Average cleaning time", average(cleaning), "min", note="task started to completed"),
        Figure("Average task response time", average(response), "min", note="assigned to started"),
        Figure("Tasks completed late", len(late), note="completed after the deadline"),
        Figure("Average delay of late tasks", average(minutes_between(t.due_at, t.completed_at) for t in late), "min"),
        Figure("Tasks overdue right now", WaiterTask.objects.for_restaurant(restaurant).overdue().count()),
        Figure("Inspections recorded", inspections.count()),
        Figure("Table utilisation", round(utilization, 1) if utilization is not None else None, "%", ESTIMATE,
               note=f"occupied table-minutes within opening hours ÷ ({active_tables} tables × {restaurant.open_hours_per_day:g} "
                    f"opening hours/day); a sitting is counted for at most {restaurant.stale_after_minutes} min (stale limit)"),
    ]
    # Busy hours count every recorded sitting, also outside the configured opening hours.
    by_hour = dict(hourly_occupancy(raw, days))
    report.busy_hours = active_hours(restaurant, raw)
    report.peak_hours = [(hour, by_hour[hour]) for hour in report.busy_hours]
    report.busy_grid = busy_by_weekday(raw, start_date, days, report.busy_hours)
    report.staffing = staffing_plan(report.busy_grid, report.busy_hours, restaurant.tables_per_waiter)
    queue = WaitlistEntry.objects.filter(restaurant=restaurant, created_at__gte=start, created_at__lt=end)
    walked_out = [e for e in queue if e.status == WaitlistEntry.Status.LEFT]
    seated_from_queue = [e for e in queue if e.status == WaitlistEntry.Status.SEATED]
    report.figures += [
        Figure("Parties that queued at the door", len(queue)),
        Figure("Parties that left the queue", len(walked_out), note="walked out before getting a table"),
        Figure("Average wait at the door", average(e.waited_minutes for e in seated_from_queue), "min",
               note="added to the queue to seated"),
    ]

    by_waiter = defaultdict(list)
    for task in tasks:
        by_waiter[task.assigned_to].append(task)
    assigned_counts = dict(
        WaiterTask.objects.for_restaurant(restaurant).filter(assigned_at__gte=start, assigned_at__lt=end)
        .values_list("assigned_to").annotate(n=Count("id")).values_list("assigned_to", "n")
    )
    for waiter, done in sorted(by_waiter.items(), key=lambda item: -len(item[1])):
        report.waiters.append({
            "name": (waiter.get_full_name() or waiter.username) if waiter else "Unassigned",
            "assigned": assigned_counts.get(waiter.pk if waiter else None, 0),
            "completed": len(done),
            "avg_minutes": average(minutes_between(t.started_at, t.completed_at) for t in done if t.started_at),
            "late": sum(1 for t in done if t.due_at and t.completed_at > t.due_at),
        })

    for offset in range(days):
        day = start_date + timedelta(days=offset)
        day_start, day_end = period_bounds(day, day)
        day_tasks = [t for t in tasks if day_start <= t.completed_at < day_end]
        report.daily.append({
            "date": day,
            "sittings": sum(1 for a, _ in sittings if day_start <= a < day_end),
            "seated": sum(1 for r in seated if day_start <= r.seated_at < day_end),
            "guests": sum(r.party_size for r in seated if day_start <= r.seated_at < day_end),
            "tasks": len(day_tasks),
            "avg_cleaning": average(minutes_between(t.started_at, t.completed_at) for t in day_tasks if t.started_at),
            "inspections": inspections.filter(created_at__gte=day_start, created_at__lt=day_end).count(),
            "cancelled": bookings.filter(cancelled_at__gte=day_start, cancelled_at__lt=day_end).count(),
        })

    sources = dict(TableInspection.Source.choices)
    report.inspections_by_source = [
        (sources[row["source"]], row["n"]) for row in inspections.values("source").annotate(n=Count("id")).order_by("source")
    ]
    return report


def weekly_totals(report):
    """Totals of the daily rows (used as the weekly summary when the period is a week)."""
    return {
        "seated": sum(d["seated"] for d in report.daily),
        "guests": sum(d["guests"] for d in report.daily),
        "tasks": sum(d["tasks"] for d in report.daily),
        "inspections": sum(d["inspections"] for d in report.daily),
        "cancelled": sum(d["cancelled"] for d in report.daily),
    }

