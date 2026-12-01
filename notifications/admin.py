# This file registers the Notification model with Django's admin site (/admin/), so a superuser can
# browse, filter and search every notification. Django loads admin.py automatically for installed apps.

# admin: Django's admin framework (ModelAdmin and the @admin.register decorator).
from django.contrib import admin

# Notification: the model shown in the admin (notifications/models.py).
from .models import Notification


# @admin.register(Notification) is the same as admin.site.register(Notification, NotificationAdmin).
# ModelAdmin options below control the admin list page.
@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    # Columns shown in the list of notifications.
    list_display = ("title", "recipient", "kind", "is_read", "created_at")
    # Filters in the right sidebar: by kind, read/unread, and restaurant.
    list_filter = ("kind", "is_read", "restaurant")
    # Search box; "recipient__username" searches the related user's username (across the foreign key).
    search_fields = ("title", "message", "recipient__username")
    # Adds a year/month/day drill-down bar above the list, based on created_at.
    date_hierarchy = "created_at"
