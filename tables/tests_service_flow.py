"""Waiter-not-arrived alerts, the door queue with its next-free-table prediction, and the staffing plan."""
import json
from datetime import date, timedelta

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from cctv.models import Camera, TableZone
from core import services as overview
from core.testutils import make_manager, make_receptionist, make_restaurant, make_table, make_waiter
from notifications.models import Notification
from reports import analytics
from reservations import waitlist
from reservations.models import Reservation, WaitlistEntry
from tables import services
from tables.models import Cleanliness, RestaurantTable, TableStatusHistory

Source = TableStatusHistory.Source


def seat(table, minutes_ago=0):
    services.change_table_state(table, source=Source.OVERRIDE, is_occupied=True)
    if minutes_ago:
        RestaurantTable.objects.filter(pk=table.pk).update(occupied_since=timezone.now() - timedelta(minutes=minutes_ago))
    table.refresh_from_db()
    return table


def live(table):
    return services.with_status(services.live_tables(table.restaurant).filter(pk=table.pk))[0]


class FlowCase(TestCase):
    def setUp(self):
        cache.clear()
        self.restaurant = make_restaurant()
        self.manager = make_manager(self.restaurant)
        self.waiter = make_waiter(self.restaurant)
        self.receptionist = make_receptionist(self.restaurant)
        self.table = make_table(self.restaurant, 5, assigned_waiter=self.waiter)


class WaiterAlertTests(FlowCase):
    def test_guests_nobody_served_alert_the_waiter_once(self):
        seat(self.table, minutes_ago=6)
        self.assertTrue(live(self.table).waiter_late)
        self.assertEqual(services.notify_waiting_guests(self.restaurant), 1)
        self.assertEqual(services.notify_waiting_guests(self.restaurant), 0)  # once per sitting
        alert = Notification.objects.get(recipient=self.waiter, kind=Notification.Kind.WAITER_NEEDED)
        self.assertIn("Table 5: guests waiting 6 min", alert.title)
        self.assertTrue(Notification.objects.filter(recipient=self.manager, kind=Notification.Kind.WAITER_NEEDED).exists())
        # It is on the manager's to-do list with a one-tap "Call".
        items = overview.attention_items(self.restaurant, [live(self.table)])
        self.assertEqual((items[0]["title"], items[0]["action"]), ("guests waiting for a waiter", "call_waiter"))

    def test_no_alert_before_the_limit_or_once_a_waiter_came(self):
        seat(self.table, minutes_ago=3)
        self.assertEqual(services.notify_waiting_guests(self.restaurant), 0)
        RestaurantTable.objects.filter(pk=self.table.pk).update(occupied_since=timezone.now() - timedelta(minutes=9))
        services.mark_served(self.table)
        self.assertEqual(services.notify_waiting_guests(self.restaurant), 0)
        self.assertFalse(live(self.table).waiter_late)

    def test_new_guests_start_a_new_wait(self):
        seat(self.table)
        services.mark_served(self.table)
        services.change_table_state(self.table, source=Source.OVERRIDE, is_occupied=False, cleanliness=Cleanliness.CLEAN)
        seat(self.table)
        self.assertIsNone(self.table.served_at)

    @override_settings(DETECTION_API_TOKEN="cam-token")
    def test_camera_sees_a_waiter_standing_at_the_table(self):
        seat(self.table, minutes_ago=2)
        camera = Camera.objects.create(restaurant=self.restaurant, name="Hall", source_type="RTSP", source="rtsp://x/1")
        zone = TableZone.objects.create(camera=camera, table=self.table, points=[[0, 0], [1, 0], [1, 1], [0, 1]])
        payload = {"frame_jpeg": "", "width": 64, "height": 48, "detector": "YOLO", "detects_dishes": True,
                   "zones": {str(zone.pk): {"people": 2, "standing": 1, "dishes": 0, "confidence": 0.9,
                                            "occupied": True, "dishes_present": False}}}
        response = self.client.post(f"/api/v1/cameras/{camera.pk}/frame/", json.dumps(payload),
                                    content_type="application/json", HTTP_AUTHORIZATION="Token cam-token")
        self.assertEqual(response.status_code, 201)
        self.table.refresh_from_db()
        self.assertIsNotNone(self.table.served_at)

    def test_manager_calls_the_waiter(self):
        seat(self.table, minutes_ago=7)
        self.client.force_login(self.manager)
        response = self.client.post(reverse("tables:call_waiter", args=[self.table.pk]))
        self.assertRedirects(response, reverse("core:manager_dashboard"), fetch_redirect_response=False)
        self.assertTrue(Notification.objects.filter(recipient=self.waiter, title__startswith="Go to Table 5 now").exists())
        self.client.force_login(self.waiter)
        self.assertEqual(self.client.post(reverse("tables:call_waiter", args=[self.table.pk])).status_code, 403)


