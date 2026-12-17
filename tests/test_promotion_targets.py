import re
from datetime import date, datetime, timedelta
import json
import secrets
import unittest

from app import create_app
from models import (
    Booking,
    BookingBundle,
    Notification,
    Promotion,
    Service,
    SubscriptionPlan,
    User,
    Zoo,
    ZooSubscription,
    db,
)


class PromotionBookingAndServiceTargetsTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        self.created_booking_ids = []
        self.created_promo_ids = []
        self.created_bundle_ids = []
        self.created_service_ids = []
        self.created_sub_ids = []
        self.created_zoo_ids = []
        self.created_user_ids = []

        with self.app.app_context():
            zoo = Zoo(
                name=f"Promo Target Zoo {secrets.token_hex(2)}",
                type="Wildlife Park",
                location="Testville",
            )
            other_zoo = Zoo(
                name=f"Other Promo Zoo {secrets.token_hex(2)}",
                type="Safari Park",
                location="Othertown",
            )
            db.session.add_all([zoo, other_zoo])
            db.session.commit()
            self.zoo_id = zoo.id
            self.other_zoo_id = other_zoo.id
            self.created_zoo_ids = [zoo.id, other_zoo.id]

            pro_plan = SubscriptionPlan.query.filter(SubscriptionPlan.tier_level >= 1).first()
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
                self.created_sub_ids.append(sub.id)

            adult_pass = Service(
                zoo_id=self.zoo_id,
                name="Adult Pass",
                price=400.0,
                category="Guided Tours",
                description="Full admission",
                service_status="Active",
                catalog_type="booking",
                max_guest_capacity=30,
                daily_capacity=100,
                opening_time="08:00 AM",
                closing_time="05:00 PM",
            )
            kids_pass = Service(
                zoo_id=self.zoo_id,
                name="Kids Pass",
                price=200.0,
                category="Admission & Passes",
                service_status="Active",
                catalog_type="booking",
                max_guest_capacity=30,
                daily_capacity=100,
                opening_time="08:00 AM",
                closing_time="05:00 PM",
            )
            feeding_svc = Service(
                zoo_id=self.zoo_id,
                name="Giraffe Feeding",
                price=200.0,
                category="Animal Interaction",
                description="Hand-feed giraffes",
                service_status="Active",
                max_guest_capacity=20,
                daily_capacity=100,
                opening_time="08:00 AM",
                closing_time="05:00 PM",
            )
            group_tour_svc = Service(
                zoo_id=self.zoo_id,
                name="Pottery Workshop",
                price=250.0,
                category="Group Tour",
                description="Clay workshop",
                service_status="Active",
                max_guest_capacity=20,
                daily_capacity=100,
                opening_time="08:00 AM",
                closing_time="05:00 PM",
            )
            other_svc = Service(
                zoo_id=self.other_zoo_id,
                name="Other Park Service",
                price=300.0,
                category="Animal Interaction",
                service_status="Active",
                max_guest_capacity=20,
                daily_capacity=100,
            )
            other_pass = Service(
                zoo_id=self.other_zoo_id,
                name="Other Park Admission Pass",
                price=350.0,
                category="Guided Tours",
                service_status="Active",
                catalog_type="booking",
                max_guest_capacity=20,
                daily_capacity=100,
            )
            db.session.add_all([adult_pass, kids_pass, feeding_svc, group_tour_svc, other_svc, other_pass])
            db.session.commit()
            self.adult_pass_id = adult_pass.id
            self.kids_pass_id = kids_pass.id
            self.feeding_svc_id = feeding_svc.id
            self.group_tour_svc_id = group_tour_svc.id
            self.other_svc_id = other_svc.id
            self.other_pass_id = other_pass.id
            self.created_service_ids = [
                adult_pass.id,
                kids_pass.id,
                feeding_svc.id,
                group_tour_svc.id,
                other_svc.id,
                other_pass.id,
            ]

            bundle = BookingBundle(
                zoo_id=self.zoo_id,
                service_id=self.adult_pass_id,
                service_ids=json.dumps({"bookings": ["Adult Pass Booking"], "services": [self.adult_pass_id]}),
                name=f"Family Safari Bundle {secrets.token_hex(2)}",
                description="Admission\nTour",
                min_guests=1,
                max_guests=10,
                price=1000.0,
                discount_type="none",
                discount_value=0,
                is_active=True,
            )
            other_bundle = BookingBundle(
                zoo_id=self.other_zoo_id,
                name=f"Other Zoo Bundle {secrets.token_hex(2)}",
                min_guests=1,
                max_guests=10,
                price=999.0,
                is_active=True,
            )
            db.session.add_all([bundle, other_bundle])
            db.session.commit()
            self.bundle_id = bundle.id
            self.bundle_name = bundle.name
            self.other_bundle_id = other_bundle.id
            self.other_bundle_name = other_bundle.name
            self.created_bundle_ids.extend([bundle.id, other_bundle.id])

            self.admin_id = self._create_temp_user("zoo_admin", self.zoo_id)
            self.staff_id = self._create_temp_user("zoo_staff", self.zoo_id)
            self.visitor_id = self._create_temp_user("visitor", None)

    def tearDown(self):
        with self.app.app_context():
            for zid in self.created_zoo_ids:
                for bk in Booking.query.filter_by(zoo_id=zid).all():
                    Notification.query.filter_by(booking_id=bk.id).delete()
                    db.session.delete(bk)
            for pid in self.created_promo_ids:
                p = db.session.get(Promotion, pid)
                if p:
                    db.session.delete(p)
            for bid in self.created_bundle_ids:
                b = db.session.get(BookingBundle, bid)
                if b:
                    db.session.delete(b)
            for sid in self.created_service_ids:
                s = db.session.get(Service, sid)
                if s:
                    db.session.delete(s)
            for sub_id in self.created_sub_ids:
                sub = db.session.get(ZooSubscription, sub_id)
                if sub:
                    db.session.delete(sub)
            for uid in self.created_user_ids:
                Notification.query.filter_by(user_id=uid).delete()
                u = db.session.get(User, uid)
                if u:
                    db.session.delete(u)
            for zid in self.created_zoo_ids:
                z = db.session.get(Zoo, zid)
                if z:
                    db.session.delete(z)
            db.session.commit()

    def _create_temp_user(self, role: str, zoo_id: int | None) -> int:
        user = User(
            email=f"promo_target_{role}_{secrets.token_hex(4)}@example.com",
            role=role,
            full_name=f"Promo Test {role}",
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

    def test_admin_and_staff_promotion_dropdowns_save_edit_and_list(self):
        self._login(self.admin_id, "zoo_admin")

        res_form = self.client.get("/animal-farm-admin/promotions?tab=add")
        self.assertEqual(res_form.status_code, 200)
        html_form = res_form.get_data(as_text=True)
        self.assertIn('name="booking_target"', html_form)
        self.assertIn('name="service_id"', html_form)
        self.assertNotIn('name="promo_type"', html_form)
        self.assertNotIn('id="promo_type"', html_form)
        self.assertIn("All Bookings", html_form)
        self.assertIn("All Services", html_form)
        self.assertNotIn(f'value="bundle:{self.bundle_id}"', html_form)
        self.assertIn(f'value="{self.feeding_svc_id}"', html_form)
        self.assertIn(f'value="{self.group_tour_svc_id}"', html_form)

        # Isolate each dropdown: Booking = this zoo's individual Bookings; Services = this zoo's Service List
        booking_select_m = re.search(r'<select[^>]*id="promo_booking_target".*?</select>', html_form, re.S)
        service_select_m = re.search(r'<select[^>]*id="promo_service_id".*?</select>', html_form, re.S)
        self.assertIsNotNone(booking_select_m)
        self.assertIsNotNone(service_select_m)
        booking_select_html = booking_select_m.group(0)
        service_select_html = service_select_m.group(0)

        self.assertIn(f'value="booking_svc:{self.adult_pass_id}"', booking_select_html)
        self.assertIn(f'value="booking_svc:{self.kids_pass_id}"', booking_select_html)
        self.assertNotIn(f'value="booking_svc:{self.feeding_svc_id}"', booking_select_html)
        self.assertNotIn("Booking Bundles", booking_select_html)
        self.assertNotIn(self.other_bundle_name, booking_select_html)
        self.assertNotIn(f'value="booking_svc:{self.other_pass_id}"', booking_select_html)
        self.assertNotIn("Other Park Admission Pass", booking_select_html)
        self.assertNotIn("Other Park Service", service_select_html)
        self.assertNotIn("Other Park Admission Pass", service_select_html)

        # Services stay in Services dropdown and do NOT leak into Booking dropdown
        self.assertNotIn(f'value="{self.adult_pass_id}"', service_select_html)
        self.assertIn(f'value="{self.feeding_svc_id}"', service_select_html)
        self.assertIn(f'value="{self.group_tour_svc_id}"', service_select_html)

        booking_code = f"BKG{secrets.token_hex(3).upper()}"
        res_save = self.client.post(
            "/animal-farm-admin/promotions/save",
            data={
                "name": "Adult Pass Deal",
                "code": booking_code,
                "promo_type": "Valid For All",
                "booking_target": f"booking_svc:{self.adult_pass_id}",
                "service_id": str(self.feeding_svc_id),
                "discount": "10% OFF",
            },
            follow_redirects=False,
        )
        self.assertIn(res_save.status_code, (302, 303))

        with self.app.app_context():
            promo = Promotion.query.filter_by(code=booking_code, zoo_id=self.zoo_id).first()
            self.assertIsNotNone(promo)
            self.created_promo_ids.append(promo.id)
            self.assertIsNone(promo.bundle_id)
            self.assertEqual(promo.booking_target, f"booking_svc:{self.adult_pass_id}")
            self.assertEqual(promo.service_id, self.feeding_svc_id)
            promo_id = promo.id

        # Edit page retains both dropdown selections
        res_edit = self.client.get(f"/animal-farm-admin/promotions?tab=add&edit_id={promo_id}")
        self.assertEqual(res_edit.status_code, 200)
        html_edit = res_edit.get_data(as_text=True)
        self.assertRegex(html_edit, rf'value="booking_svc:{self.adult_pass_id}"[^>]*selected')
        self.assertRegex(html_edit, rf'value="{self.feeding_svc_id}"[^>]*selected')

        # List page displays Booking & Services targets
        res_list = self.client.get("/animal-farm-admin/promotions?tab=list")
        self.assertEqual(res_list.status_code, 200)
        html_list = res_list.get_data(as_text=True)
        self.assertNotIn("<th>Category</th>", html_list)
        self.assertIn("Adult Pass", html_list)
        self.assertIn("Giraffe Feeding", html_list)
        self.assertIn("promotion-share-button", html_list)
        share_url_match = re.search(
            rf'data-share-url="([^"]*/visitor/promotions/{promo_id})"',
            html_list,
        )
        self.assertIsNotNone(share_url_match)
        for network in ("facebook", "x", "whatsapp", "copy"):
            self.assertIn(f'data-share-network="{network}"', html_list)
        shared_detail = self.app.test_client().get(share_url_match.group(1))
        self.assertEqual(shared_detail.status_code, 200)
        self.assertIn('property="og:title"', shared_detail.get_data(as_text=True))

        # Editing a legacy bundle-targeted promotion keeps its target selected.
        with self.app.app_context():
            legacy = Promotion(
                zoo_id=self.zoo_id,
                name="Legacy Bundle Promotion",
                code=f"LEG{secrets.token_hex(3).upper()}",
                bundle_id=self.bundle_id,
                booking_target=f"bundle:{self.bundle_id}",
                discount="5% OFF",
            )
            db.session.add(legacy)
            db.session.commit()
            self.created_promo_ids.append(legacy.id)
            legacy_id = legacy.id
        legacy_edit = self.client.get(f"/animal-farm-admin/promotions?tab=add&edit_id={legacy_id}")
        legacy_html = legacy_edit.get_data(as_text=True)
        self.assertRegex(legacy_html, rf'value="bundle:{self.bundle_id}"[^>]*selected')
        self.assertIn("Existing target (preserved)", legacy_html)

        self.client.post(
            "/animal-farm-admin/promotions/save",
            data={
                "promo_id": str(legacy_id),
                "name": "Legacy Bundle Promotion",
                "code": f"LEG{secrets.token_hex(3).upper()}",
                "booking_target": f"bundle:{self.bundle_id}",
                "service_id": "",
                "discount": "5% OFF",
            },
            follow_redirects=False,
        )
        with self.app.app_context():
            legacy = db.session.get(Promotion, legacy_id)
            self.assertEqual(legacy.bundle_id, self.bundle_id)
            self.assertEqual(legacy.booking_target, f"bundle:{self.bundle_id}")

        # Reject cross-zoo service_id
        bad_code = f"BAD{secrets.token_hex(3).upper()}"
        self.client.post(
            "/animal-farm-admin/promotions/save",
            data={
                "name": "Cross Zoo Attack",
                "code": bad_code,
                "promo_type": "Valid For All",
                "service_id": str(self.other_svc_id),
                "discount": "20% OFF",
            },
            follow_redirects=False,
        )
        with self.app.app_context():
            self.assertIsNone(Promotion.query.filter_by(code=bad_code).first())

        # Reject selecting the exact same service in both Booking and Services
        overlap_code = f"OVL{secrets.token_hex(3).upper()}"
        self.client.post(
            "/animal-farm-admin/promotions/save",
            data={
                "name": "Overlap Attempt",
                "code": overlap_code,
                "promo_type": "Valid For All",
                "booking_target": f"booking_svc:{self.adult_pass_id}",
                "service_id": str(self.adult_pass_id),
                "discount": "15% OFF",
            },
            follow_redirects=False,
        )
        with self.app.app_context():
            self.assertIsNone(Promotion.query.filter_by(code=overlap_code).first())

        # Staff can also save promotion with booking pass target
        self._login(self.staff_id, "zoo_staff")
        res_staff_form = self.client.get("/animal-farm-staff/promotions?tab=add")
        self.assertEqual(res_staff_form.status_code, 200)
        self.assertIn('name="booking_target"', res_staff_form.get_data(as_text=True))

        staff_code = f"STF{secrets.token_hex(3).upper()}"
        res_staff_save = self.client.post(
            "/animal-farm-staff/promotions/save",
            data={
                "name": "Pass Deal",
                "code": staff_code,
                "promo_type": "Valid For All",
                "booking_target": f"booking_svc:{self.adult_pass_id}",
                "service_id": "",
                "discount": "50 PHP",
            },
            follow_redirects=False,
        )
        self.assertIn(res_staff_save.status_code, (302, 303))
        with self.app.app_context():
            sp = Promotion.query.filter_by(code=staff_code, zoo_id=self.zoo_id).first()
            self.assertIsNotNone(sp)
            self.created_promo_ids.append(sp.id)
            self.assertIsNone(sp.bundle_id)
            self.assertEqual(sp.booking_target, f"booking_svc:{self.adult_pass_id}")
            self.assertIsNone(sp.service_id)

    def test_visitor_promotions_display_and_booking_enforcement(self):
        bundle_promo_code = f"BUN{secrets.token_hex(3).upper()}"
        svc_promo_code = f"SVC{secrets.token_hex(3).upper()}"
        booking_promo_code = f"BKG{secrets.token_hex(3).upper()}"
        with self.app.app_context():
            p_bundle = Promotion(
                zoo_id=self.zoo_id,
                name="Bundle Special 10%",
                code=bundle_promo_code,
                promo_type="Animal Interaction",  # deliberately distinct from bundle services
                bundle_id=self.bundle_id,
                booking_target=f"bundle:{self.bundle_id}",
                discount="10% OFF",
                discount_type="percent",
                discount_value=10.0,
            )
            p_svc = Promotion(
                zoo_id=self.zoo_id,
                name="Giraffe 50 Off",
                code=svc_promo_code,
                promo_type="Valid For All",
                service_id=self.feeding_svc_id,
                discount="50 PHP",
                discount_type="fixed",
                discount_value=50.0,
            )
            p_booking = Promotion(
                zoo_id=self.zoo_id,
                name="Adult Pass 20% Off",
                code=booking_promo_code,
                booking_target=f"booking_svc:{self.adult_pass_id}",
                discount="20% OFF",
                discount_type="percent",
                discount_value=20.0,
            )
            db.session.add_all([p_bundle, p_svc, p_booking])
            db.session.commit()
            self.created_promo_ids.extend([p_bundle.id, p_svc.id, p_booking.id])
            p_bundle_id = p_bundle.id

        self._login(self.visitor_id, "visitor")

        # Visitor Promotions page & detail page display targeted badges
        res_v_promos = self.client.get("/visitor/promotions")
        self.assertEqual(res_v_promos.status_code, 200)
        html_v_promos = res_v_promos.get_data(as_text=True)
        self.assertIn(f"Bundle: {self.bundle_name}", html_v_promos)
        self.assertIn("Giraffe Feeding", html_v_promos)
        self.assertNotIn('<div class="promotion-share-wrap">', html_v_promos)
        self.assertNotIn('<div class="promotion-share-menu"', html_v_promos)

        res_v_detail = self.client.get(f"/visitor/promotions/{p_bundle_id}")
        self.assertEqual(res_v_detail.status_code, 200)
        html_v_detail = res_v_detail.get_data(as_text=True)
        self.assertIn(f"Bundle: {self.bundle_name}", html_v_detail)
        self.assertNotIn('<div class="promotion-share-wrap">', html_v_detail)

        # The public detail URL works without a visitor session and retains social previews.
        public_detail = self.app.test_client().get(f"/visitor/promotions/{p_bundle_id}")
        self.assertEqual(public_detail.status_code, 200)
        html_public_detail = public_detail.get_data(as_text=True)
        self.assertIn('property="og:title"', html_public_detail)
        self.assertIn(f"/visitor/promotions/{p_bundle_id}", html_public_detail)
        self.assertNotIn('<div class="promotion-share-wrap">', html_public_detail)

        visit_day = (date.today() + timedelta(days=4)).isoformat()
        if date.fromisoformat(visit_day).weekday() == 0:
            visit_day = (date.fromisoformat(visit_day) + timedelta(days=1)).isoformat()

        # A booking-specific promotion applies to that Booking and not another one.
        quote_booking = self.client.get(
            "/visitor/api/booking-quote",
            query_string={
                f"booking_qty_{self.adult_pass_id}": "2",
                "promotion_code": booking_promo_code,
                "date": visit_day,
            },
        )
        self.assertEqual(quote_booking.status_code, 200)
        self.assertEqual(quote_booking.get_json()["quote"]["total"], 640.0)
        quote_other_booking = self.client.get(
            "/visitor/api/booking-quote",
            query_string={
                f"booking_qty_{self.kids_pass_id}": "2",
                "promotion_code": booking_promo_code,
                "date": visit_day,
            },
        )
        self.assertEqual(quote_other_booking.status_code, 422)

        # Bundle promo applied to matching bundle -> 200 & 10% off 1000 = 900
        res_ok_bun = self.client.get(
            "/visitor/api/booking-quote",
            query_string={
                f"bundle_qty_{self.bundle_id}": "2",
                "promotion_code": bundle_promo_code,
                "date": visit_day,
            },
        )
        self.assertEqual(res_ok_bun.status_code, 200)
        q_ok = res_ok_bun.get_json()["quote"]
        self.assertEqual(q_ok["total"], 900.0)
        self.assertEqual(q_ok["discount"], 100.0)

        # Bundle promo applied WITHOUT matching bundle -> 422
        res_bad_bun = self.client.get(
            "/visitor/api/booking-quote",
            query_string={
                f"service_qty_{self.feeding_svc_id}": "2",
                "promotion_code": bundle_promo_code,
                "date": visit_day,
            },
        )
        self.assertEqual(res_bad_bun.status_code, 422)
        self.assertFalse(res_bad_bun.get_json()["success"])

        # Service promo applied to Giraffe Feeding (2 * 200 = 400 - 50 = 350) -> 200
        res_ok_svc = self.client.get(
            "/visitor/api/booking-quote",
            query_string={
                f"service_qty_{self.feeding_svc_id}": "2",
                "promotion_code": svc_promo_code,
                "date": visit_day,
            },
        )
        self.assertEqual(res_ok_svc.status_code, 200)
        self.assertEqual(res_ok_svc.get_json()["quote"]["total"], 350.0)

        # Service promo applied to Adult Pass -> 422
        res_bad_svc = self.client.get(
            "/visitor/api/booking-quote",
            query_string={
                f"booking_qty_{self.adult_pass_id}": "1",
                "promotion_code": svc_promo_code,
                "date": visit_day,
            },
        )
        self.assertEqual(res_bad_svc.status_code, 422)

        # POST with mismatched service promo rejects & creates no booking
        res_post_bad = self.client.post(
            "/visitor/bookings",
            data={
                "csrf_token": "test-csrf-token",
                f"booking_qty_{self.adult_pass_id}": "1",
                "promotion_code": svc_promo_code,
                "date": visit_day,
                "time": "09:00 AM",
                "guests": "1",
                "payment_method": "gcash",
            },
            follow_redirects=False,
        )
        self.assertIn(res_post_bad.status_code, (302, 303))
        with self.app.app_context():
            self.assertEqual(Booking.query.filter_by(zoo_id=self.zoo_id).count(), 0)

        # POST with matching service promo creates discounted booking (350.00)
        res_post_ok = self.client.post(
            "/visitor/bookings",
            data={
                "csrf_token": "test-csrf-token",
                f"service_qty_{self.feeding_svc_id}": "2",
                "promotion_code": svc_promo_code,
                "date": visit_day,
                "time": "09:00 AM",
                "guests": "2",
                "payment_method": "gcash",
            },
            follow_redirects=False,
        )
        self.assertIn(res_post_ok.status_code, (302, 303))
        self.assertIn("/visitor/checkout?booking_id=", res_post_ok.headers.get("Location", ""))
        res_post_booking_promo = self.client.post(
            "/visitor/bookings",
            data={
                "csrf_token": "test-csrf-token",
                f"booking_qty_{self.adult_pass_id}": "2",
                "promotion_code": booking_promo_code,
                "date": visit_day,
                "time": "09:00 AM",
                "guests": "2",
                "payment_method": "gcash",
            },
            follow_redirects=False,
        )
        self.assertIn(res_post_booking_promo.status_code, (302, 303))
        self.assertIn("/visitor/checkout?booking_id=", res_post_booking_promo.headers.get("Location", ""))
        with self.app.app_context():
            bks = Booking.query.filter_by(zoo_id=self.zoo_id).all()
            self.assertEqual(len(bks), 2)
            self.created_booking_ids.extend(booking.id for booking in bks)
            bookings_by_promo = {
                (booking.pricing_breakdown or {}).get("promotion_code"): booking
                for booking in bks
            }
            self.assertEqual(bookings_by_promo[svc_promo_code].amount, 350.0)
            self.assertEqual(bookings_by_promo[booking_promo_code].amount, 640.0)


if __name__ == "__main__":
    unittest.main()
