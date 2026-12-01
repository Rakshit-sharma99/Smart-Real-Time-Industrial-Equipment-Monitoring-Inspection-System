"""
PDF reports (ReportLab platypus): the operations report and a table history.

Shared layout: header with app and report name, footer with generation time
and "Page X of Y", tables that repeat their header row across pages.
Authorization happens in the views BEFORE these functions are called.
"""
# This file turns data into PDF files using the ReportLab library. It is called only from
# reports/views.py: build_operations_pdf for the "Download PDF" button and build_table_history_pdf
# for the table history PDF. Each returns the PDF as bytes; the view sends them to the browser.
# "Platypus" is ReportLab's layout engine: we make a list of blocks (the "story": headings,
# paragraphs, tables) and it flows them onto as many A4 pages as needed.

# io.BytesIO = a file that lives in memory, so the PDF is written to RAM instead of to disk.
import io
# Regular expressions, used to strip unsafe characters out of the download file name.
import re
# timedelta, to go back N days for the table history ("last 30 days").
from datetime import timedelta
# escape() turns &, < and > into &amp; &lt; &gt;. ReportLab Paragraphs read a small HTML-like markup,
# so user text (names, notes) must be escaped or a "<" in it would break the PDF.
from xml.sax.saxutils import escape

# settings gives APP_NAME, COLLEGE_NAME and TEAM_NAMES for the page header and footer.
from django.conf import settings
# timezone: current time and conversion of stored UTC times to the local time zone.
from django.utils import timezone
# ReportLab pieces:
# colors = colour objects; A4 = page size (width, height) in points; mm = 1 millimetre in points.
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
# Text styles: getSampleStyleSheet gives ReportLab's default styles; ParagraphStyle makes our own from them.
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
# canvas = the low-level drawing surface of a PDF page (we extend it for "Page X of Y").
from reportlab.pdfgen import canvas
# Platypus building blocks: Paragraph (wrapped text), SimpleDocTemplate (the document and its page
# margins), Spacer (empty gap), Table and TableStyle (grids of cells and their look).
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

# Models read for the table history PDF (inspections, bookings) and the TableStatus labels.
from inspections.models import TableInspection
from reservations.models import Reservation
from tables.models import TableStatus

# ESTIMATE marks figures that are calculated with an assumption (see analytics.py), shown as "Estimate".
from .analytics import ESTIMATE

# Colours used throughout the PDFs (hex codes like CSS): main text, grey text, lines, header row, accent.
INK = colors.HexColor("#1c1f23")
MUTED = colors.HexColor("#6b7280")
BORDER = colors.HexColor("#e6e6e3")
HEADER_BG = colors.HexColor("#f3f3f0")
ACCENT = colors.HexColor("#0f766e")

# Text styles, built once when the module loads. Each one starts from a ReportLab sample style
# (parent=...) and changes size, line spacing (leading), colour and spacing before/after.
styles = getSampleStyleSheet()
TITLE = ParagraphStyle("Title", parent=styles["Heading1"], fontSize=16, textColor=INK, spaceAfter=2)
H2 = ParagraphStyle("H2", parent=styles["Heading2"], fontSize=11.5, textColor=INK, spaceBefore=10, spaceAfter=4)
BODY = ParagraphStyle("Body", parent=styles["BodyText"], fontSize=9, leading=12, textColor=INK)
SMALL = ParagraphStyle("Small", parent=BODY, fontSize=8, leading=10, textColor=MUTED)
CELL = ParagraphStyle("Cell", parent=BODY, fontSize=8.5, leading=11)


# A canvas that can print "Page X of Y". Normally a page is written out as soon as it is finished, when
# the total is still unknown. This class holds every page back, and when the document is saved it
# knows the total, draws the page number on each page and only then writes them. build_pdf uses it.
class NumberedCanvas(canvas.Canvas):
    """Canvas that knows the total page count, so the footer can say "Page X of Y"."""

    # Same set-up as a normal canvas, plus an empty list to keep the finished pages in.
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._saved_pages = []

    # Called by ReportLab at the end of each page. Instead of writing the page, save a copy of the
    # canvas state (everything drawn on it) and start a fresh page.
    def showPage(self):
        self._saved_pages.append(dict(self.__dict__))
        self._startPage()

    # Called once at the very end. Now the total number of pages is known.
    def save(self):
        total = len(self._saved_pages)
        for page_state in self._saved_pages:
            # Put the saved page back on the canvas.
            self.__dict__.update(page_state)
            # Draw "Page X of Y" at the bottom right (18 mm from the right edge, 10 mm from the bottom).
            self.setFont("Helvetica", 8)
            self.setFillColor(MUTED)
            self.drawRightString(A4[0] - 18 * mm, 10 * mm, f"Page {self._pageNumber} of {total}")
            # Now really write the page, using the normal Canvas method.
            super().showPage()
        # Finish the PDF file.
        super().save()


