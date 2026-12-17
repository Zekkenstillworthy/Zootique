from datetime import datetime, timedelta
import secrets
import unittest

from app import create_app
from models import BookingBundle, Event, Service, SubscriptionPlan, User, Zoo, ZooSubscription, db


class BookingBundlesUiTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        self.created_bundle_ids = []
        self.created_service_id = None
        self.created_event_id = None
        self.created_sub_id = None
        self.created_zoo_id = None
        self.created_user_ids = []

        with self.app.app_context():
            zoo = Zoo(
                name=f"Bundle UI Test Zoo {secrets.token_hex(2)}",
                type="Safari Park",
                location="Test City",
            )
            db.session.add(zoo)
            db.session.commit()
            self.zoo_id = zoo.id
            self.created_zoo_id = zoo.id

            pro_plan = SubscriptionPlan.query.filter(SubscriptionPlan.tier_level >= 2).first()
            if pro_plan:
                sub = ZooSubscription(
                    zoo_id=self.zoo_id,
                    plan_id=pro_plan.id,
                    status="Active",
                    start_date=datetime.utcnow() - timedelta(days=1),
                    end_date=datetime.utcnow() + timedelta(days=30),
                )
                db.session.add(sub)
                db.session.commit()
                self.created_sub_id = sub.id

            svc = Service(
                zoo_id=self.zoo_id,
                name="Safari Guided Feeding",
                price=350.0,
                service_status="Active",
                max_guest_capacity=30,
                daily_capacity=100,
                opening_time="08:00 AM",
                closing_time="05:00 PM",
            )
            db.session.add(svc)
            db.session.commit()
            self.created_service_id = svc.id

            self.admin_id = self._create_temp_user("zoo_admin", self.zoo_id)
            self.visitor_id = self._create_temp_user("visitor", None)

    def tearDown(self):
        with self.app.app_context():
            for bid in self.created_bundle_ids:
                row = db.session.get(BookingBundle, bid)
                if row:
                    db.session.delete(row)
            if self.created_event_id:
                event = db.session.get(Event, self.created_event_id)
                if event:
                    db.session.delete(event)
            if self.created_service_id:
                svc = db.session.get(Service, self.created_service_id)
                if svc:
                    db.session.delete(svc)
            if self.created_sub_id:
                sub = db.session.get(ZooSubscription, self.created_sub_id)
                if sub:
                    db.session.delete(sub)
            for uid in self.created_user_ids:
                u = db.session.get(User, uid)
                if u:
                    db.session.delete(u)
            if self.created_zoo_id:
                z = db.session.get(Zoo, self.created_zoo_id)
                if z:
                    db.session.delete(z)
            db.session.commit()

    def _create_temp_user(self, role: str, zoo_id: int | None) -> int:
        user = User(
            email=f"bundle_test_{role}_{secrets.token_hex(4)}@example.com",
            role=role,
            full_name=f"Bundle Test {role}",
            zoo_id=zoo_id,
            status="active",
        )
        user.set_password("Password123")
        db.session.add(user)
        db.session.commit()
        self.created_user_ids.append(user.id)
        return user.id

    def test_events_are_hidden_and_rejected_for_bundle_create_and_update(self):
        self._login(self.admin_id, "zoo_admin")
        event_name = f"Bundle Test Event {secrets.token_hex(2)}"
        with self.app.app_context():
            event = Event(zoo_id=self.zoo_id, name=event_name)
            db.session.add(event)
            db.session.commit()
            self.created_event_id = event.id

        res_get = self.client.get("/animal-farm-admin/booking-bundles")
        self.assertEqual(res_get.status_code, 200)
        html = res_get.get_data(as_text=True)
        self.assertNotIn(f"Event: {event_name}", html)
        self.assertIn("Select which booking passes or types are included.", html)

        invalid_create = self.client.post(
            "/animal-farm-admin/booking-bundles/create",
            data={
                "csrf_token": "test-csrf-token",
                "name": f"Invalid Bundle {secrets.token_hex(2)}",
                "booking_inclusions": [f"Event: {event_name}"],
                "price": "100",
            },
            follow_redirects=True,
        )
        self.assertIn("Only available booking passes and types can be included.", invalid_create.get_data(as_text=True))

        bundle_name = f"Valid Bundle {secrets.token_hex(2)}"
        valid_create = self.client.post(
            "/animal-farm-admin/booking-bundles/create",
            data={
                "csrf_token": "test-csrf-token",
                "name": bundle_name,
                "booking_inclusions": ["Park Admission Booking"],
                "price": "100",
            },
            follow_redirects=False,
        )
        self.assertIn(valid_create.status_code, (302, 303))

        with self.app.app_context():
            bundle = BookingBundle.query.filter_by(zoo_id=self.zoo_id, name=bundle_name).first()
            self.assertIsNotNone(bundle)
            self.created_bundle_ids.append(bundle.id)
            bundle_id = bundle.id
            original_inclusions = bundle.get_booking_inclusion_list()

        invalid_update = self.client.post(
            f"/animal-farm-admin/booking-bundles/{bundle_id}/update",
            data={
                "csrf_token": "test-csrf-token",
                "name": bundle_name,
                "booking_inclusions": [f"Event: {event_name}"],
                "price": "100",
            },
            follow_redirects=True,
        )
        self.assertIn("Only available booking passes and types can be included.", invalid_update.get_data(as_text=True))
        with self.app.app_context():
            bundle = db.session.get(BookingBundle, bundle_id)
            self.assertEqual(bundle.get_booking_inclusion_list(), original_inclusions)

    def _login(self, user_id: int, role: str):
        with self.client.session_transaction() as sess:
            sess["user_id"] = user_id
            sess["role"] = role
            sess["zoo_id"] = self.zoo_id
            sess["selected_zoo_id"] = self.zoo_id
            sess["_csrf_token"] = "test-csrf-token"

    def test_booking_and_services_selection_and_visitor_inclusion_ui(self):
        self._login(self.admin_id, "zoo_admin")

        res_get = self.client.get("/animal-farm-admin/booking-bundles")
        self.assertEqual(res_get.status_code, 200)
        html_admin = res_get.get_data(as_text=True)
        self.assertIn("Booking Included", html_admin)
        self.assertIn("Services Included", html_admin)
        self.assertIn("Booking &amp; Services Included", html_admin)
        self.assertNotIn('id="bb_eligibility"', html_admin)

        bundle_name = f"Family Explorer Pack {secrets.token_hex(2)}"
        res_post = self.client.post(
            "/animal-farm-admin/booking-bundles/create",
            data={
                "csrf_token": "test-csrf-token",
                "name": bundle_name,
                "booking_inclusions": ["Park Admission Booking", "Guided Tour Booking"],
                "service_ids": [str(self.created_service_id)],
                "min_guests": "1",
                "max_guests": "10",
                "price": "599",
                "discount_type": "none",
                "discount_value": "0",
                "description": "Guided Zoo Tour\nAnimal Feeding Session\nSouvenir Photo Pass",
                "eligibility": "Should Be Ignored",
                "is_active": "on",
            },
            follow_redirects=False,
        )
        self.assertIn(res_post.status_code, (302, 303))

        with self.app.app_context():
            bundle = BookingBundle.query.filter_by(zoo_id=self.zoo_id, name=bundle_name).first()
            self.assertIsNotNone(bundle)
            self.created_bundle_ids.append(bundle.id)
            self.assertIsNone(bundle.eligibility)
            self.assertEqual(bundle.get_service_id_list(), [self.created_service_id])
            self.assertEqual(
                bundle.get_booking_inclusion_list(),
                ["Park Admission Booking", "Guided Tour Booking"],
            )
            self.assertEqual(
                bundle.get_inclusion_items(),
                ["Guided Zoo Tour", "Animal Feeding Session", "Souvenir Photo Pass"],
            )
            self.assertTrue(bundle.applies_to_service(self.created_service_id))

        # Check Admin table shows both Booking & Services included
        res_list = self.client.get("/animal-farm-admin/booking-bundles")
        html_list = res_list.get_data(as_text=True)
        self.assertIn("Park Admission Booking", html_list)
        self.assertIn("Guided Tour Booking", html_list)
        self.assertIn("Safari Guided Feeding", html_list)
        self.assertIn("Guided Zoo Tour", html_list)

        # Check Visitor /visitor/services renders Inclusions UI + Bookings & Services Included (and no eligibility)
        self._login(self.visitor_id, "visitor")
        res_visitor_svc = self.client.get("/visitor/services")
        self.assertEqual(res_visitor_svc.status_code, 200)
        html_visitor_svc = res_visitor_svc.get_data(as_text=True)
        self.assertIn("Inclusions", html_visitor_svc)
        self.assertIn("Bookings &amp; Services Included", html_visitor_svc)
        self.assertIn("Guided Zoo Tour", html_visitor_svc)
        self.assertIn("Park Admission Booking", html_visitor_svc)
        self.assertIn("Safari Guided Feeding", html_visitor_svc)
        self.assertNotIn("Should Be Ignored", html_visitor_svc)

        # Check Visitor /visitor/bookings Available Bundles tab
        res_visitor_bk = self.client.get("/visitor/bookings")
        self.assertEqual(res_visitor_bk.status_code, 200)
        html_visitor_bk = res_visitor_bk.get_data(as_text=True)
        self.assertIn("Park Admission Booking", html_visitor_bk)
        self.assertIn("Safari Guided Feeding", html_visitor_bk)
        self.assertIn("Guided Zoo Tour", html_visitor_bk)

    def test_services_inclusion_and_visitor_category_connection(self):
        self._login(self.admin_id, "zoo_admin")
        res_add = self.client.get("/animal-farm-admin/services?tab=add")
        self.assertEqual(res_add.status_code, 200)
        html_add = res_add.get_data(as_text=True)
        self.assertIn('id="service_image_url"', html_add)
        self.assertIn(">Inclusion</label>", html_add)
        for cat in (
            "Animal Interaction",
            "Guided Tours",
            "Educational Activities",
            "Recreational Activities",
            "Special Experiences",
        ):
            self.assertIn(f'value="{cat}"', html_add)

        svc_name = f"Interactive Pony Ride {secrets.token_hex(2)}"
        res_save = self.client.post(
            "/animal-farm-admin/services/save",
            data={
                "csrf_token": "test-csrf-token",
                "name": svc_name,
                "price": "250",
                "category": "Animal Interaction",
                "service_status": "Active",
                "max_guest_capacity": "20",
                "description": "15-minute guided pony ride\nSafety helmet included",
                "image_url": "https://images.example.test/activities/pony-ride.jpg",
            },
            follow_redirects=False,
        )
        self.assertIn(res_save.status_code, (302, 303))

        created_id = None
        try:
            with self.app.app_context():
                saved = Service.query.filter_by(zoo_id=self.zoo_id, name=svc_name).first()
                self.assertIsNotNone(saved)
                created_id = saved.id
                self.assertEqual(saved.category, "Animal Interaction")
                self.assertEqual(saved.image_url, "https://images.example.test/activities/pony-ride.jpg")
                self.assertEqual(
                    saved.get_inclusion_items(),
                    ["15-minute guided pony ride", "Safety helmet included"],
                )

            res_edit = self.client.get(f"/animal-farm-admin/services?tab=add&edit_id={created_id}")
            self.assertIn("https://images.example.test/activities/pony-ride.jpg", res_edit.get_data(as_text=True))

            self._login(self.visitor_id, "visitor")
            res_match = self.client.get("/visitor/services?category=Animal+Interaction")
            self.assertEqual(res_match.status_code, 200)
            html_match = res_match.get_data(as_text=True)
            self.assertIn(svc_name, html_match)
            self.assertIn("Inclusions", html_match)
            self.assertIn("15-minute guided pony ride", html_match)
            self.assertIn("Safety helmet included", html_match)

            res_other = self.client.get("/visitor/services?category=Guided+Tours")
            self.assertEqual(res_other.status_code, 200)
            self.assertNotIn(svc_name, res_other.get_data(as_text=True))
        finally:
            if created_id:
                with self.app.app_context():
                    row = db.session.get(Service, created_id)
                    if row:
                        db.session.delete(row)
                        db.session.commit()

    def test_booking_catalog_ignores_url_fields_and_preserves_legacy_images(self):
        self._login(self.admin_id, "zoo_admin")

        res_add = self.client.get("/animal-farm-admin/bookings/manage?tab=add")
        self.assertEqual(res_add.status_code, 200)
        html_add = res_add.get_data(as_text=True)
        self.assertNotIn('id="booking_category"', html_add)
        self.assertNotIn('id="booking_image_url"', html_add)

        venue_name = f"Sanctuary Pavilion {secrets.token_hex(2)}"
        res_save = self.client.post(
            "/animal-farm-admin/bookings/catalog/save",
            data={
                "csrf_token": "test-csrf-token",
                "name": venue_name,
                "price": "1200",
                "category": "Ignored category",
                "service_status": "Active",
                "max_guest_capacity": "40",
                "image_url": "https://images.example.test/ignored.jpg",
            },
            follow_redirects=False,
        )
        self.assertIn(res_save.status_code, (302, 303))

        catalog_id = None
        try:
            with self.app.app_context():
                venue = Service.query.filter_by(zoo_id=self.zoo_id, name=venue_name).first()
                self.assertIsNotNone(venue)
                catalog_id = venue.id
                self.assertEqual(venue.catalog_type, "booking")
                self.assertIsNone(venue.category)
                self.assertIsNone(venue.image_url)
                venue.category = "Legacy Category"
                venue.image_url = "https://images.example.test/venues/legacy-pavilion.jpg"
                db.session.commit()
                legacy_image_url = venue.image_url

            res_edit = self.client.post(
                "/animal-farm-admin/bookings/catalog/save",
                data={
                    "csrf_token": "test-csrf-token",
                    "booking_item_id": str(catalog_id),
                    "name": f"{venue_name} Updated",
                    "price": "1250",
                    "service_status": "Active",
                    "max_guest_capacity": "45",
                },
                follow_redirects=False,
            )
            self.assertIn(res_edit.status_code, (302, 303))
            with self.app.app_context():
                venue = db.session.get(Service, catalog_id)
                self.assertEqual(venue.category, "Legacy Category")
                self.assertEqual(venue.image_url, legacy_image_url)

            self._login(self.visitor_id, "visitor")
            visitor_bookings = self.client.get("/visitor/bookings")
            self.assertEqual(visitor_bookings.status_code, 200)
            self.assertIn(legacy_image_url, visitor_bookings.get_data(as_text=True))
        finally:
            if catalog_id:
                with self.app.app_context():
                    venue = db.session.get(Service, catalog_id)
                    if venue:
                        db.session.delete(venue)
                        db.session.commit()

    def test_bundle_kids_age_5_3ft_and_pwd_show_in_inclusions(self):
        self._login(self.admin_id, "zoo_admin")

        res_get = self.client.get("/animal-farm-admin/booking-bundles")
        self.assertEqual(res_get.status_code, 200)
        html_form = res_get.get_data(as_text=True)
        self.assertIn('id="bb_pwd_enabled"', html_form)
        self.assertIn('id="bb_kids_enabled"', html_form)
        self.assertIn("PWD / Senior Citizen Discount", html_form)
        self.assertIn("Kids Booking (Age &amp; Height)", html_form)
        self.assertIn('id="bb_kid_age"', html_form)
        self.assertIn('id="bb_kid_height"', html_form)
        self.assertIn('id="bb_kid_unit"', html_form)
        self.assertIn('id="bb-auto-inclusions-preview"', html_form)

        bundle_name = f"Standard {secrets.token_hex(2)}"
        res_post = self.client.post(
            "/animal-farm-admin/booking-bundles/create",
            data={
                "csrf_token": "test-csrf-token",
                "name": bundle_name,
                "booking_inclusions": [
                    "Park Admission Booking",
                    "Kids Pass Booking",
                    "PWD / Senior Citizen Pass",
                ],
                "service_ids": [str(self.created_service_id)],
                "kid_age": "5",
                "kid_height": "3",
                "kid_height_unit": "ft",
                "pwd_senior_rate": "20",
                "min_guests": "1",
                "max_guests": "50",
                "price": "500",
                "discount_type": "none",
                "discount_value": "0",
                "description": "Park Entrance Included",
                "is_active": "on",
            },
            follow_redirects=False,
        )
        self.assertIn(res_post.status_code, (302, 303))

        expected_kid_inc = "Kids Pass: Age 5, 3 ft • 50% Kid Rate"
        expected_pwd_inc = "PWD / Senior Citizen Pass (20% Off)"

        with self.app.app_context():
            bundle = BookingBundle.query.filter_by(zoo_id=self.zoo_id, name=bundle_name).first()
            self.assertIsNotNone(bundle)
            self.created_bundle_ids.append(bundle.id)
            inclusions = bundle.get_inclusion_items()
            self.assertIn(expected_kid_inc, inclusions)
            self.assertIn(expected_pwd_inc, inclusions)
            self.assertIn("Park Entrance Included", inclusions)

        # Admin Booking Bundles table -> Inclusions column
        res_admin_list = self.client.get("/animal-farm-admin/booking-bundles")
        html_admin_list = res_admin_list.get_data(as_text=True)
        self.assertIn(expected_kid_inc, html_admin_list)
        self.assertIn(expected_pwd_inc, html_admin_list)

        # Visitor Bookings & Services -> Bundle Inclusions checklist
        self._login(self.visitor_id, "visitor")
        for url in ("/visitor/bookings", "/visitor/services"):
            res_v = self.client.get(url)
            self.assertEqual(res_v.status_code, 200)
            html_v = res_v.get_data(as_text=True)
            self.assertIn(expected_kid_inc, html_v)
            self.assertIn(expected_pwd_inc, html_v)
            self.assertIn("Park Entrance Included", html_v)


if __name__ == "__main__":
    unittest.main()
