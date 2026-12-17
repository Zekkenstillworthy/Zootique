import unittest
import secrets

from app import create_app
from models import Animal, Booking, BookingPayment, BookingTicket, User, Zoo, ZooZone, db
from services.booking_service import process_booking_checkout
from services.payment import MockPaymentProvider


class RevisionFeatureTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

    def test_trivia_api_requires_json_errors_for_anonymous_requests(self):
        response = self.client.post("/visitor/api/trivia/submit", json={})

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.content_type, "application/json")
        self.assertEqual(response.get_json()["success"], False)

    def test_empty_zone_does_not_fall_back_to_unrelated_animals(self):
        with self.app.app_context():
            zoo = Zoo.query.order_by(Zoo.id.asc()).first()
            self.created_zoo = False
            if zoo is None:
                zoo = Zoo(name="Test Zoo", type="Zoo Park", location="Test Location")
                db.session.add(zoo)
                db.session.flush()
                self.created_zoo = True
            zone = ZooZone(zoo_id=zoo.id, name="Test Empty Zone")
            db.session.add(zone)
            db.session.flush()
            zoo_id = zoo.id
            Animal.query.filter_by(zoo_id=zoo.id, zone_id=zone.id).delete()
            zone_id = zone.id
            db.session.commit()

        response = self.client.get(f"/visitor/api/zones/{zone_id}/animals")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["animals"], [])

        with self.app.app_context():
            zone = db.session.get(ZooZone, zone_id)
            if zone:
                db.session.delete(zone)
            if self.created_zoo:
                zoo = db.session.get(Zoo, zoo_id)
                if zoo:
                    db.session.delete(zoo)
                db.session.commit()

    def test_local_payment_provider_is_explicitly_simulated(self):
        self.assertEqual(MockPaymentProvider.name, "simulated")

    def test_zone_gallery_images_round_trip_and_ignore_invalid_values(self):
        with self.app.app_context():
            zone = ZooZone(zoo_id=1, name="Gallery Test Zone")
            zone.image_urls = ["/uploads/zone_images/one.jpg", "", 42]
            self.assertEqual(zone.image_urls, ["/uploads/zone_images/one.jpg"])
            zone.image_urls_json = '{"not": "a list"}'
            self.assertEqual(zone.image_urls, [])

    def test_checkout_is_idempotent_for_the_same_booking_and_method(self):
        with self.app.app_context():
            user = User(
                email="revision-payment@example.com",
                full_name="Revision Payment",
                role="visitor",
                status="active",
            )
            user.set_password("Password123!")
            booking = Booking(
                id="REV-PAYMENT-1",
                visitor_name=user.full_name,
                date="2099-01-01",
                time="09:00",
                guests=1,
                status="Pending",
                amount=100,
                payment_status="unpaid",
            )
            db.session.add_all([user, booking])
            db.session.commit()

            first = process_booking_checkout(
                booking=booking,
                payer=user,
                payment_method="card",
            )
            second = process_booking_checkout(
                booking=booking,
                payer=user,
                payment_method="card",
            )

            self.assertEqual(first.id, second.id)
            self.assertEqual(
                BookingPayment.query.filter_by(booking_id=booking.id).count(),
                1,
            )

            db.session.delete(first)
            db.session.delete(booking)
            db.session.delete(user)
            db.session.commit()

    def test_checkout_redirects_to_confirmed_and_renders_receipt(self):
        with self.app.app_context():
            zoo = Zoo.query.order_by(Zoo.id.asc()).first()
            user = User(
                email="checkout-confirm-test@example.com",
                full_name="Checkout Tester",
                role="visitor",
                status="active",
            )
            user.set_password("Password123!")
            booking = Booking(
                id="BK-CONFIRM-999",
                zoo_id=zoo.id if zoo else None,
                user=user,
                visitor_name=user.full_name,
                date="2099-05-10",
                time="10:00",
                guests=2,
                status="Pending",
                amount=350,
                payment_status="unpaid",
            )
            db.session.add_all([user, booking])
            db.session.commit()

            user_id = user.id
            booking_id = booking.id
            zoo_id = zoo.id if zoo else None

        try:
            with self.client.session_transaction() as sess:
                sess["user_id"] = user_id
                sess["role"] = "visitor"
                if zoo_id:
                    sess["selected_zoo_id"] = zoo_id
                sess["_csrf_token"] = "test-csrf-token"

            # Post checkout payment
            res = self.client.post(
                "/visitor/checkout",
                data={
                    "csrf_token": "test-csrf-token",
                    "booking_id": booking_id,
                    "payment_method": "gcash",
                },
                follow_redirects=False,
            )
            self.assertEqual(res.status_code, 302)
            self.assertIn(f"/visitor/checkout/confirmed?booking_id={booking_id}", res.headers["Location"])

            # Follow to confirmation page
            conf_res = self.client.get(f"/visitor/checkout/confirmed?booking_id={booking_id}")
            self.assertEqual(conf_res.status_code, 200)
            self.assertIn("Payment &amp; Booking Confirmed!", conf_res.get_data(as_text=True))
            self.assertIn(booking_id, conf_res.get_data(as_text=True))
            # Test separate My Bookings page
            my_bookings_res = self.client.get("/visitor/my-bookings")
            self.assertEqual(my_bookings_res.status_code, 200)
            self.assertIn("My Bookings", my_bookings_res.get_data(as_text=True))
            self.assertIn("All Reservations", my_bookings_res.get_data(as_text=True))

            # Test booking form page
            bookings_res = self.client.get("/visitor/bookings")
            self.assertEqual(bookings_res.status_code, 200)
            self.assertIn("Choose Your Wildlife Adventure", bookings_res.get_data(as_text=True))
        finally:
            with self.app.app_context():
                BookingTicket.query.filter_by(booking_id=booking_id).delete()
                BookingPayment.query.filter_by(booking_id=booking_id).delete()
                b = db.session.get(Booking, booking_id)
                if b:
                    db.session.delete(b)
                u = db.session.get(User, user_id)
                if u:
                    db.session.delete(u)
                db.session.commit()

    def test_pay_at_zoo_is_saved_and_admin_can_mark_it_paid(self):
        suffix = secrets.token_hex(4)
        with self.app.app_context():
            zoo = Zoo(
                name=f"Pay At Zoo Test {suffix}",
                type="Wildlife Park",
                location="Testville",
            )
            db.session.add(zoo)
            db.session.flush()
            visitor = User(
                email=f"pay-at-zoo-visitor-{suffix}@example.com",
                full_name="Pay At Zoo Visitor",
                role="visitor",
                status="active",
            )
            admin = User(
                email=f"pay-at-zoo-admin-{suffix}@example.com",
                full_name="Pay At Zoo Admin",
                role="zoo_admin",
                zoo_id=zoo.id,
                status="active",
            )
            visitor.set_password("Password123!")
            admin.set_password("Password123!")
            db.session.add_all([visitor, admin])
            db.session.flush()
            booking = Booking(
                id=f"PAZ-{suffix}",
                zoo_id=zoo.id,
                user=visitor,
                visitor_name=visitor.full_name,
                service_name="Adult Pass",
                date="2099-01-01",
                time="All Day",
                guests=2,
                status="Pending",
                amount=200,
                pricing_breakdown={
                    "booking_items": [{"name": "Adult Pass", "guests": 2}],
                },
                payment_status="unpaid",
            )
            db.session.add(booking)
            db.session.commit()
            zoo_id, visitor_id, admin_id, booking_id = zoo.id, visitor.id, admin.id, booking.id

        try:
            with self.client.session_transaction() as session:
                session["user_id"] = visitor_id
                session["role"] = "visitor"
                session["selected_zoo_id"] = zoo_id
                session["_csrf_token"] = "test-csrf-token"

            checkout_response = self.client.post(
                "/visitor/checkout",
                data={
                    "csrf_token": "test-csrf-token",
                    "booking_id": booking_id,
                    "payment_method": "cash_on_arrival",
                },
                follow_redirects=False,
            )
            self.assertEqual(checkout_response.status_code, 302)
            self.assertIn("/visitor/bookings", checkout_response.headers["Location"])
            with self.app.app_context():
                booking = db.session.get(Booking, booking_id)
                self.assertEqual(booking.status, "Pay At Zoo")
                self.assertEqual(booking.payment_status, "unpaid")
                self.assertEqual(booking.pricing_breakdown["payment_method"], "cash_on_arrival")

            with self.client.session_transaction() as session:
                session["user_id"] = admin_id
                session["role"] = "zoo_admin"
                session["zoo_id"] = zoo_id
                session["selected_zoo_id"] = zoo_id
                session["_csrf_token"] = "test-csrf-token"

            admin_response = self.client.get(
                "/animal-farm-admin/bookings",
                query_string={"status": "Pay At Zoo"},
            )
            self.assertEqual(admin_response.status_code, 200)
            self.assertIn("Pay At Zoo", admin_response.get_data(as_text=True))
            self.assertIn(booking_id, admin_response.get_data(as_text=True))

            paid_response = self.client.post(
                f"/animal-farm-admin/bookings/{booking_id}/status",
                data={"csrf_token": "test-csrf-token", "status": "Paid"},
                follow_redirects=False,
            )
            self.assertEqual(paid_response.status_code, 302)
            with self.app.app_context():
                booking = db.session.get(Booking, booking_id)
                self.assertEqual(booking.status, "Paid")
                self.assertEqual(booking.payment_status, "paid")
                self.assertIsNotNone(booking.paid_at)
        finally:
            with self.app.app_context():
                Booking.query.filter_by(id=booking_id).delete()
                User.query.filter(User.id.in_([visitor_id, admin_id])).delete(synchronize_session=False)
                zoo = db.session.get(Zoo, zoo_id)
                if zoo:
                    db.session.delete(zoo)
                db.session.commit()

    def test_park_info_contact_and_accessibility(self):
        with self.app.app_context():
            zoo = Zoo.query.order_by(Zoo.id.asc()).first()
            zoo_id = zoo.id if zoo else None

        csrf = "test-visitor-csrf-token"
        with self.client.session_transaction() as sess:
            sess["_csrf_token"] = csrf
            if zoo_id:
                sess["selected_zoo_id"] = zoo_id

        # 1. Park info page renders Contact and Accessibility sections
        res = self.client.get(f"/visitor/park-info?zoo_id={zoo_id}" if zoo_id else "/visitor/park-info")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn('id="contact"', html)
        self.assertIn('id="accessibility"', html)
        self.assertIn('Contact Us &amp; Guest Relations', html)
        self.assertIn('parkContactForm', html)

        # 2. Contact form validation requires all fields
        bad_res = self.client.post(
            "/visitor/park-info/contact",
            data={"csrf_token": csrf},
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        self.assertEqual(bad_res.status_code, 400)
        self.assertFalse(bad_res.get_json()["success"])

        # 3. Contact form accepts valid inquiry
        good_res = self.client.post(
            "/visitor/park-info/contact",
            data={
                "csrf_token": csrf,
                "zoo_id": zoo_id or 1,
                "name": "Jane Tester",
                "email": "jane@example.com",
                "subject": "Ticketing & Reservations",
                "message": "Hello, I want to book a group visit for 20 students.",
            },
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        self.assertEqual(good_res.status_code, 200)
        self.assertTrue(good_res.get_json()["success"])


if __name__ == "__main__":
    unittest.main()