# Builds a safe download file name from several parts. Used by the views for the Content-Disposition header.
def safe_filename(*parts):
    """operations_copper-fork_2026-11-01_2026-11-07.pdf - letters, digits, dot, dash and underscore only."""
    # Join all parts (strings, dates...) with "_".
    name = "_".join(str(part) for part in parts)
    # Replace any run of other characters (spaces, quotes, slashes) with "_", so the name cannot break
    # the HTTP header or point to another folder; trim "_" at the ends and add ".pdf".
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_") + ".pdf"


# Makes any value safe to put inside a ReportLab Paragraph: None -> "", markup characters escaped,
# and line breaks turned into <br/> so multi-line notes keep their lines.
def text(value):
    return escape(str(value if value is not None else "")).replace("\n", "<br/>")


# Formats a stored date-time in local time (e.g. "01 Nov 2026 19:30"), or "-" if it is empty.
def local(dt, fmt="%d %b %Y %H:%M"):
    return timezone.localtime(dt).strftime(fmt) if dt else "-"


# Makes a styled ReportLab table from rows (a list of lists) and column widths. Used for every table
# in both PDFs. With header=True the first row is the header: shaded, bold, repeated on every page.
def grid(rows, widths, header=True):
    """A styled table that splits across pages and repeats its header row."""
    # repeatRows=1: when the table continues on the next page, its first row is drawn again.
    result = Table(rows, colWidths=widths, repeatRows=1 if header else 0)
    # Each style command is (command, first cell, last cell, values...). Cells are (column, row) and
    # -1 means "the last one", so (0, 0) to (-1, -1) is the whole table.
    style = [
        ("FONT", (0, 0), (-1, -1), "Helvetica", 8.5),
        ("TEXTCOLOR", (0, 0), (-1, -1), INK),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        # A thin line under every row and a border round the whole table.
        ("LINEBELOW", (0, 0), (-1, -1), 0.4, BORDER),
        ("BOX", (0, 0), (-1, -1), 0.6, BORDER),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]
    if header:
        # (0, 0) to (-1, 0) = the first row only: light background and bold font.
        style += [("BACKGROUND", (0, 0), (-1, 0), HEADER_BG), ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 8)]
    result.setStyle(TableStyle(style))
    return result


# Turns a story (list of Paragraphs, Tables, Spacers) into a finished A4 PDF and returns its bytes.
# Shared by both PDFs. compress=False writes an uncompressed PDF (bigger file, readable as text).
def build_pdf(story, title, compress=True):
    # The PDF is written into memory, not to a file on disk.
    buffer = io.BytesIO()
    # The time the PDF was made, shown in the footer.
    generated = timezone.localtime().strftime("%d %b %Y, %H:%M")
    # Optional footer text: college and team names from settings, skipping the empty ones.
    footer_left = " · ".join(part for part in [settings.COLLEGE_NAME, settings.TEAM_NAMES] if part)

    # Draws the header and footer. ReportLab calls it for every page (see doc.build below) with the
    # page's canvas (pdf) and the document (doc).
    def decorate(pdf, doc):
        # Remember the current font/colour, so our changes do not affect the page content.
        pdf.saveState()
        width, height = A4
        # Header left: app name in bold accent colour. Positions are measured from the bottom-left corner.
        pdf.setFillColor(ACCENT)
        pdf.setFont("Helvetica-Bold", 11)
        pdf.drawString(18 * mm, height - 14 * mm, settings.APP_NAME)
        # Header right: the report title in grey.
        pdf.setFillColor(MUTED)
        pdf.setFont("Helvetica", 9)
        pdf.drawRightString(width - 18 * mm, height - 14 * mm, title)
        # A line under the header and a line above the footer.
        pdf.setStrokeColor(BORDER)
        pdf.line(18 * mm, height - 17 * mm, width - 18 * mm, height - 17 * mm)
        pdf.line(18 * mm, 15 * mm, width - 18 * mm, 15 * mm)
        # Footer left: when it was generated (+ college/team names). "Page X of Y" is added by NumberedCanvas.
        pdf.setFont("Helvetica", 8)
        pdf.drawString(18 * mm, 10 * mm, f"Generated {generated}" + (f" · {footer_left}" if footer_left else ""))
        pdf.restoreState()

    # The document: A4 pages, PDF title/author metadata, compression on/off, and page margins that
    # leave room for the header and footer.
    doc = SimpleDocTemplate(buffer, pagesize=A4, title=title, author=settings.APP_NAME,
                            pageCompression=1 if compress else 0,
                            leftMargin=18 * mm, rightMargin=18 * mm, topMargin=24 * mm, bottomMargin=22 * mm)
    # Lay out the story over as many pages as needed, calling decorate on each page and using
    # NumberedCanvas so the page numbers can be added at the end.
    doc.build(story, onFirstPage=decorate, onLaterPages=decorate, canvasmaker=NumberedCanvas)
    # All bytes of the finished PDF.
    return buffer.getvalue()


