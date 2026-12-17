from datetime import date, datetime, timedelta
from io import BytesIO
import re
import secrets
import unittest
from unittest.mock import patch

from app import create_app
from models import (
    BookingBundle,
    Promotion,
    Service,
    SubscriptionPlan,
    User,
    Zoo,
    ZooSubscription,
    db,
)
class BookingVenuesCatalogTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        self.created_service_ids = []
        self.created_bundle_ids = []
        self.created_promo_ids = []
        self.created_sub_id = None
        self.created_zoo_id = None
        self.created_user_ids = []

        with self.app.app_context():
            zoo = Zoo(
                name=f"Booking Venue Test Zoo {secrets.token_hex(2)}",
                type="Safari Park",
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

            activity_svc = Service(
                zoo_id=self.zoo_id,
                catalog_type="service",
                name=f"Giraffe Feeding Activity {secrets.token_hex(2)}",
                price=250.0,
                category="Animal Interaction",
                description="Hand feeding\nKeeper talk",
                service_status="Active",
                max_guest_capacity=25,
                daily_capacity=100,
                opening_time="08:00 AM",
                closing_time="05:00 PM",
            )
            db.session.add(activity_svc)
            db.session.commit()
            self.activity_svc_id = activity_svc.id
            self.activity_svc_name = activity_svc.name
            self.created_service_ids.append(activity_svc.id)

            self.admin_id = self._create_temp_user("zoo_admin", self.zoo_id)
            self.staff_id = self._create_temp_user("zoo_staff", self.zoo_id)
            self.visitor_id = self._create_temp_user("visitor", None)

    def tearDown(self):
        with self.app.app_context():
            for pid in self.created_promo_ids:
                row = db.session.get(Promotion, pid)
                if row:
                    db.session.delete(row)
            for bid in self.created_bundle_ids:
                row = db.session.get(BookingBundle, bid)
                if row:
                    db.session.delete(row)
            for sid in self.created_service_ids:
                row = db.session.get(Service, sid)
                if row:
                    db.session.delete(row)
            if self.zoo_id:
                for svc in Service.query.filter_by(zoo_id=self.zoo_id).all():
                    db.session.delete(svc)
            if self.created_sub_id:
                sub = db.session.get(ZooSubscription, self.created_sub_id)
                if sub:
                    db.session.delete(sub)
            for uid in self.created_user_ids:
                user = db.session.get(User, uid)
                if user:
                    db.session.delete(user)
            if self.created_zoo_id:
                zoo = db.session.get(Zoo, self.created_zoo_id)
                if zoo:
                    db.session.delete(zoo)
            db.session.commit()

    def _create_temp_user(self, role: str, zoo_id: int | None) -> int:
        user = User(
            email=f"venue_test_{role}_{secrets.token_hex(4)}@example.com",
            role=role,
            full_name=f"Venue Test {role}",
            zoo_id=zoo_id,
            status="active",
        )
        user.set_password("Password123")
        db.session.add(user)
        db.session.commit()
        self.created_user_ids.append(user.id)
        return user.id

    def _login(self, user_id: int, role: str):
        with self.client.session_transaction() as sess:
            sess["user_id"] = user_id
            sess["role"] = role
            sess["zoo_id"] = self.zoo_id
            sess["selected_zoo_id"] = self.zoo_id
            sess["_csrf_token"] = "test-csrf-token"

    def test_booking_venue_crud_and_cross_system_integration(self):
        self._login(self.admin_id, "zoo_admin")

        # 1. Add Booking form mirrors Services (venue catalog), not Visitor Reservation form
        res_add = self.client.get("/animal-farm-admin/bookings/manage?tab=add")
        self.assertEqual(res_add.status_code, 200)
        html_add = res_add.get_data(as_text=True)
        self.assertIn("Add Booking", html_add)
        self.assertIn("Maximum Guest Capacity", html_add)
        self.assertIn("PWD / Senior Citizen Discount", html_add)
        self.assertIn("Kids Booking (Age &amp; Height)", html_add)
        self.assertIn(">Inclusion</label>", html_add)
        self.assertNotIn('id="booking_category"', html_add)
        self.assertNotIn('id="booking_image_url"', html_add)
        self.assertNotIn("Top View Switcher", html_add)
        self.assertNotIn("Visitor Name", html_add)

        # 2. Save a Booking Venue without category or an image URL
        venue_name = f"Main Sanctuary Pavilion {secrets.token_hex(2)}"
        res_save = self.client.post(
            "/animal-farm-admin/bookings/catalog/save",
            data={
                "csrf_token": "test-csrf-token",
                "name": venue_name,
                "price": "1500",
                "category": "Legacy category must be ignored",
                "image_url": "https://example.test/ignored.jpg",
                "service_status": "Active",
                "max_guest_capacity": "35",
                "pwd_senior_enabled": "1",
                "pwd_senior_rate": "20",
                "kids_enabled": "1",
                "kid_age": "5",
                "kid_height": "3",
                "kid_height_unit": "ft",
                "description": "Private Pavilion Access\nDedicated Park Guide",
            },
            follow_redirects=False,
        )
        self.assertIn(res_save.status_code, (302, 303))

        with self.app.app_context():
            venue = Service.query.filter_by(zoo_id=self.zoo_id, name=venue_name).first()
            self.assertIsNotNone(venue)
            self.created_service_ids.append(venue.id)
            venue_id = venue.id
            self.assertEqual(venue.catalog_type, "booking")
            self.assertIsNone(venue.category)
            self.assertIsNone(venue.image_url)
            self.assertEqual(venue.max_guest_capacity, 35)
            inclusions = venue.get_inclusion_items()
            self.assertTrue(any("Age 5, 3 ft" in line and "50% Kid Rate" in line for line in inclusions))
            self.assertTrue(any("PWD / Senior Citizen Discount (20%" in line for line in inclusions))
            self.assertIn("Private Pavilion Access", inclusions)
            self.assertIn("Dedicated Park Guide", inclusions)
            venue.category = "Legacy Venue Category"
            venue.image_url = "https://images.example.test/legacy-pavilion.jpg"
            db.session.commit()
            legacy_image_url = venue.image_url

        # 3. Appears in Booking List, excluded from Services List (and vice versa)
        res_bk_list = self.client.get("/animal-farm-admin/bookings/manage?tab=list")
        self.assertEqual(res_bk_list.status_code, 200)
        html_bk_list = res_bk_list.get_data(as_text=True)
        self.assertIn("Add Booking", html_bk_list)
        self.assertIn(venue_name, html_bk_list)
        self.assertNotIn("<th>Category</th>", html_bk_list)
        self.assertNotIn("Legacy Venue Category", html_bk_list)
        self.assertIn("Private Pavilion Access", html_bk_list)
        self.assertNotIn(self.activity_svc_name, html_bk_list)

        res_svc_list = self.client.get("/animal-farm-admin/services?tab=list")
        self.assertEqual(res_svc_list.status_code, 200)
        html_svc_list = res_svc_list.get_data(as_text=True)
        self.assertIn(self.activity_svc_name, html_svc_list)
        self.assertNotIn(venue_name, html_svc_list)

        # 4. Appears in Booking Bundles under Booking Included (not Services Included)
        res_bundles = self.client.get("/animal-farm-admin/booking-bundles")
        self.assertEqual(res_bundles.status_code, 200)
        html_bundles = res_bundles.get_data(as_text=True)
        self.assertIn(f'name="booking_inclusions" value="{venue_name}"', html_bundles)
        svc_box_m = re.search(r'Services Included</label>.*?</div>', html_bundles, re.S)
        self.assertIsNotNone(svc_box_m)
        self.assertIn(self.activity_svc_name, svc_box_m.group(0))
        self.assertNotIn(venue_name, svc_box_m.group(0))

        bundle_name = f"Pavilion Bundle {secrets.token_hex(2)}"
        res_create_bundle = self.client.post(
            "/animal-farm-admin/booking-bundles/create",
            data={
                "csrf_token": "test-csrf-token",
                "name": bundle_name,
                "booking_inclusions": [venue_name],
                "service_ids": [str(self.activity_svc_id)],
                "min_guests": "2",
                "max_guests": "20",
                "price": "1800",
                "discount_type": "none",
                "discount_value": "0",
                "is_active": "on",
            },
            follow_redirects=False,
        )
        self.assertIn(res_create_bundle.status_code, (302, 303))
        with self.app.app_context():
            bundle = BookingBundle.query.filter_by(zoo_id=self.zoo_id, name=bundle_name).first()
            self.assertIsNotNone(bundle)
            self.created_bundle_ids.append(bundle.id)
            bundle_id = bundle.id
            venue_obj = db.session.get(Service, venue_id)
            act_obj = db.session.get(Service, self.activity_svc_id)
            excluded_ids = bundle.included_service_choice_ids([venue_obj, act_obj])
            self.assertIn(venue_id, excluded_ids)
            self.assertIn(self.activity_svc_id, excluded_ids)

        # 5. Appears in Promotions Booking dropdown (`booking_svc:<id>`), excluded from Services dropdown
        res_promo = self.client.get("/animal-farm-admin/promotions?tab=add")
        self.assertEqual(res_promo.status_code, 200)
        html_promo = res_promo.get_data(as_text=True)
        booking_sel = re.search(r'<select[^>]*id="promo_booking_target".*?</select>', html_promo, re.S)
        service_sel = re.search(r'<select[^>]*id="promo_service_id".*?</select>', html_promo, re.S)
        self.assertIsNotNone(booking_sel)
        self.assertIsNotNone(service_sel)
        self.assertIn(f'value="booking_svc:{venue_id}"', booking_sel.group(0))
        self.assertNotIn(venue_name, service_sel.group(0))

        promo_code = f"VEN{secrets.token_hex(3).upper()}"
        res_save_promo = self.client.post(
            "/animal-farm-admin/promotions/save",
            data={
                "name": "Venue 10% Promo",
                "code": promo_code,
                "booking_target": f"booking_svc:{venue_id}",
                "service_id": "",
                "discount": "10% OFF",
            },
            follow_redirects=False,
        )
        self.assertIn(res_save_promo.status_code, (302, 303))
        with self.app.app_context():
            promo = Promotion.query.filter_by(zoo_id=self.zoo_id, code=promo_code).first()
            self.assertIsNotNone(promo)
            self.created_promo_ids.append(promo.id)

        # 6. Visitor Bookings & Visitor Services separation + Promotion quote validation
        self._login(self.visitor_id, "visitor")
        res_v_bk = self.client.get("/visitor/bookings")
        self.assertEqual(res_v_bk.status_code, 200)
        html_v_bk = res_v_bk.get_data(as_text=True)
        booking_panel = re.search(
            r'id="vb-booking-choices-section".*?id="vb-services-section"',
            html_v_bk,
            re.S,
        )
        self.assertIsNotNone(booking_panel)
        self.assertNotIn("Legacy Venue Category", booking_panel.group(0))
        self.assertNotIn("vb-exp-category-pills", html_v_bk)
        self.assertIn(f'name="booking_qty_{venue_id}"', html_v_bk)
        self.assertNotIn(f'name="service_qty_{venue_id}"', html_v_bk)
        self.assertIn(f'name="service_qty_{self.activity_svc_id}"', html_v_bk)
        self.assertIn(venue_name, html_v_bk)
        self.assertIn("Private Pavilion Access", html_v_bk)
        self.assertIn(legacy_image_url, html_v_bk)

        res_v_svc = self.client.get("/visitor/services")
        self.assertEqual(res_v_svc.status_code, 200)
        html_v_svc = res_v_svc.get_data(as_text=True)
        self.assertIn("Showing 1 experience", html_v_svc)
        svc_grid_m = re.search(r'<div class="visitor-card-grid".*?Booking Bundles', html_v_svc, re.S)
        svc_grid_html = svc_grid_m.group(0) if svc_grid_m else html_v_svc
        self.assertIn(self.activity_svc_name, svc_grid_html)
        self.assertNotIn(venue_name, svc_grid_html)

        visit_day = (date.today() + timedelta(days=4)).isoformat()
        if date.fromisoformat(visit_day).weekday() == 0:
            visit_day = (date.fromisoformat(visit_day) + timedelta(days=1)).isoformat()

        res_quote_ok = self.client.get(
            "/visitor/api/booking-quote",
            query_string={
                f"booking_qty_{venue_id}": "2",
                "promotion_code": promo_code,
                "date": visit_day,
            },
        )
        self.assertEqual(res_quote_ok.status_code, 200)
        self.assertEqual(res_quote_ok.get_json()["quote"]["total"], 2700.0)

        res_quote_bad = self.client.get(
            "/visitor/api/booking-quote",
            query_string={
                f"service_qty_{self.activity_svc_id}": "2",
                "promotion_code": promo_code,
                "date": visit_day,
            },
        )
        self.assertEqual(res_quote_bad.status_code, 422)

        # 7. Legacy category and image data remain intact when Admin edits it.
        self._login(self.admin_id, "zoo_admin")
        updated_name = f"{venue_name} Updated"
        res_edit = self.client.post(
            "/animal-farm-admin/bookings/catalog/save",
            data={
                "csrf_token": "test-csrf-token",
                "booking_item_id": str(venue_id),
                "name": updated_name,
                "price": "1650",
                "service_status": "Active",
                "max_guest_capacity": "40",
                "description": "VIP Lounge Access",
            },
            follow_redirects=False,
        )
        self.assertIn(res_edit.status_code, (302, 303))
        with self.app.app_context():
            v_upd = db.session.get(Service, venue_id)
            self.assertEqual(v_upd.name, updated_name)
            self.assertEqual(v_upd.category, "Legacy Venue Category")
            self.assertEqual(v_upd.image_url, legacy_image_url)
            self.assertEqual(v_upd.price, 1650.0)

        self._login(self.visitor_id, "visitor")
        res_v_bk_updated = self.client.get("/visitor/bookings")
        self.assertIn(updated_name, res_v_bk_updated.get_data(as_text=True))
        self.assertIn(legacy_image_url, res_v_bk_updated.get_data(as_text=True))

        # 8. Admin can delete the Booking Venue
        self._login(self.admin_id, "zoo_admin")
        res_del = self.client.post(
            f"/animal-farm-admin/bookings/catalog/{venue_id}/delete",
            data={"csrf_token": "test-csrf-token"},
            follow_redirects=False,
        )
        self.assertIn(res_del.status_code, (302, 303))
        with self.app.app_context():
            self.assertIsNone(db.session.get(Service, venue_id))
            self.created_service_ids.remove(venue_id)

    def test_booking_list_empty_state_and_navigation_for_admin_and_staff(self):
        for user_id, role in (
            (self.admin_id, "zoo_admin"),
            (self.staff_id, "zoo_staff"),
        ):
            self._login(user_id, role)
            response = self.client.get("/animal-farm-admin/bookings/manage?tab=list")
            self.assertEqual(response.status_code, 200)
            html = response.get_data(as_text=True)
            self.assertIn(
                "No bookings yet. Click <strong>Add Booking</strong> to create a new visitor booking.",
                html,
            )
            self.assertNotIn("<th>Category</th>", html)
            self.assertIn(
                'href="/animal-farm-admin/bookings/manage?tab=add"',
                html,
            )
            self.assertIn('<i class="fa-solid fa-plus"></i> Add Booking', html)
            self.assertNotRegex(
                html,
                r'class="btn btn-sm[^"]*"[^>]*>.*?(?:Add Booking|Booking List)',
            )
            self.assertEqual(
                self.client.get("/animal-farm-admin/bookings/manage?tab=add").status_code,
                200,
            )

    def test_staff_booking_and_service_catalog_changes_reach_visitor_pages(self):
        self._login(self.staff_id, "zoo_staff")

        add_form = self.client.get("/animal-farm-admin/bookings/manage?tab=add")
        self.assertEqual(add_form.status_code, 200)
        form_html = add_form.get_data(as_text=True)
        self.assertNotIn('id="booking_category"', form_html)
        self.assertNotIn('id="booking_image_url"', form_html)

        booking_name = f"Staff Booking {secrets.token_hex(2)}"
        uploaded_image_url = "https://images.example.test/staff-booking.jpg"
        with patch(
            "blueprints.animal_farm_admin.routes._save_uploaded_image",
            return_value=uploaded_image_url,
        ):
            save_booking = self.client.post(
                "/animal-farm-admin/bookings/catalog/save",
                data={
                    "csrf_token": "test-csrf-token",
                    "name": booking_name,
                    "price": "250",
                    "service_status": "Active",
                    "max_guest_capacity": "15",
                    "image_file": (BytesIO(b"image-bytes"), "booking.jpg"),
                },
                follow_redirects=False,
            )
        self.assertIn(save_booking.status_code, (302, 303))

        with self.app.app_context():
            booking_item = Service.query.filter_by(
                zoo_id=self.zoo_id,
                name=booking_name,
                catalog_type="booking",
            ).first()
            self.assertIsNotNone(booking_item)
            self.created_service_ids.append(booking_item.id)
            booking_item_id = booking_item.id
            self.assertIsNone(booking_item.category)
            self.assertEqual(booking_item.image_url, uploaded_image_url)

        service_name = f"Staff Visitor Service {secrets.token_hex(2)}"
        save_service = self.client.post(
            "/animal-farm-staff/services/save",
            data={
                "csrf_token": "test-csrf-token",
                "name": service_name,
                "price": "125",
                "category": "Animal Interaction",
                "service_status": "Active",
                "max_guest_capacity": "12",
                "description": "Staff-created visitor service",
            },
            follow_redirects=False,
        )
        self.assertIn(save_service.status_code, (302, 303))

        with self.app.app_context():
            service = Service.query.filter_by(
                zoo_id=self.zoo_id,
                name=service_name,
                catalog_type="service",
            ).first()
            self.assertIsNotNone(service)
            self.created_service_ids.append(service.id)
            service_id = service.id

        updated_booking_name = f"{booking_name} Updated"
        update_booking = self.client.post(
            "/animal-farm-admin/bookings/catalog/save",
            data={
                "csrf_token": "test-csrf-token",
                "booking_item_id": str(booking_item_id),
                "name": updated_booking_name,
                "price": "275",
                "service_status": "Active",
                "max_guest_capacity": "18",
            },
            follow_redirects=False,
        )
        self.assertIn(update_booking.status_code, (302, 303))

        updated_service_name = f"{service_name} Updated"
        update_service = self.client.post(
            "/animal-farm-staff/services/save",
            data={
                "csrf_token": "test-csrf-token",
                "service_id": str(service_id),
                "name": updated_service_name,
                "price": "150",
                "category": "Guided Tours",
                "service_status": "Active",
                "max_guest_capacity": "14",
                "description": "Updated staff-created visitor service",
            },
            follow_redirects=False,
        )
        self.assertIn(update_service.status_code, (302, 303))

        self._login(self.visitor_id, "visitor")
        visitor_bookings = self.client.get("/visitor/bookings")
        self.assertEqual(visitor_bookings.status_code, 200)
        booking_html = visitor_bookings.get_data(as_text=True)
        self.assertIn(updated_booking_name, booking_html)
        self.assertIn(f'src="{uploaded_image_url}"', booking_html)

        visitor_services = self.client.get("/visitor/services")
        self.assertEqual(visitor_services.status_code, 200)
        services_html = visitor_services.get_data(as_text=True)
        self.assertIn(updated_service_name, services_html)
        with self.app.app_context():
            saved_service = db.session.get(Service, service_id)
            self.assertEqual(saved_service.name, updated_service_name)


if __name__ == "__main__":
    unittest.main()