class QueueTests(FlowCase):
    def setUp(self):
        super().setUp()
        self.small = make_table(self.restaurant, 1, capacity=2, assigned_waiter=self.waiter)

    def test_first_party_gets_the_table_that_frees_up_first(self):
        seat(self.table, minutes_ago=80)   # 4 seats, about to finish (sitting 90 min by default)
        seat(self.small, minutes_ago=5)    # 2 seats, just sat down
        big = waitlist.add(self.restaurant, party_size=4, user=self.receptionist, customer_name="Rao")
        pair = waitlist.add(self.restaurant, party_size=2, user=self.receptionist)
        queue, _ = waitlist.plan(self.restaurant)
        self.assertEqual([row["forecast"].table.label for row in queue], ["Table 5", "Table 1"])
        self.assertEqual(queue[0]["minutes"], 10 + waitlist.DEFAULT_RESET)  # 90 - 80 + reset
        self.assertEqual(big.quoted_minutes, 18)
        self.assertGreater(queue[1]["minutes"], queue[0]["minutes"])
        self.assertEqual(pair.name, "Walk-in")

    def test_too_big_a_party_is_told_so(self):
        waitlist.add(self.restaurant, party_size=9, user=self.receptionist)
        queue, _ = waitlist.plan(self.restaurant)
        self.assertIsNone(queue[0]["forecast"])

    def test_seat_and_left_from_the_floor(self):
        entry = waitlist.add(self.restaurant, party_size=3, user=self.receptionist, customer_name="Iyer")
        self.assertEqual(entry.quoted_minutes, 0)  # T5 is free now
        self.client.force_login(self.receptionist)
        self.client.post(reverse("reservations:waitlist_seat", args=[entry.pk]), {"table": self.table.pk})
        entry.refresh_from_db()
        self.assertEqual(entry.status, WaitlistEntry.Status.SEATED)
        self.assertEqual(Reservation.objects.get(pk=entry.reservation_id).status, Reservation.Status.SEATED)
        other = waitlist.add(self.restaurant, party_size=2, user=self.receptionist)
        self.client.post(reverse("reservations:waitlist_left", args=[other.pk]))
        other.refresh_from_db()
        self.assertEqual(other.status, WaitlistEntry.Status.LEFT)
        page = self.client.get(reverse("reservations:desk"))
        self.assertContains(page, 'id="queueDrawer"')

    def test_waiter_cannot_manage_the_queue(self):
        self.client.force_login(self.waiter)
        response = self.client.post(reverse("reservations:waitlist_add"), {"wait-guests": 2})
        self.assertEqual(response.status_code, 403)


