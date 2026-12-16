from datetime import date, timedelta
import secrets
import unittest

from app import create_app
from models import Booking, Service, User, Zoo, db


class PassBookingMvpTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        self.created_booking_ids = []
        self.created_service_ids = []
        self.created_user_ids = []
        self.created_zoo_ids = []

        with self.app.app_context():
            token = secrets.token_hex(4)
            self.zoo = Zoo(
                name=f"Pass MVP Zoo {token}",
                type="Wildlife Park",
                location="Testville",
            )
            other_zoo = Zoo(
                name=f"Other Pass MVP Zoo {token}",
                type="Wildlife Park",
                location="Elsewhere",
            )
            db.session.add_all([self.zoo, other_zoo])
            db.session.commit()
            self.zoo_id = self.zoo.id
            self.other_zoo_id = other_zoo.id
            self.created_zoo_ids = [self.zoo_id, self.other_zoo_id]

            self.admin_id = self._create_user(f"pass_admin_{token}", "zoo_admin", self.zoo_id)
            self.staff_id = self._create_user(f"pass_staff_{token}", "zoo_staff", self.zoo_id)
            self.visitor_id = self._create_user(f"pass_visitor_{token}", "visitor", None)

            self.active_pass_id = self._create_pass(
                zoo_id=self.zoo_id,
                name="Adult Pass",
                price=125.50,
                status="Active",
            )
            self.inactive_pass_id = self._create_pass(
                zoo_id=self.zoo_id,
                name="Child Pass",
                price=80.00,
                status="Inactive",
            )
            self.other_pass_id = self._create_pass(
                zoo_id=self.other_zoo_id,
                name="Other Zoo Pass",
                price=300.00,
                status="Active",
            )

    def tearDown(self):
        with self.app.app_context():
            for booking_id in self.created_booking_ids:
                booking = db.session.get(Booking, booking_id)
                if booking:
                    db.session.delete(booking)
            for service_id in self.created_service_ids:
                service = db.session.get(Service, service_id)
                if service:
                    db.session.delete(service)
            for user_id in self.created_user_ids:
                user = db.session.get(User, user_id)
                if user:
                    db.session.delete(user)
            for zoo_id in self.created_zoo_ids:
                zoo = db.session.get(Zoo, zoo_id)
                if zoo:
                    db.session.delete(zoo)
            db.session.commit()

    def _create_user(self, email_prefix, role, zoo_id):
        user = User(
            email=f"{email_prefix}@example.com",
            role=role,
            full_name=f"Pass MVP {role}",
            zoo_id=zoo_id,
            status="active",
        )
        user.set_password("Password123")
        db.session.add(user)
        db.session.commit()
        self.created_user_ids.append(user.id)
        return user.id

    def _create_pass(self, *, zoo_id, name, price, status):
        pass_item = Service(
            zoo_id=zoo_id,
            catalog_type="pass",
            name=name,
            price=price,
            description=f"Inclusions for {name}",
            service_status=status,
        )
        db.session.add(pass_item)
        db.session.commit()
        self.created_service_ids.append(pass_item.id)
        return pass_item.id

    def _login(self, *, user_id, role, zoo_id=None):
        with self.client.session_transaction() as session:
            session["user_id"] = user_id
            session["role"] = role
            session["auth_by_role"] = {
                role: {
                    "user_id": user_id,
                    "full_name": "Pass MVP Test",
                }
            }
            session["_csrf_token"] = "pass-mvp-csrf"
            if zoo_id is not None:
                session["selected_zoo_id"] = zoo_id

    @staticmethod
    def _visit_date():
        visit_day = date.today() + timedelta(days=2)
        while visit_day.weekday() == 0:
            visit_day += timedelta(days=1)
        return visit_day.isoformat()

    def test_admin_can_manage_only_own_zoo_passes(self):
        self._login(user_id=self.staff_id, role="zoo_staff")
        self.assertEqual(self.client.get("/animal-farm-admin/passes").status_code, 403)

        self._login(user_id=self.admin_id, role="zoo_admin")

        response = self.client.get("/animal-farm-admin/passes")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("Adult Pass", html)
        self.assertNotIn("Other Zoo Pass", html)

        response = self.client.post(
            "/animal-farm-admin/passes/save",
            data={
                "csrf_token": "pass-mvp-csrf",
                "name": "Family Pass",
                "price": "450.75",
                "description": "Family admission",
                "service_status": "Active",
            },
        )
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            created = Service.query.filter_by(
                zoo_id=self.zoo_id,
                catalog_type="pass",
                name="Family Pass",
            ).one()
            self.created_service_ids.append(created.id)
            self.assertEqual(created.price, 450.75)
            self.assertEqual(created.description, "Family admission")

        response = self.client.post(
            "/animal-farm-admin/passes/save",
            data={
                "csrf_token": "pass-mvp-csrf",
                "pass_id": str(self.active_pass_id),
                "name": "Adult Plus Pass",
                "price": "150.00",
                "description": "Updated inclusions",
                "service_status": "Active",
            },
        )
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            updated = db.session.get(Service, self.active_pass_id)
            self.assertEqual(updated.name, "Adult Plus Pass")
            self.assertEqual(updated.price, 150.0)
            self.assertEqual(updated.description, "Updated inclusions")

        response = self.client.post(
            "/animal-farm-admin/passes/save",
            data={
                "csrf_token": "pass-mvp-csrf",
                "pass_id": str(self.other_pass_id),
                "name": "Hijacked Pass",
                "price": "1",
                "service_status": "Inactive",
            },
        )
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            other_pass = db.session.get(Service, self.other_pass_id)
            self.assertEqual(other_pass.name, "Other Zoo Pass")
            self.assertEqual(other_pass.price, 300.0)
            self.assertEqual(other_pass.service_status, "Active")

        response = self.client.post(
            f"/animal-farm-admin/passes/{self.active_pass_id}/deactivate",
            data={"csrf_token": "pass-mvp-csrf"},
        )
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            self.assertEqual(db.session.get(Service, self.active_pass_id).service_status, "Inactive")

    def test_visitor_sees_active_passes_and_books_server_priced_pending_reservation(self):
        self._login(
            user_id=self.visitor_id,
            role="visitor",
            zoo_id=self.zoo_id,
        )

        response = self.client.get("/visitor/passes")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("Adult Pass", html)
        self.assertNotIn("Child Pass", html)
        self.assertNotIn("Other Zoo Pass", html)

        legacy_response = self.client.get("/visitor/bookings")
        legacy_html = legacy_response.get_data(as_text=True)
        self.assertNotIn("Adult Pass", legacy_html)
        self.assertNotIn(f'name="booking_qty_{self.active_pass_id}"', legacy_html)

        visit_date = self._visit_date()
        response = self.client.post(
            "/visitor/passes",
            data={
                "csrf_token": "pass-mvp-csrf",
                "visit_date": visit_date,
                f"pass_qty_{self.active_pass_id}": "2",
                "amount": "0.01",
            },
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("/visitor/my-bookings", response.headers.get("Location", ""))

        with self.app.app_context():
            booking = Booking.query.filter_by(
                user_id=self.visitor_id,
                zoo_id=self.zoo_id,
            ).one()
            self.created_booking_ids.append(booking.id)
            booking_id = booking.id
            self.assertEqual(booking.status, "Pending")
            self.assertEqual(booking.payment_status, "unpaid")
            self.assertIsNone(booking.service_id)
            self.assertEqual(booking.date, visit_date)
            self.assertEqual(booking.guests, 2)
            self.assertEqual(booking.amount, 251.0)
            self.assertEqual(
                booking.pricing_breakdown["passes"],
                [{
                    "pass_id": self.active_pass_id,
                    "name": "Adult Pass",
                    "quantity": 2,
                    "unit_price": 125.5,
                    "line_total": 251.0,
                }],
            )

        reservation_page = self.client.get("/visitor/my-bookings")
        self.assertEqual(reservation_page.status_code, 200)
        reservation_html = reservation_page.get_data(as_text=True)
        self.assertIn("Adult Pass", reservation_html)
        self.assertIn("2 × Adult Pass", reservation_html)
        self.assertIn("Pending", reservation_html)
        self.assertNotIn("Pay Now", reservation_html)

        checkout_response = self.client.get(
            "/visitor/checkout",
            query_string={"booking_id": booking_id},
        )
        self.assertEqual(checkout_response.status_code, 302)
        self.assertIn("/visitor/my-bookings", checkout_response.headers.get("Location", ""))
        checkout_post = self.client.post(
            "/visitor/checkout",
            data={
                "csrf_token": "pass-mvp-csrf",
                "booking_id": booking_id,
                "payment_method": "card",
            },
        )
        self.assertEqual(checkout_post.status_code, 302)
        with self.app.app_context():
            saved_booking = db.session.get(Booking, booking_id)
            self.assertEqual(saved_booking.payment_status, "unpaid")
            self.assertIsNone(saved_booking.payment_reference)

        response = self.client.post(
            "/visitor/passes",
            data={
                "csrf_token": "pass-mvp-csrf",
                "visit_date": visit_date,
                f"pass_qty_{self.inactive_pass_id}": "1",
            },
        )
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            self.assertEqual(
                Booking.query.filter_by(user_id=self.visitor_id, zoo_id=self.zoo_id).count(),
                1,
            )

    def test_passes_cannot_be_submitted_through_legacy_reservation_form(self):
        self._login(
            user_id=self.visitor_id,
            role="visitor",
            zoo_id=self.zoo_id,
        )
        response = self.client.post(
            "/visitor/bookings",
            data={
                "csrf_token": "pass-mvp-csrf",
                "service_id": str(self.active_pass_id),
                "date": self._visit_date(),
                "time": "09:00 AM",
                "guests": "1",
            },
        )
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            self.assertEqual(
                Booking.query.filter_by(user_id=self.visitor_id, zoo_id=self.zoo_id).count(),
                0,
            )


if __name__ == "__main__":
    unittest.main()