# Formats a figure for a table cell: None -> "-", floats in short form (12.0 -> "12"), plus the unit.
def fmt(value, unit=""):
    if value is None:
        return "-"
    # :g drops unneeded zeros from floats; strip() removes the trailing space when there is no unit.
    return f"{value:g} {unit}".strip() if isinstance(value, float) else f"{value} {unit}".strip()


# --- Operations report ---------------------------------------------------------------------


# Builds the operations report PDF ("Download PDF" on the Reports page, via views.operations_pdf).
# `report` is the OperationsReport already calculated by analytics.operations_report, so the PDF shows
# the same numbers as the page. Returns the PDF bytes.
def build_operations_pdf(restaurant, report, compress=True):
    # Period text, e.g. "01 Nov 2026 – 07 Nov 2026 (7 days)" ("day" without "s" when it is 1 day).
    period = f"{report.start_date:%d %b %Y} – {report.end_date:%d %b %Y} ({report.days} day{'s' if report.days != 1 else ''})"
    # The story starts with the title, restaurant name and period, and the Measured/Estimate explanation.
    story = [
        Paragraph("Operations report", TITLE),
        Paragraph(f"{text(restaurant.name)} · {period}", SMALL),
        Spacer(1, 8),
        Paragraph("Measured = counted or timed from recorded events. Estimate = calculated from measured data "
                  "with the assumption shown.", SMALL),
        Paragraph("Summary", H2),
    ]
    # Summary table: one row per Figure (label, value with unit, Measured/Estimate, how it is calculated).
    rows = [["Figure", "Value", "Type", "How it is calculated"]]
    for figure in report.figures:
        # Long texts go in Paragraphs so they wrap inside the cell instead of running over the edge.
        rows.append([Paragraph(text(figure.label), CELL), fmt(figure.value, figure.unit),
                     "Estimate" if figure.kind == ESTIMATE else "Measured", Paragraph(text(figure.note) or "-", CELL)])
    story.append(grid(rows, [58 * mm, 24 * mm, 20 * mm, 72 * mm]))

    # Per-waiter task statistics, or a short message when no tasks were completed in the period.
    story.append(Paragraph("Waiter task statistics", H2))
    if report.waiters:
        rows = [["Waiter", "Assigned", "Completed", "Avg minutes", "Late"]]
        rows += [[w["name"], w["assigned"], w["completed"], fmt(w["avg_minutes"]), w["late"]] for w in report.waiters]
        story.append(grid(rows, [64 * mm, 26 * mm, 26 * mm, 30 * mm, 28 * mm]))
    else:
        story.append(Paragraph("No tasks completed in this period.", BODY))

    # One row per day of the period (from report.daily); "%a %d %b" gives e.g. "Mon 02 Nov".
    story.append(Paragraph("Daily summary", H2))
    rows = [["Date", "Tables seated", "Bookings", "Guests", "Tasks done", "Avg cleaning (min)", "Inspections", "Cancelled"]]
    rows += [[f"{d['date']:%a %d %b}", d["sittings"], d["seated"], d["guests"], d["tasks"], fmt(d["avg_cleaning"]),
              d["inspections"], d["cancelled"]] for d in report.daily]
    story.append(grid(rows, [26 * mm, 22 * mm, 18 * mm, 16 * mm, 20 * mm, 30 * mm, 22 * mm, 20 * mm]))

    # Peak occupancy: only the hours in which at least some table was occupied.
    story.append(Paragraph("Peak occupancy (estimate: average occupied tables per hour of day)", H2))
    busy = [(hour, value) for hour, value in report.peak_hours if value > 0]
    if busy:
        # Hour shown as a range, e.g. "18:00–19:00", value with 2 decimals.
        rows = [["Hour", "Avg occupied tables"]] + [[f"{hour:02d}:00–{hour + 1:02d}:00", f"{value:.2f}"] for hour, value in busy]
        story.append(grid(rows, [50 * mm, 50 * mm]))
    else:
        story.append(Paragraph("No occupancy recorded in this period.", BODY))

    # Inspections counted per source (from report.inspections_by_source).
    story.append(Paragraph("Inspections by source", H2))
    rows = [["Source", "Inspections"]] + [[label, count] for label, count in report.inspections_by_source]
    # len(rows) > 1 means there is at least one data row besides the header.
    story.append(grid(rows, [90 * mm, 40 * mm]) if len(rows) > 1 else Paragraph("No inspections in this period.", BODY))
    return build_pdf(story, "Operations report", compress=compress)


