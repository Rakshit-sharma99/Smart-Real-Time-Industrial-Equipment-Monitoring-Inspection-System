"""Time-based alerts for cron / Task Scheduler (dashboards and cameras also run these once a minute):
overdue cleaning tasks, and seated guests no waiter has come to yet."""
from django.core.management.base import BaseCommand

from tables import services as table_services
from tables.models import Restaurant
from tasks import services


class Command(BaseCommand):
    help = "Send overdue-task and waiting-guest notifications for every restaurant."

    def handle(self, *args, **options):
        restaurants = list(Restaurant.objects.all())
        total = sum(services.notify_overdue_tasks(restaurant) for restaurant in restaurants)
        waiting = sum(table_services.notify_waiting_guests(restaurant) for restaurant in restaurants)
        self.stdout.write(f"{total} overdue task(s) notified, {waiting} table(s) waiting for a waiter.")
