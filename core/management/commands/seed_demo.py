"""
Demo data for RestaurantSpy (DEBUG only).

    python manage.py seed_demo           # create anything that is missing
    python manage.py seed_demo --reset   # wipe the demo restaurants' data first
    python manage.py seed_demo --clear-history   # keep setup, forget everything recorded so far

Two restaurants, each built from its own CCTV video in cctv/demo/ (6 four-seat tables, T1-T3 at the
back and T4-T6 at the front, left to right, and the 2 staff seen in the video):

  The Copper Fork   restaurant_cctv.mp4    Wasim (T1, T4, T5) and Wren (T2, T3, T6)
  The Corner Kitchen restaurant_6tables.mp4 Kabir (T1, T2, T4) and Kiran (T3, T5, T6)

One manager (Meera) runs both and switches between them on the Cameras page. Each restaurant has
its own receptionist(s). Nothing is invented: no past bookings, tasks or inspections. Every figure in
the app (live floor, occupancy, peak hours, staffing, turnover) comes from what each "Main hall"
camera records as it plays its video with a zone per table: `python manage.py run_cameras`.
"""
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from accounts.models import Role
from cctv.models import Camera, TableZone
from inspections.models import TableInspection
from notifications.models import Notification
from reservations.models import Reservation, WaitlistEntry
from tables.models import Cleanliness, Restaurant, RestaurantSection, RestaurantTable, TableStatusHistory
from tasks.models import WaiterTask

DEMO_DIR = Path(settings.BASE_DIR) / "cctv" / "demo"
MANAGER = ("manager_demo", "Meera", "Manager")
RESTAURANTS = [
    {
        "slug": "copper-fork", "name": "The Copper Fork", "address": "14 Lake Road",
        "video": DEMO_DIR / "restaurant_cctv.mp4",
        # username, first, last, role
        "staff": [("waiter_demo", "Wasim", "Waiter", Role.WAITER), ("waiter2_demo", "Wren", "Waiter", Role.WAITER),
                  ("reception_demo", "Riya", "Reception", Role.RECEPTIONIST),
                  ("reception2_demo", "Rohan", "Reception", Role.RECEPTIONIST)],
        "tables": {1: "waiter_demo", 2: "waiter2_demo", 3: "waiter2_demo",
                   4: "waiter_demo", 5: "waiter_demo", 6: "waiter2_demo"},
        # Each table's area in the video (fractions of width / height), covering the table and its chairs.
        "zones": {1: (0.230, 0.312, 0.375, 0.528), 2: (0.434, 0.319, 0.578, 0.549), 3: (0.664, 0.403, 0.867, 0.674),
                  4: (0.102, 0.535, 0.336, 0.917), 5: (0.336, 0.590, 0.555, 0.979), 6: (0.613, 0.653, 0.816, 0.993)},
    },
    {
        "slug": "corner-kitchen", "name": "The Corner Kitchen", "address": "8 Market Street",
        "video": DEMO_DIR / "restaurant_6tables.mp4",
        "staff": [("waiter3_demo", "Kabir", "Waiter", Role.WAITER), ("waiter4_demo", "Kiran", "Waiter", Role.WAITER),
                  ("reception3_demo", "Neha", "Reception", Role.RECEPTIONIST)],
        "tables": {1: "waiter3_demo", 2: "waiter3_demo", 3: "waiter4_demo",
                   4: "waiter3_demo", 5: "waiter4_demo", 6: "waiter4_demo"},
        "zones": {1: (0.141, 0.257, 0.344, 0.525), 2: (0.395, 0.250, 0.582, 0.535), 3: (0.633, 0.194, 0.852, 0.549),
                  4: (0.016, 0.528, 0.293, 0.986), 5: (0.344, 0.539, 0.637, 0.986), 6: (0.688, 0.553, 0.973, 0.986)},
    },
]
SECTIONS = [("Main hall", "Ground floor")]
SEATS = 4

