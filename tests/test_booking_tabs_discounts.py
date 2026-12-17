from datetime import date, timedelta
import secrets
import unittest

from app import create_app
from models import Booking, Service, User, Zoo, db


class BookingTabsAndDiscountsTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        self.created_booking_ids = []
        self.created_service_id = None

        with self.app.app_context():
            zoo = Zoo.query.order_by(Zoo.id.asc()).first()
            if not zoo:
                zoo = Zoo(name="Booking Feature Test Zoo", type="Safari Park", location="Testville")
                db.session.add(zoo)
                db.session.commit()
            self.zoo_id = zoo.id

            svc = Service(
                zoo_id=self.zoo_id,
                name=f"Safari Verification Pass {secrets.token_hex(2)}",
                description="Guided Farm Walk\nAnimal Feeding",
                price=400.0,
                service_status="Active",
                max_guest_capacity=20,
                daily_capacity=100,
                opening_time="09:00 AM",
                closing_time="05:00 PM",
            )
            db.session.add(svc)
            db.session.commit()
            self.created_service_id = svc.id

            self.admin_id = self._ensure_user("test_booking_admin@example.com", "zoo_admin", "Admin Tester")
            self.staff_id = self._ensure_user("test_booking_staff@example.com", "zoo_staff", "Staff Tester")
            self.visitor_id = self._ensure_user("test_booking_visitor@example.com", "visitor", "Visitor Tester")

    def tearDown(self):
        with self.app.app_context():
            for bid in self.created_booking_ids:
                row = db.session.get(Booking, bid)
                if row:
                    db.session.delete(row)
            if self.created_service_id:
                svc = db.session.get(Service, self.created_service_id)
                if svc:
                    db.session.delete(svc)
            db.session.commit()

    def _ensure_user(self, email: str, role: str, full_name: str) -> int:
        user = User.query.filter_by(email=email).first()
        if not user:
            user = User(
                email=email,
                role=role,
                full_name=full_name,
                zoo_id=(None if role == "visitor" else self.zoo_id),
                status="active",
            )
            user.set_password("Password123")
            db.session.add(user)
        else:
            user.role = role
            user.status = "active"
            if role != "visitor":
                user.zoo_id = self.zoo_id
        db.session.commit()
        return user.id

    def _login_session(self, user_id: int, role: str, email: str, include_zoo: bool = True):
        with self.client.session_transaction() as sess:
            sess["user_id"] = user_id
            sess["role"] = role
            sess["user_email"] = email
            sess["full_name"] = email
            if include_zoo:
                sess["zoo_id"] = self.zoo_id
                sess["selected_zoo_id"] = self.zoo_id

    def test_admin_reservations_page_is_list_only(self):
        self._login_session(self.admin_id, "zoo_admin", "test_booking_admin@example.com")

        res_add = self.client.get("/animal-farm-admin/bookings?tab=add")
        self.assertEqual(res_add.status_code, 200)
        body = res_add.get_data(as_text=True)
        self.assertIn("Visitor Reservations", body)
        self.assertNotIn("Booking Management", body)
        self.assertNotIn("Add Reservation", body)
        self.assertNotIn("Edit Reservation", body)
        self.assertNotIn("Inclusions", body)
        self.assertNotIn("adminBookingModal", body)

        removed_add_route = self.client.post("/animal-farm-admin/bookings/create")
        self.assertEqual(removed_add_route.status_code, 404)

    def test_admin_reservations_separate_bookings_services_and_guest_totals(self):
        self._login_session(self.admin_id, "zoo_admin", "test_booking_admin@example.com")
        suffix = secrets.token_hex(3)
        with self.app.app_context():
            bookings = [
                Booking(
                    id=f"TBL-P-{suffix}",
                    zoo_id=self.zoo_id,
                    visitor_name=f"Pass Visitor {suffix}",
                    service_name="Adult Pass",
                    date="2099-01-01",
                    guests=3,
                    amount=300,
                    status="Paid",
                    payment_status="paid",
                    pricing_breakdown={
                        "booking_items": [{"name": "Adult Pass", "guests": 3}],
                    },
                ),
                Booking(
                    id=f"TBL-S-{suffix}",
                    zoo_id=self.zoo_id,
                    visitor_name=f"Service Visitor {suffix}",
                    service_name="Adult Animal Encounter Package",
                    date="2099-01-02",
                    guests=5,
                    amount=100,
                    status="Pending",
                    payment_status="unpaid",
                    pricing_breakdown={
                        "service_items": [{
                            "name": "Adult Animal Encounter Package",
                            "participating_guests": 1,
                        }],
                    },
                ),
                Booking(
                    id=f"TBL-B-{suffix}",
                    zoo_id=self.zoo_id,
                    visitor_name=f"Combined Visitor {suffix}",
                    service_name="Adult Pass + Encounter",
                    date="2099-01-03",
                    guests=2,
                    amount=400,
                    status="Pay At Zoo",
                    payment_status="unpaid",
                    pricing_breakdown={
                        "booking_items": [{"name": "Adult Pass", "guests": 2}],
                        "service_items": [{
                            "name": "Adult Animal Encounter Package",
                            "participating_guests": 3,
                        }],
                    },
                ),
            ]
            db.session.add_all(bookings)
            db.session.commit()
            self.created_booking_ids.extend(booking.id for booking in bookings)

        response = self.client.get("/animal-farm-admin/bookings")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("Adult Pass × 3", body)
        self.assertIn("Adult Animal Encounter Package × 1", body)
        self.assertIn("Adult Pass × 2", body)
        self.assertIn("Adult Animal Encounter Package × 3", body)
        self.assertIn("0 Guest(s)", body)
        self.assertIn("2 Guest(s)", body)
        self.assertIn("booking(s) shown as —", body)
        self.assertIn("Pay At Zoo", body)

    def test_staff_booking_tabs_and_kids_cm_height(self):
        self._login_session(self.staff_id, "zoo_staff", "test_booking_staff@example.com")

        res_add = self.client.get("/animal-farm-staff/bookings?tab=add")
        self.assertEqual(res_add.status_code, 200)
        html_add = res_add.get_data(as_text=True)
        self.assertIn("Add Booking", html_add)
        self.assertIn("Booking List", html_add)
        self.assertIn("PWD / Senior Citizen Discount", html_add)

        marker = f"Test Staff Visitor {secrets.token_hex(3)}"
        visit_day = (date.today() + timedelta(days=4)).isoformat()
        res_create = self.client.post(
            "/animal-farm-staff/bookings/create",
            data={
                "source_tab": "add",
                "visitor_name": marker,
                "date": visit_day,
                "time": "10:00 AM",
                "service_id": str(self.created_service_id),
                "guests": "2",
                "auto_calculate": "1",
                "kids_enabled": "1",
                "kids_count": "1",
                "kid_age": "7",
                "kid_height": "110",
                "kid_height_unit": "cm",
                "status": "Confirmed",
            },
            follow_redirects=False,
        )
        self.assertIn(res_create.status_code, (302, 303))

        with self.app.app_context():
            booking = Booking.query.filter_by(visitor_name=marker, zoo_id=self.zoo_id).first()
            self.assertIsNotNone(booking)
            self.created_booking_ids.append(booking.id)
            # 2 * 400 = 800; Kid 110cm (~3.61 ft -> 50% off) = -200 -> 600.00
            self.assertEqual(booking.amount, 600.0)
            self.assertEqual(booking.pricing_breakdown["kids"]["profiles"][0]["tier"], "kid_discount")
            self.assertEqual(booking.pricing_breakdown["kids"]["profiles"][0]["height_cm"], 110.0)

    def test_visitor_booking_quote_and_ui_with_pwd_and_kids(self):
        self._login_session(self.visitor_id, "visitor", "test_booking_visitor@example.com")

        res_page = self.client.get("/visitor/bookings")
        self.assertEqual(res_page.status_code, 200)
        html_page = res_page.get_data(as_text=True)
        self.assertNotIn("PWD / Senior Citizen Discount", html_page)
        self.assertNotIn("20% Off Eligible Guest", html_page)
        self.assertNotIn("Visiting with Kids (Age &amp; Height)", html_page)
        self.assertNotIn("Under 3 ft Free", html_page)
        self.assertNotIn('id="vb_pwd_enabled"', html_page)
        self.assertNotIn('id="vb_kids_enabled"', html_page)

        visit_day = (date.today() + timedelta(days=2)).isoformat()
        res_quote = self.client.get(
            f"/visitor/api/booking-quote?service_id={self.created_service_id}&guests=3&date={visit_day}"
            "&pwd_senior_enabled=1&pwd_senior_count=1&pwd_senior_id=PWD-777"
            "&kids_enabled=1&kids_count=1&kid_age=2&kid_height=2.5&kid_height_unit=ft"
        )
        self.assertEqual(res_quote.status_code, 200)
        payload = res_quote.get_json()
        self.assertTrue(payload["success"])
        quote = payload["quote"]
        self.assertEqual(quote["pwd_senior_discount"], 80.0)
        self.assertEqual(quote["kids_discount"], 400.0)
        self.assertEqual(quote["total"], 720.0)


if __name__ == "__main__":
    unittest.main()
