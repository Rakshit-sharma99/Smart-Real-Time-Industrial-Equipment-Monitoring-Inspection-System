"""Reports pages and PDF downloads (managers only; checked before anything is generated)."""
# This file holds the three views of the reports app (routes in reports/urls.py):
#   reports_home      -> the Reports page (templates/reports/home.html)
#   operations_pdf    -> the "Download PDF" button on that page
#   table_history_pdf -> the table history PDF picked from the list of tables on that page
# The views only check access and pick the period; the numbers come from analytics.py and the
# PDF files are drawn by services.py.

# timedelta = a length of time; used to go back 6 days for the default 7-day period.
from datetime import timedelta

# Django's forms framework, used for the start/end date form (PeriodForm) that validates the period.
from django import forms
# HttpResponse lets us send raw bytes (the PDF) back to the browser with our own content type.
from django.http import HttpResponse
# get_object_or_404: fetch one row or show "404 Not Found"; render: fill an HTML template.
from django.shortcuts import get_object_or_404, render
# timezone.localdate() gives today's date in the restaurant's configured time zone.
from django.utils import timezone

# Mixin that adds Bootstrap CSS classes to every form field, so the date inputs look styled.
from core.forms import BootstrapFormMixin
# Decorator that only lets logged-in Managers who belong to a restaurant through (else 403/login).
from core.permissions import manager_required
# Table helpers used to find "stale" tables (live status of each table) for the warning on the page.
from tables import services as table_services
# The table model, for the table list on the page and for the table history PDF.
from tables.models import RestaurantTable

# analytics = calculates the report figures; services = builds the PDF files.
from . import analytics, services


# The period form shown at the top of the Reports page (two date pickers: start and end).
# It is a plain Form (not a ModelForm) because nothing is saved; it only validates the chosen dates.
class PeriodForm(BootstrapFormMixin, forms.Form):
    # DateField turns the text "2026-11-01" into a Python date; type="date" shows the browser's date picker.
    start = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    end = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))

    # clean() is Django's hook for checks that involve more than one field. It runs from is_valid(),
    # after each field has been converted on its own. Here it is the period validation.
    def clean(self):
        cleaned = super().clean()
        # .get() because a field that failed its own check (e.g. not a date) is missing from cleaned.
        start, end = cleaned.get("start"), cleaned.get("end")
        if start and end:
            # Rule 1: the end date may not be before the start date.
            if end < start:
                self.add_error("end", "The end date is before the start date.")
            # Rule 2: at most MAX_DAYS (31) days, counting both ends (+1), to keep the report fast.
            elif (end - start).days + 1 > analytics.MAX_DAYS:
                self.add_error("end", f"Choose at most {analytics.MAX_DAYS} days.")
        return cleaned


# Reads the period from the URL query string (?start=...&end=...). Used by reports_home and operations_pdf.
# Returns (form, start_date, end_date). If nothing was given, or the dates are invalid, it falls back
# to the last 7 days; the form is still returned so the page can show its error messages.
def chosen_period(request):
    """Period from the query string (default: the last 7 days including today)."""
    today = timezone.localdate()
    # request.GET or None: an empty query string gives an unbound form (no validation, no errors shown).
    # initial= only fills the date boxes when the page is first opened.
    form = PeriodForm(request.GET or None, initial={"start": today - timedelta(days=6), "end": today})
    # Use the user's dates only if they were submitted and passed PeriodForm.clean().
    if form.is_bound and form.is_valid():
        return form, form.cleaned_data["start"], form.cleaned_data["end"]
    # Default period: today and the 6 days before it = 7 days.
    return form, today - timedelta(days=6), today


# Wraps PDF bytes in an HTTP response for download. Used by both PDF views below.
def pdf_response(pdf_bytes, filename):
    # content_type tells the browser the body is a PDF file, not an HTML page.
    response = HttpResponse(pdf_bytes, content_type="application/pdf")
    # Content-Disposition "attachment" makes the browser download the file under this file name.
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    # The report holds private business data: do not let browsers or proxies store a copy.
    response["Cache-Control"] = "private, no-store"
    return response