# --- Table history ----------------------------------------------------------------------------------


# Builds the history PDF of one table (views.table_history_pdf, chosen on the Reports page).
# The view has already checked that the table belongs to the manager's restaurant.
# Four sections over the last `days` days: inspections, status changes, waiter tasks, reservations.
def build_table_history_pdf(table, days=30, compress=True):
    # Start of the time window: now minus 30 days (by default).
    since = timezone.now() - timedelta(days=days)
    story = [
        Paragraph(f"Table {text(table.label)} history", TITLE),
        Paragraph(f"{text(table.restaurant.name)} · {text(table.section.name)} · {table.capacity} seats · "
                  f"last {days} days", SMALL),
        Paragraph("Inspections", H2),
    ]
    # Inspections of this table in the window; select_related fetches the inspector in the same query.
    inspections = TableInspection.objects.filter(table=table, created_at__gte=since).select_related("inspector")
    rows = [["When", "Source", "By", "Seated", "Dishes", "Result"]]
    for i in inspections:
        # Who inspected: the staff member's name, else the camera's device id, else just "camera".
        by = (i.inspector.get_full_name() or i.inspector.username) if i.inspector else (i.device_id or "camera")
        # The table status the inspection led to, as its readable label.
        result = TableStatus(i.resulting_status).label if i.resulting_status else "-"
        # get_source_display() is Django's automatic method that returns the label of a choices field.
        rows.append([local(i.created_at), i.get_source_display(), Paragraph(text(by), CELL),
                     "yes" if i.customers_present else "no", "yes" if i.dishes_present else "no", result])
    story.append(grid(rows, [30 * mm, 34 * mm, 34 * mm, 16 * mm, 16 * mm, 44 * mm]) if len(rows) > 1
                 else Paragraph("No inspections.", BODY))

    # Status changes from the audit log (TableStatusHistory, reached through related_name "status_history").
    story.append(Paragraph("Status changes (audit log)", H2))
    history = table.status_history.filter(created_at__gte=since).select_related("changed_by")
    rows = [["When", "From", "To", "Source", "By", "Note"]]
    for h in history:
        # From/To status labels, what caused the change, who made it ("-" for automatic changes), and the note.
        rows.append([local(h.created_at), h.get_from_status_display() or "-", h.get_to_status_display(),
                     h.get_source_display(), (h.changed_by.get_full_name() or h.changed_by.username) if h.changed_by else "-",
                     Paragraph(text(h.note), CELL)])
    story.append(grid(rows, [27 * mm, 28 * mm, 28 * mm, 26 * mm, 25 * mm, 40 * mm]) if len(rows) > 1
                 else Paragraph("No changes.", BODY))

    # Waiter tasks created for this table in the window (related_name "tasks" on WaiterTask.table).
    story.append(Paragraph("Waiter tasks", H2))
    tasks = table.tasks.filter(created_at__gte=since).select_related("assigned_to")
    rows = [["Task", "Type", "Waiter", "Status", "Created", "Minutes"]]
    for t in tasks:
        # "Minutes" = duration_minutes, the time from start to completion (empty until both are known).
        rows.append([t.task_code, Paragraph(text(t.get_task_type_display()), CELL),
                     (t.assigned_to.get_full_name() or t.assigned_to.username) if t.assigned_to else "-",
                     t.get_status_display(), local(t.created_at), fmt(t.duration_minutes)])
    story.append(grid(rows, [20 * mm, 46 * mm, 34 * mm, 24 * mm, 30 * mm, 20 * mm]) if len(rows) > 1
                 else Paragraph("No tasks.", BODY))

    # Reservations for this table starting in the window; cancelled bookings are left out.
    story.append(Paragraph("Reservations", H2))
    bookings = table.reservations.filter(start_at__gte=since).exclude(status=Reservation.Status.CANCELLED)
    rows = [["Booking", "Guests", "Start", "Status", "Seated", "Completed"]]
    for r in bookings:
        rows.append([r.reference, r.party_size, local(r.start_at), r.get_status_display(), local(r.seated_at), local(r.completed_at)])
    story.append(grid(rows, [22 * mm, 16 * mm, 32 * mm, 24 * mm, 32 * mm, 32 * mm]) if len(rows) > 1
                 else Paragraph("No reservations.", BODY))
    return build_pdf(story, f"Table {table.label} history", compress=compress)
