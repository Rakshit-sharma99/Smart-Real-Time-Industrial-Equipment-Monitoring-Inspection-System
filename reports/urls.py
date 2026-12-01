# URL routes of the reports app. config/urls.py includes this file under "reports/", so the full
# addresses are /reports/, /reports/operations.pdf and /reports/table/<id>.pdf.

# path() maps one URL pattern to one view function.
from django.urls import path

# The view functions that handle each URL (reports/views.py).
from . import views

# Namespace, so templates can write {% url 'reports:home' %} without clashing with other apps' names.
app_name = "reports"

# Django checks these patterns in order and calls the first view whose pattern matches.
urlpatterns = [
    # /reports/ -> the manager's Reports page (figures, charts, staffing plan).
    path("", views.reports_home, name="home"),
    # /reports/operations.pdf -> the "Download PDF" button; the chosen period comes in the query string.
    path("operations.pdf", views.operations_pdf, name="operations_pdf"),
    # /reports/table/5.pdf -> history PDF for one table; <int:pk> captures the table id as an integer.
    path("table/<int:pk>.pdf", views.table_history_pdf, name="table_pdf"),
]