# Turns report.busy_grid (weekday -> hour -> average busy tables) into rows for the busy-hours heat map
# on the Reports page. Each cell gets a shade 0-4 so the template can colour busier hours darker.
def busy_rows(report):
    """The busy-hours grid as rows of (weekday, [(value, shade 0-4), ...]) - shade relative to the busiest cell."""
    # The busiest value in the whole grid (0 if the grid is empty); every shade is relative to it.
    top = max((v for by_hour in report.busy_grid.values() for v in by_hour.values()), default=0)
    rows = []
    # Sorted so Monday (0) comes first and Sunday (6) last.
    for weekday, by_hour in sorted(report.busy_grid.items()):
        # Shade 0 = no tables busy. Otherwise 1-4 by share of the busiest value: up to 25% -> 1, ... over
        # 75% -> 4. The tiny 1e-9 keeps exact boundaries (e.g. exactly 50%) in the lower band.
        cells = [(by_hour[h], 0 if not by_hour[h] or not top else min(4, 1 + int(4 * by_hour[h] / top - 1e-9)))
                 for h in report.busy_hours]
        # Weekday number -> short name ("Mon") for the row heading.
        rows.append((analytics.WEEKDAYS[weekday], cells))
    return rows


# The Reports page: GET /reports/ (optionally ?start=...&end=...). Managers only.
# Calculates the operations report for the manager's restaurant and renders templates/reports/home.html.
@manager_required
def reports_home(request):
    form, start, end = chosen_period(request)
    # request.restaurant is set by core/middleware.py: every figure is limited to the manager's own restaurant.
    report = analytics.operations_report(request.restaurant, start, end)
    # render() fills the template with this context dictionary and returns the HTML page.
    return render(request, "reports/home.html", {
        # The period form, the report object, and totals of the daily rows (shown as "week total").
        "form": form, "report": report, "week": analytics.weekly_totals(report),
        # Labels ("18:00") and values for the peak-hours chart; the template passes them to JavaScript
        # with json_script.
        "peak_labels": [f"{hour:02d}:00" for hour, _ in report.peak_hours],
        "peak_values": [value for _, value in report.peak_hours],
        # Rows of the busy-hours heat map (see busy_rows above).
        "busy_rows": busy_rows(report),
        # All tables of this restaurant, for the drop-down that downloads a table history PDF.
        "tables": RestaurantTable.objects.filter(restaurant=request.restaurant).order_by("number"),
        # Active tables that with_status() marks as stale (seated or waiting for cleaning for longer than
        # the restaurant's stale limit), listed in a warning so the manager can check them.
        "stale_tables": [t for t in table_services.with_status(table_services.live_tables(request.restaurant)
                                                                .filter(is_active=True).order_by("number")) if t.is_stale],
        # The current query string, so the "Download PDF" link sends the same period to operations_pdf.
        "query": request.GET.urlencode(),
        "page_title": "Reports",
    })


# "Download PDF" button: GET /reports/operations.pdf?start=...&end=... Managers only.
# Same period and same calculation as the Reports page, returned as a downloadable PDF file.
@manager_required
def operations_pdf(request):
    # The form itself is not needed here (no page is shown), so it is thrown away with "_".
    _, start, end = chosen_period(request)
    report = analytics.operations_report(request.restaurant, start, end)
    # services.py draws the PDF with ReportLab and returns its bytes.
    pdf = services.build_operations_pdf(request.restaurant, report)
    # File name like operations_<restaurant-slug>_<start>_<end>.pdf, with unsafe characters removed.
    return pdf_response(pdf, services.safe_filename("operations", request.restaurant.slug, start, end))


# Table history PDF: GET /reports/table/<pk>.pdf, chosen from the table list on the Reports page. Managers only.
# Lists the last 30 days of inspections, status changes, tasks and reservations of one table.
@manager_required
def table_history_pdf(request, pk):
    # restaurant=request.restaurant is the restaurant scoping: a table of another restaurant gives 404,
    # so a manager cannot download another restaurant's data by changing the id in the URL.
    # select_related loads the restaurant and section in the same query (their names appear in the PDF).
    table = get_object_or_404(RestaurantTable.objects.select_related("restaurant", "section"),
                              pk=pk, restaurant=request.restaurant)
    pdf = services.build_table_history_pdf(table)
    # File name like table_<label>_<today>.pdf.
    return pdf_response(pdf, services.safe_filename("table", table.label, timezone.localdate()))