class Command(BaseCommand):
    help = "Create the demo restaurants, staff, tables and cameras (DEBUG only). No invented history."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="Delete the demo restaurant's data first.")
        parser.add_argument("--clear-history", action="store_true",
                            help="Keep restaurants, staff, tables and cameras; delete every booking, task, inspection, "
                                 "alert and status change so far, and set all tables free and clean.")

    def handle(self, *args, **options):
        if not (settings.DEBUG or settings.ALLOW_DEMO_SEED):
            raise CommandError("seed_demo only runs with DEBUG=True, or ALLOW_DEMO_SEED=true for a hosted demo.")
        if not settings.DEMO_PASSWORD:
            raise CommandError("DEMO_PASSWORD is empty. Set it in .env first.")
        existing = list(Restaurant.objects.filter(slug__in=[config["slug"] for config in RESTAURANTS]))
        if options["clear_history"] and not options["reset"] and len(existing) == len(RESTAURANTS):
            # Only the history: cameras, zones, tables and staff stay exactly as they were set up in the app.
            with transaction.atomic():
                for self.restaurant in existing:
                    self.clear_history()
            self.stdout.write(self.style.SUCCESS("History cleared. Cameras, zones, tables and staff are unchanged."))
            return
        with transaction.atomic():
            if options["reset"]:
                self.reset()
            manager, restaurants = None, []
            for config in RESTAURANTS:
                self.config = config
                self.restaurant = self.seed_restaurant()
                restaurants.append(self.restaurant)
                if manager is None:
                    manager = self.seed_user(*MANAGER, Role.MANAGER)  # works for the first, also runs the others
                self.users = {"manager_demo": manager}
                self.users.update({username: self.seed_user(username, first, last, role)
                                   for username, first, last, role in config["staff"]})
                self.tables = self.seed_tables()
                self.seed_camera()
                if options["clear_history"]:
                    self.clear_history()
            manager.profile.other_restaurants.set(restaurants[1:])
        self.stdout.write(self.style.SUCCESS("Demo data ready."))
        self.stdout.write(f"  Manager: {MANAGER[0]} runs {', '.join(r.name for r in restaurants)} (switch on the Cameras page)")
        for config, restaurant in zip(RESTAURANTS, restaurants):
            self.stdout.write(f"  {restaurant.name}: 6 tables, camera video {config['video'].name}, staff "
                              f"{', '.join(u[0] for u in config['staff'])}")
        self.stdout.write("  Password for all: DEMO_PASSWORD in .env. Start the cameras with: python manage.py run_cameras")

    # --- steps -----------------------------------------------------------------

    def reset(self):
        """Delete both demo restaurants: their records first, then the staff, then the restaurants
        (the manager works across both, so no restaurant can go before the other's records are gone)."""
        restaurants = list(Restaurant.objects.filter(slug__in=[config["slug"] for config in RESTAURANTS]))
        for restaurant in restaurants:
            for photo_inspection in TableInspection.objects.filter(table__restaurant=restaurant):
                for photo in photo_inspection.photos.all():
                    photo.image.delete(save=False)
            Notification.objects.filter(restaurant=restaurant).delete()
            TableInspection.objects.filter(table__restaurant=restaurant).delete()
            WaiterTask.objects.filter(restaurant=restaurant).delete()
            WaitlistEntry.objects.filter(restaurant=restaurant).delete()
            Reservation.objects.filter(restaurant=restaurant).delete()
            Camera.objects.filter(restaurant=restaurant).delete()
            RestaurantTable.objects.filter(restaurant=restaurant).delete()
        usernames = [MANAGER[0]] + [u[0] for config in RESTAURANTS for u in config["staff"]]
        User.objects.filter(username__in=usernames).delete()
        User.objects.filter(profile__restaurant__in=restaurants).delete()  # any other staff added in the app
        for restaurant in restaurants:
            restaurant.sections.all().delete()
            restaurant.delete()
        self.stdout.write("Existing demo data deleted.")

    def seed_restaurant(self):
        restaurant, _ = Restaurant.objects.get_or_create(
            slug=self.config["slug"], defaults={"name": self.config["name"], "address": self.config["address"]}
        )
        for order, (name, floor) in enumerate(SECTIONS, start=1):
            RestaurantSection.objects.get_or_create(restaurant=restaurant, name=name, defaults={"floor": floor, "sort_order": order})
        return restaurant

    def seed_user(self, username, first, last, role):
        user, created = User.objects.get_or_create(
            username=username, defaults={"first_name": first, "last_name": last, "email": f"{username}@example.com"}
        )
        if created:
            user.set_password(settings.DEMO_PASSWORD)
            user.save()
        user.profile.role, user.profile.restaurant = role, self.restaurant
        user.profile.save()
        return user

    def seed_tables(self):
        section = self.restaurant.sections.order_by("sort_order").first()
        result = {}
        for number, waiter in self.config["tables"].items():
            table, created = RestaurantTable.objects.get_or_create(
                restaurant=self.restaurant, number=number,
                defaults={"section": section, "capacity": SEATS, "assigned_waiter": self.users[waiter]},
            )
            if created:
                TableStatusHistory.objects.create(table=table, to_status="READY", is_occupied=False, cleanliness=Cleanliness.CLEAN,
                                                  is_blocked=False, source=TableStatusHistory.Source.SETUP, note="Table created")
            result[number] = table
        return result

    def clear_history(self):
        """Forget everything recorded so far; the cameras start the history again from the video."""
        restaurant = self.restaurant
        for inspection in TableInspection.objects.filter(table__restaurant=restaurant):
            for photo in inspection.photos.all():
                photo.image.delete(save=False)
        Notification.objects.filter(restaurant=restaurant).delete()
        TableInspection.objects.filter(table__restaurant=restaurant).delete()
        WaiterTask.objects.filter(restaurant=restaurant).delete()
        WaitlistEntry.objects.filter(restaurant=restaurant).delete()
        Reservation.objects.filter(restaurant=restaurant).delete()
        TableStatusHistory.objects.filter(table__restaurant=restaurant).exclude(source=TableStatusHistory.Source.SETUP).delete()
        now = timezone.now()
        RestaurantTable.objects.filter(restaurant=restaurant).update(
            is_occupied=False, cleanliness=Cleanliness.CLEAN, is_blocked=False, block_reason="", occupied_since=None,
            dirty_since=None, last_inspected_at=None,
            served_at=None, waiter_alert_at=None, status_updated_at=now)
        self.stdout.write(f"  {restaurant.name}: history cleared, all tables free and clean.")

    def seed_camera(self):
        """The "Main hall" camera plays the demo video (falls back to webcam 0 if the file is missing)
        with one zone per table. Low confidence because plates and cups are small from the ceiling."""
        video = self.config["video"]
        has_video = video.exists()
        # Stored relative to the project folder, so the database works wherever the project is copied.
        relative = video.relative_to(settings.BASE_DIR).as_posix()
        source = dict(source_type=Camera.SourceType.FILE, source=relative) if has_video \
            else dict(source_type=Camera.SourceType.DEVICE, source="0")
        camera, _ = Camera.objects.update_or_create(
            restaurant=self.restaurant, name="Main hall",
            defaults={**source, "detection_interval_seconds": 1, "min_confidence": "0.20", "frames_to_confirm": 2},
        )
        camera.zones.exclude(table__in=self.tables.values()).delete()
        for number, (x1, y1, x2, y2) in self.config["zones"].items():
            TableZone.objects.update_or_create(camera=camera, table=self.tables[number],
                                               defaults={"points": [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]})
        if not has_video:
            self.stdout.write(self.style.WARNING(f"Demo video not found at {video}; the camera uses webcam 0."))