class StaffingPlanTests(TestCase):
    def test_busiest_hour_of_each_shift_sets_the_waiters(self):
        monday = date(2026, 11, 16)
        hours = list(range(11, 23))
        grid = {0: {h: 0 for h in hours}}
        grid[0][13], grid[0][20] = 3.0, 9.0
        plan = analytics.staffing_plan(grid, hours, tables_per_waiter=4)
        self.assertEqual(plan[0]["weekday"], "Mon")
        lunch, dinner = plan[0]["shifts"]
        self.assertEqual((lunch["name"], lunch["peak_hour"], lunch["waiters"]), ("Lunch", 13, 1))
        self.assertEqual((dinner["name"], dinner["peak_hour"], dinner["waiters"]), ("Dinner", 20, 3))
        self.assertEqual(monday.weekday(), 0)

    def test_busy_grid_averages_each_weekday(self):
        tz = timezone.get_current_timezone()
        monday = date(2026, 11, 16)
        start = timezone.make_aware(timezone.datetime(2026, 11, 16, 20, 0), tz)
        intervals = [(start, start + timedelta(minutes=60)),  # one table busy 20:00-21:00 on Monday
                     (start + timedelta(days=7), start + timedelta(days=7, minutes=30))]  # half an hour next Monday
        grid = analytics.busy_by_weekday(intervals, monday, 14, list(range(11, 23)))
        self.assertEqual(grid[0][20], 0.8)  # (60 + 30) / 2 Mondays / 60 = 0.75 -> 0.8
        self.assertEqual(grid[1][20], 0)


class RestaurantSwitchTests(TestCase):
    """A manager who runs two restaurants switches between them; nobody else can."""

    def setUp(self):
        cache.clear()
        self.first = make_restaurant()
        self.second = make_restaurant("Corner Kitchen", "corner")
        self.manager = make_manager(self.first)
        self.manager.profile.other_restaurants.add(self.second)
        self.waiter = make_waiter(self.first)
        Camera.objects.create(restaurant=self.first, name="Hall A", source_type="RTSP", source="rtsp://a/1")
        Camera.objects.create(restaurant=self.second, name="Hall B", source_type="RTSP", source="rtsp://b/1")

    def test_manager_switches_the_whole_app(self):
        self.client.force_login(self.manager)
        page = self.client.get(reverse("cctv:console"))
        self.assertContains(page, "Hall A")
        self.assertContains(page, 'class="restaurant-switch"')
        response = self.client.post(reverse("core:switch_restaurant"), {"restaurant": self.second.pk, "next": "/cctv/"})
        self.assertRedirects(response, "/cctv/", fetch_redirect_response=False)
        page = self.client.get(reverse("cctv:console"))
        self.assertContains(page, "Hall B")
        self.assertNotContains(page, "Hall A")
        self.assertContains(self.client.get(reverse("core:manager_dashboard")), "Corner Kitchen")

    def test_cannot_switch_to_a_restaurant_you_dont_run(self):
        stranger = make_restaurant("Elsewhere", "elsewhere")
        self.client.force_login(self.manager)
        self.assertEqual(self.client.post(reverse("core:switch_restaurant"), {"restaurant": stranger.pk}).status_code, 403)
        self.client.force_login(self.waiter)
        self.assertEqual(self.client.post(reverse("core:switch_restaurant"), {"restaurant": self.second.pk}).status_code, 403)

    def test_manager_of_a_second_restaurant_gets_its_notifications(self):
        from notifications import services as notifications
        from accounts.models import Role
        notifications.notify_roles(self.second, [Role.MANAGER], kind=Notification.Kind.RESERVATION_CREATED,
                                   title="New booking at Corner Kitchen")
        self.assertTrue(Notification.objects.filter(recipient=self.manager, title="New booking at Corner Kitchen").exists())
        # Waiters don't become staff of the second restaurant through someone else's link.
        self.assertNotIn(self.waiter, notifications.staff_with_roles(self.second, Role.MANAGER, Role.WAITER))

    def test_single_restaurant_manager_sees_no_switch(self):
        solo = make_manager(self.second, "solo_manager")
        self.client.force_login(solo)
        self.assertNotContains(self.client.get(reverse("cctv:console")), 'class="restaurant-switch"')

    def test_unsafe_next_is_ignored(self):
        self.client.force_login(self.manager)
        response = self.client.post(reverse("core:switch_restaurant"),
                                    {"restaurant": self.second.pk, "next": "https://evil.example/"})
        self.assertRedirects(response, reverse("cctv:console"), fetch_redirect_response=False)
