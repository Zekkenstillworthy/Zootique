from datetime import date, datetime, timedelta
import json
import re
import secrets
import unittest

from app import create_app
from models import Booking, BookingBundle, Notification, Service, SubscriptionPlan, User, Zoo, ZooSubscription, db


class VisitorBookingStructureTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        self.created_booking_ids = []
        self.created_bundle_ids = []
        self.created_service_ids = []
        self.created_sub_id = None
        self.created_zoo_id = None
        self.created_user_ids = []

        with self.app.app_context():
            zoo = Zoo(
                name=f"Booking Structure Test Zoo {secrets.token_hex(2)}",
                type="Wildlife Park",
                location="Testville",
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

            adult_svc = Service(
                zoo_id=self.zoo_id,
                name="Adult Pass",
                price=345.0,
                category="Guided Tours",
                description="Full park entrance\nGuided animal trail",
                service_status="Active",
                max_guest_capacity=20,
                daily_capacity=100,
                opening_time="08:00 AM",
                closing_time="05:00 PM",
            )
            kids_svc = Service(
                zoo_id=self.zoo_id,
                name="Kids Pass (2-3 ft)",
                price=295.0,
                category="Educational Activities",
                description="Children admission\nPetting zoo access",
                service_status="Active",
                max_guest_capacity=15,
                daily_capacity=100,
                opening_time="08:00 AM",
                closing_time="05:00 PM",
            )
            safari_svc = Service(
                zoo_id=self.zoo_id,
                name="VIP Safari Experience",
                price=650.0,
                category="Special Experiences",
                description="Private feeding session\nSouvenir photo",
                service_status="Active",
                max_guest_capacity=10,
                daily_capacity=100,
                opening_time="08:00 AM",
                closing_time="05:00 PM",
            )
            soon_svc = Service(
                zoo_id=self.zoo_id,
                name="Night Wildlife Trail",
                price=490.0,
                category="Recreational Activities",
                description="Lantern walk\nNocturnal habitat briefing",
                service_status="Coming Soon",
                max_guest_capacity=12,
                daily_capacity=50,
                opening_time="08:00 AM",
                closing_time="05:00 PM",
            )
            db.session.add_all([adult_svc, kids_svc, safari_svc, soon_svc])
            db.session.commit()
            self.adult_svc_id = adult_svc.id
            self.kids_svc_id = kids_svc.id
            self.safari_svc_id = safari_svc.id
            self.soon_svc_id = soon_svc.id
            self.created_service_ids = [adult_svc.id, kids_svc.id, safari_svc.id, soon_svc.id]

            # Bundle explicitly includes Adult Pass + Adult Pass Booking inclusion
            adult_bundle = BookingBundle(
                zoo_id=self.zoo_id,
                service_id=self.adult_svc_id,
                service_ids=json.dumps({
                    "bookings": ["Adult Pass Booking"],
                    "services": [self.adult_svc_id],
                }),
                name=f"Adult Animal Encounter Pack {secrets.token_hex(2)}",
                description="Guided habitat tour\nMini animal feeding",
                min_guests=2,
                max_guests=6,
                price=900.0,
                discount_type="none",
                discount_value=0,
                is_active=True,
            )
            kids_bundle = BookingBundle(
                zoo_id=self.zoo_id,
                service_id=self.kids_svc_id,
                service_ids=json.dumps({
                    "bookings": ["Kids Pass Booking"],
                    "services": [self.kids_svc_id],
                }),
                name=f"Kids Animal Experience Pack {secrets.token_hex(2)}",
                description="Mini reptile encounter\nBird pictorial",
                min_guests=1,
                max_guests=10,
                price=645.0,
                discount_type="none",
                discount_value=0,
                is_active=True,
            )
            db.session.add_all([adult_bundle, kids_bundle])
            db.session.commit()
            self.adult_bundle_id = adult_bundle.id
            self.kids_bundle_id = kids_bundle.id
            self.created_bundle_ids = [adult_bundle.id, kids_bundle.id]

            self.visitor_id = self._create_temp_user("visitor")

    def tearDown(self):
        with self.app.app_context():
            if self.created_zoo_id:
                Notification.query.filter(
                    Notification.booking_id.in_(self.created_booking_ids)
                ).delete(synchronize_session=False) if self.created_booking_ids else None
                for bk in Booking.query.filter_by(zoo_id=self.created_zoo_id).all():
                    Notification.query.filter_by(booking_id=bk.id).delete()
                    db.session.delete(bk)
            for bid in self.created_bundle_ids:
                row = db.session.get(BookingBundle, bid)
                if row:
                    db.session.delete(row)
            for sid in self.created_service_ids:
                row = db.session.get(Service, sid)
                if row:
                    db.session.delete(row)
            if self.created_sub_id:
                sub = db.session.get(ZooSubscription, self.created_sub_id)
                if sub:
                    db.session.delete(sub)
            for uid in self.created_user_ids:
                Notification.query.filter_by(user_id=uid).delete()
                u = db.session.get(User, uid)
                if u:
                    db.session.delete(u)
            if self.created_zoo_id:
                z = db.session.get(Zoo, self.created_zoo_id)
                if z:
                    db.session.delete(z)
            db.session.commit()

    def _create_temp_user(self, role: str) -> int:
        user = User(
            email=f"struct_test_{role}_{secrets.token_hex(4)}@example.com",
            role=role,
            full_name=f"Struct Test {role}",
            zoo_id=None,
            status="active",
        )
        user.set_password("Password123")
        db.session.add(user)
        db.session.commit()
        self.created_user_ids.append(user.id)
        return user.id

    def _login_visitor(self):
        with self.client.session_transaction() as sess:
            sess["user_id"] = self.visitor_id
            sess["role"] = "visitor"
            sess["selected_zoo_id"] = self.zoo_id
            sess["_csrf_token"] = "test-csrf-token"

    def test_visitor_nav_removes_services_and_bookings_structure_renders(self):
        self._login_visitor()
        res = self.client.get("/visitor/bookings")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)

        # Services link removed from visitor top menu (#visitorNavLinks)
        nav_match = re.search(r'id="visitorNavLinks".*?</div>', html, re.S)
        self.assertIsNotNone(nav_match)
        self.assertNotIn("/visitor/services", nav_match.group(0))

        # Select Bookings 3-tab structure (Booking Bundle, Bookings, Services) & Add-ons/Showcase removal
        self.assertIn("Select Bookings", html)
        self.assertIn('id="vb-select-tabs"', html)
        self.assertIn('id="vb-tab-btn-bundle"', html)
        self.assertIn('id="vb-tab-btn-bookings"', html)
        self.assertIn('id="vb-tab-btn-services"', html)
        self.assertIn("Booking Bundle", html)
        self.assertIn("Multi-select", html)
        self.assertIn("vb-bundle-check-native", html)
        self.assertIn(f'name="bundle_qty_{self.adult_bundle_id}"', html)
        self.assertIn(f'name="bundle_qty_{self.kids_bundle_id}"', html)
        self.assertIn("Min 2 – Max 6 guests", html)
        self.assertIn("Inclusions", html)
        self.assertIn("Guided habitat tour", html)
        self.assertIn("Bookings", html)
        self.assertIn(f'name="booking_qty_{self.adult_svc_id}"', html)
        self.assertIn(f'name="booking_qty_{self.kids_svc_id}"', html)
        self.assertNotIn(f'name="booking_qty_{self.safari_svc_id}"', html)
        self.assertIn("Guest Qty:", html)
        self.assertIn("Full park entrance", html)
        self.assertIn("Select Services", html)
        self.assertIn('id="vb-service-category-pills"', html)
        self.assertIn("Participating Guests:", html)
        self.assertIn(f'name="service_qty_{self.safari_svc_id}"', html)
        self.assertNotIn(f'name="service_qty_{self.adult_svc_id}"', html)
        self.assertNotIn(f'name="service_qty_{self.kids_svc_id}"', html)
        self.assertIn("VIP Safari Experience", html)
        self.assertIn("Total of Guests", html)
        self.assertIn(f'data-excluded-service-ids="[{self.adult_svc_id}]"', html)

        # Add-ons UI and bottom showcase removed cleanly
        self.assertNotIn('id="vb-addons-box"', html)
        self.assertNotIn('name="add_on_ids"', html)
        self.assertNotIn('href="#vb-services-showcase"', html)
        self.assertNotIn('id="vb-services-showcase"', html)
        self.assertNotIn("Night Wildlife Trail", html)
        self.assertNotIn(f'name="booking_qty_{self.soon_svc_id}"', html)
        self.assertNotIn(f'name="service_qty_{self.soon_svc_id}"', html)

        # ?tab=services activates the Services tab panel
        res_srv_tab = self.client.get("/visitor/bookings?tab=services")
        self.assertEqual(res_srv_tab.status_code, 200)
        html_srv_tab = res_srv_tab.get_data(as_text=True)
        self.assertRegex(html_srv_tab, r'id="vb-tab-btn-services"[^>]*class="vb-tab-btn is-active"')

    def test_booking_quote_with_bundle_and_non_excluded_booking_and_exclusion_enforcement(self):
        self._login_visitor()
        visit_day = (date.today() + timedelta(days=3)).isoformat()

        # Bundle-only quote (3 guests)
        res_bundle_only = self.client.get(
            "/visitor/api/booking-quote",
            query_string={
                "bundle_id": str(self.adult_bundle_id),
                "bundle_guests": "3",
                "date": visit_day,
            },
        )
        self.assertEqual(res_bundle_only.status_code, 200)
        q1 = res_bundle_only.get_json()["quote"]
        self.assertEqual(q1["total_guests"], 3)
        self.assertEqual(q1["bundle_guests"], 3)
        self.assertEqual(q1["total"], 900.0)

        # Bundle (3 guests) + Kids Pass (2 guests) = 5 total guests; 900 + 2*295 = 1490
        res_combo = self.client.get(
            "/visitor/api/booking-quote",
            query_string={
                "bundle_id": str(self.adult_bundle_id),
                "bundle_guests": "3",
                f"booking_qty_{self.kids_svc_id}": "2",
                "date": visit_day,
            },
        )
        self.assertEqual(res_combo.status_code, 200)
        q2 = res_combo.get_json()["quote"]
        self.assertEqual(q2["total_guests"], 5)
        self.assertEqual(q2["bundle_guests"], 3)
        self.assertEqual(q2["total"], 1490.0)
        self.assertEqual(len(q2["booking_items"]), 1)
        self.assertEqual(q2["booking_items"][0]["service_id"], self.kids_svc_id)
        self.assertEqual(q2["booking_items"][0]["guests"], 2)

        # Selecting excluded Adult Pass alongside bundle must fail with 422
        res_excluded = self.client.get(
            "/visitor/api/booking-quote",
            query_string={
                "bundle_id": str(self.adult_bundle_id),
                "bundle_guests": "3",
                f"booking_qty_{self.adult_svc_id}": "1",
                "date": visit_day,
            },
        )
        self.assertEqual(res_excluded.status_code, 422)
        self.assertFalse(res_excluded.get_json()["success"])

        # Multiple bundles selected simultaneously: Adult Bundle (2) + Kids Bundle (3) + VIP Safari (1) = 6 guests
        # Total = 900 + 645 + 650 = 2195.00
        res_multi = self.client.get(
            "/visitor/api/booking-quote",
            query_string={
                f"bundle_qty_{self.adult_bundle_id}": "2",
                f"bundle_qty_{self.kids_bundle_id}": "3",
                f"booking_qty_{self.safari_svc_id}": "1",
                "date": visit_day,
            },
        )
        self.assertEqual(res_multi.status_code, 200)
        qm = res_multi.get_json()["quote"]
        self.assertEqual(qm["total_guests"], 6)
        self.assertEqual(qm["bundle_guests"], 5)
        self.assertEqual(qm["total"], 2195.0)
        self.assertEqual(len(qm["bundle_items"]), 2)

        # Union exclusion check: selecting Kids Pass alongside Kids Bundle must return 422
        res_multi_excl = self.client.get(
            "/visitor/api/booking-quote",
            query_string={
                f"bundle_qty_{self.adult_bundle_id}": "2",
                f"bundle_qty_{self.kids_bundle_id}": "3",
                f"booking_qty_{self.kids_svc_id}": "1",
                "date": visit_day,
            },
        )
        self.assertEqual(res_multi_excl.status_code, 422)
        self.assertFalse(res_multi_excl.get_json()["success"])

    def test_post_structured_booking_creates_booking_and_rejects_excluded_choice(self):
        self._login_visitor()
        visit_day = date.today() + timedelta(days=3)
        if visit_day.weekday() == 0:
            visit_day += timedelta(days=1)

        # Attempt POST with excluded Adult Pass alongside bundle -> rejected (no booking created)
        res_bad = self.client.post(
            "/visitor/bookings",
            data={
                "csrf_token": "test-csrf-token",
                "bundle_id": str(self.adult_bundle_id),
                "bundle_guests": "2",
                f"booking_qty_{self.adult_svc_id}": "1",
                "date": visit_day.isoformat(),
                "time": "09:00 AM",
                "guests": "3",
            },
            follow_redirects=False,
        )
        self.assertIn(res_bad.status_code, (302, 303))
        with self.app.app_context():
            self.assertEqual(Booking.query.filter_by(zoo_id=self.zoo_id).count(), 0)

        # Valid structured POST: Bundle (3 guests) + Kids Pass (2 guests) + VIP Safari (1 guest) = 6 guests
        # Total = 900 + 2*295 + 1*650 = 2140.00
        res_ok = self.client.post(
            "/visitor/bookings",
            data={
                "csrf_token": "test-csrf-token",
                "bundle_id": str(self.adult_bundle_id),
                "bundle_guests": "3",
                f"booking_qty_{self.kids_svc_id}": "2",
                f"booking_qty_{self.safari_svc_id}": "1",
                "date": visit_day.isoformat(),
                "time": "09:00 AM",
                "guests": "6",
                "payment_method": "gcash",
            },
            follow_redirects=False,
        )
        self.assertIn(res_ok.status_code, (302, 303))
        self.assertIn("/visitor/checkout?booking_id=", res_ok.headers.get("Location", ""))

        with self.app.app_context():
            bookings = Booking.query.filter_by(zoo_id=self.zoo_id).all()
            self.assertEqual(len(bookings), 1)
            bk = bookings[0]
            self.created_booking_ids.append(bk.id)
            self.assertEqual(bk.guests, 6)
            self.assertEqual(bk.bundle_id, self.adult_bundle_id)
            self.assertEqual(bk.amount, 2140.0)
            self.assertEqual(bk.pricing_breakdown["total_guests"], 6)
            self.assertEqual(bk.pricing_breakdown["bundle_guests"], 3)
            self.assertEqual(len(bk.pricing_breakdown["booking_items"]), 2)

        # Multi-bundle POST: Adult Bundle (2) + Kids Bundle (3) + VIP Safari (1) = 6 guests -> 2195.00
        res_multi_post = self.client.post(
            "/visitor/bookings",
            data={
                "csrf_token": "test-csrf-token",
                f"bundle_qty_{self.adult_bundle_id}": "2",
                f"bundle_qty_{self.kids_bundle_id}": "3",
                f"booking_qty_{self.safari_svc_id}": "1",
                "date": (visit_day + timedelta(days=1)).isoformat(),
                "time": "10:00 AM",
                "guests": "6",
                "payment_method": "gcash",
            },
            follow_redirects=False,
        )
        self.assertIn(res_multi_post.status_code, (302, 303))
        self.assertIn("/visitor/checkout?booking_id=", res_multi_post.headers.get("Location", ""))
        with self.app.app_context():
            bookings = Booking.query.filter_by(zoo_id=self.zoo_id).order_by(Booking.created_at.desc()).all()
            self.assertEqual(len(bookings), 2)
            mbk = bookings[0]
            self.created_booking_ids.append(mbk.id)
            self.assertEqual(mbk.guests, 6)
            self.assertEqual(mbk.amount, 2195.0)
            self.assertEqual(mbk.pricing_breakdown["total_guests"], 6)
            self.assertEqual(mbk.pricing_breakdown["bundle_guests"], 5)
            self.assertEqual(len(mbk.pricing_breakdown["bundle_items"]), 2)
            self.assertEqual(len(mbk.pricing_breakdown["booking_items"]), 1)

    def test_service_items_quote_exclusion_and_post(self):
        self._login_visitor()
        visit_day = date.today() + timedelta(days=5)
        if visit_day.weekday() == 0:
            visit_day += timedelta(days=1)

        # Services-only quote: VIP Safari (2 participating guests @ 650 = 1300)
        res_svc_only = self.client.get(
            "/visitor/api/booking-quote",
            query_string={
                f"service_qty_{self.safari_svc_id}": "2",
                "date": visit_day.isoformat(),
            },
        )
        self.assertEqual(res_svc_only.status_code, 200)
        qs = res_svc_only.get_json()["quote"]
        self.assertEqual(qs["total_guests"], 2)
        self.assertEqual(qs["total"], 1300.0)
        self.assertEqual(len(qs["service_items"]), 1)
        self.assertEqual(qs["service_items"][0]["participating_guests"], 2)

        # Bundle (3 guests @ 900) + Service (2 participating guests @ 650) = max(3,2)=3 guests, 2200.00
        res_combo = self.client.get(
            "/visitor/api/booking-quote",
            query_string={
                f"bundle_qty_{self.adult_bundle_id}": "3",
                f"service_qty_{self.safari_svc_id}": "2",
                "date": visit_day.isoformat(),
            },
        )
        self.assertEqual(res_combo.status_code, 200)
        qc = res_combo.get_json()["quote"]
        self.assertEqual(qc["total_guests"], 3)
        self.assertEqual(qc["total"], 2200.0)
        self.assertEqual(qc["subtotal"], 2200.0)

        # Bundle-excluded Adult Pass in service_qty_ must fail with 422
        res_excl = self.client.get(
            "/visitor/api/booking-quote",
            query_string={
                f"bundle_qty_{self.adult_bundle_id}": "3",
                f"service_qty_{self.adult_svc_id}": "1",
                "date": visit_day.isoformat(),
            },
        )
        self.assertEqual(res_excl.status_code, 422)
        self.assertFalse(res_excl.get_json()["success"])

        # Duplicate service in booking_qty_ and service_qty_ must fail with 422
        res_dup = self.client.get(
            "/visitor/api/booking-quote",
            query_string={
                f"booking_qty_{self.safari_svc_id}": "1",
                f"service_qty_{self.safari_svc_id}": "1",
                "date": visit_day.isoformat(),
            },
        )
        self.assertEqual(res_dup.status_code, 422)
        self.assertFalse(res_dup.get_json()["success"])

        # POST with Bundle + Services creates booking cleanly
        res_post = self.client.post(
            "/visitor/bookings",
            data={
                "csrf_token": "test-csrf-token",
                f"bundle_qty_{self.adult_bundle_id}": "3",
                f"service_qty_{self.safari_svc_id}": "2",
                "date": visit_day.isoformat(),
                "time": "10:00 AM",
                "guests": "3",
                "payment_method": "cash_on_arrival",
            },
            follow_redirects=False,
        )
        self.assertIn(res_post.status_code, (302, 303))
        self.assertIn("/visitor/checkout?booking_id=", res_post.headers.get("Location", ""))
        with self.app.app_context():
            bk = Booking.query.filter_by(zoo_id=self.zoo_id).order_by(Booking.created_at.desc()).first()
            self.assertIsNotNone(bk)
            self.created_booking_ids.append(bk.id)
            self.assertEqual(bk.amount, 2200.0)
            self.assertEqual(bk.guests, 3)
            self.assertEqual(len(bk.pricing_breakdown["service_items"]), 1)
            self.assertEqual(bk.pricing_breakdown["service_items"][0]["participating_guests"], 2)
            self.assertEqual(bk.status, "Pay At Zoo")
            self.assertEqual(bk.pricing_breakdown["payment_method"], "cash_on_arrival")


if __name__ == "__main__":
    unittest.main()
