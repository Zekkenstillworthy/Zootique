from datetime import date
from types import SimpleNamespace
import unittest

from services.loyalty import points_discount
from services.pricing import PricingError, calculate_booking_price, classify_kid_guest, guest_limits


class PricingServiceTestCase(unittest.TestCase):
    def test_bundle_and_add_on_are_calculated_once(self):
        service = SimpleNamespace(id=1, zoo_id=7, name="Park Entry", price=100)
        bundle = SimpleNamespace(
            id=2, zoo_id=7, service_id=1, name="Family", price=80,
            discount_type="none", discount_value=0, min_guests=2, max_guests=6,
            valid_from=None, valid_until=None, is_active=True,
        )
        add_on = SimpleNamespace(id=3, zoo_id=7, name="Animal Encounter", price=25)

        result = calculate_booking_price(service=service, bundle=bundle, guests=4, add_ons=[add_on], visit_date=date.today())

        self.assertEqual(result.subtotal, 105.0)
        self.assertEqual(result.total, 105.0)
        self.assertEqual(len(result.lines), 2)

    def test_bundle_guest_limits_are_enforced(self):
        service = SimpleNamespace(id=1, zoo_id=7, name="Park Entry", price=100)
        bundle = SimpleNamespace(
            zoo_id=7, service_id=1, name="Family", price=80, discount_type="none", discount_value=0,
            min_guests=2, max_guests=6, valid_from=None, valid_until=None, is_active=True,
        )

        with self.assertRaises(PricingError):
            calculate_booking_price(service=service, bundle=bundle, guests=1)

    def test_guest_limits_use_the_stricter_service_and_bundle_range(self):
        service = SimpleNamespace(max_guest_capacity=5)
        bundle = SimpleNamespace(min_guests=4, max_guests=10)

        self.assertEqual(guest_limits(service=service), (1, 5))
        self.assertEqual(guest_limits(service=service, bundle=bundle), (4, 5))

    def test_booking_points_discount_is_fixed_in_steps_of_100(self):
        self.assertEqual(points_discount(0), 0.0)
        self.assertEqual(points_discount(300), 30.0)
        self.assertEqual(points_discount(1300), 130.0)
        with self.assertRaises(ValueError):
            points_discount(250)
        with self.assertRaises(ValueError):
            points_discount(-100)

    def test_bundle_must_belong_to_selected_service(self):
        service = SimpleNamespace(id=1, zoo_id=7, name="Park Entry", price=100)
        bundle = SimpleNamespace(
            id=2, zoo_id=7, service_id=99, name="Family", price=80,
            discount_type="none", discount_value=0, min_guests=1, max_guests=6,
            valid_from=None, valid_until=None, is_active=True,
        )

        with self.assertRaises(PricingError):
            calculate_booking_price(service=service, bundle=bundle, guests=2)

    def test_promotion_add_on_and_loyalty_are_included(self):
        service = SimpleNamespace(id=1, zoo_id=7, name="Park Entry", price=100)
        add_on = SimpleNamespace(id=2, zoo_id=7, name="Animal Encounter", price=25)
        promotion = SimpleNamespace(
            zoo_id=7, discount_type="percent", discount_value=10,
            valid_until=None, is_active=True,
        )
        user = SimpleNamespace(id=10)
        account = SimpleNamespace(balance=500)
        setting = SimpleNamespace(
            minimum_redemption_points=10,
            currency_per_point=0.01,
            maximum_redemption_percent=50,
        )

        from unittest.mock import patch
        import services.pricing as pricing
        with patch.object(
            pricing,
            "LoyaltyAccount",
            SimpleNamespace(query=SimpleNamespace(filter_by=lambda **_: SimpleNamespace(first=lambda: account))),
        ), patch.object(pricing, "get_settings", lambda: setting):
            result = calculate_booking_price(
                service=service,
                guests=2,
                add_ons=[add_on],
                promotion=promotion,
                loyalty_points=100,
                user=user,
            )

        # service price 100 * 2 guests = 200, add_on 25 -> subtotal before promo: 225.0
        # 10% promo on 225 = 22.5 discount -> subtotal after promo: 202.5
        # loyalty 100 points = 10.0 discount -> total: 192.5
        self.assertEqual(result.subtotal, 225.0)
        self.assertEqual(result.discount, 22.5)
        self.assertEqual(result.loyalty_discount, 10.0)
        self.assertEqual(result.total, 192.5)

    def test_experience_price_is_multiplied_per_guest(self):
        service = SimpleNamespace(id=1, zoo_id=7, name="Farm Learning Tour", price=350)
        result = calculate_booking_price(service=service, guests=3)
        self.assertEqual(result.total, 1050.0)
        self.assertEqual(result.subtotal, 1050.0)
        self.assertEqual(len(result.lines), 1)
        self.assertEqual(result.lines[0].quantity, 3)
        self.assertEqual(result.lines[0].unit_price, 350.0)
        self.assertEqual(result.lines[0].total, 1050.0)

    def test_bundle_price_is_flat_package_not_per_guest(self):
        service = SimpleNamespace(id=1, zoo_id=7, name="Farm Learning Tour", price=350)
        bundle = SimpleNamespace(
            id=2, zoo_id=7, service_id=1, name="Family Bundle", price=1200,
            discount_type="none", discount_value=0, min_guests=2, max_guests=5,
            valid_from=None, valid_until=None, is_active=True,
        )
        result = calculate_booking_price(service=service, bundle=bundle, guests=4)
        self.assertEqual(result.total, 1200.0)
        self.assertEqual(result.subtotal, 1200.0)
        self.assertEqual(len(result.lines), 1)
        self.assertEqual(result.lines[0].quantity, 1)
        self.assertEqual(result.lines[0].unit_price, 1200.0)
        self.assertEqual(result.lines[0].total, 1200.0)

    def test_pwd_senior_and_kids_age_height_discounts(self):
        service = SimpleNamespace(id=1, zoo_id=7, name="Safari Tour", price=500)
        kid_free = classify_kid_guest(age=2, height_value=2.5, height_unit="ft")
        kid_half = classify_kid_guest(age=7, height_value=110, height_unit="cm")
        self.assertEqual(kid_free["tier"], "infant_free")
        self.assertEqual(kid_free["discount_percent"], 100.0)
        self.assertEqual(kid_half["tier"], "kid_discount")
        self.assertEqual(kid_half["discount_percent"], 50.0)

        # 4 guests @ 500 = 2000; 1 PWD (20% of 500 = 100) + 1 free kid (500) + 1 half-rate kid (250) = 850 discount -> 1150 total
        result = calculate_booking_price(
            service=service,
            guests=4,
            pwd_senior_count=1,
            pwd_senior_rate=20.0,
            pwd_senior_id="OSCA-9988",
            kid_profiles=[kid_free, kid_half],
        )
        self.assertEqual(result.subtotal, 2000.0)
        self.assertEqual(result.pwd_senior_discount, 100.0)
        self.assertEqual(result.kids_discount, 750.0)
        self.assertEqual(result.discount, 850.0)
        self.assertEqual(result.total, 1150.0)
        breakdown = result.as_dict()
        self.assertEqual(breakdown["pwd_senior"]["id_reference"], "OSCA-9988")
        self.assertEqual(len(breakdown["kids"]["profiles"]), 2)

    def test_pwd_and_kids_count_cannot_exceed_guests(self):
        service = SimpleNamespace(id=1, zoo_id=7, name="Safari Tour", price=500)
        kid = classify_kid_guest(age=5, height_value=2.7, height_unit="ft")
        with self.assertRaises(PricingError):
            calculate_booking_price(
                service=service,
                guests=2,
                pwd_senior_count=2,
                kid_profiles=[kid],
            )

    def test_structured_bundle_plus_booking_items_and_total_guests(self):
        adult = SimpleNamespace(id=10, zoo_id=7, name="Adult Pass", price=345, max_guest_capacity=50, category="Guided Tours")
        kids = SimpleNamespace(id=11, zoo_id=7, name="Kids Pass", price=295, max_guest_capacity=30, category="Guided Tours")
        bundle = SimpleNamespace(
            id=20, zoo_id=7, service_id=None, name="Adult Safari Bundle", price=900,
            discount_type="none", discount_value=0, min_guests=2, max_guests=6,
            valid_from=None, valid_until=None, is_active=True,
            get_service_id_list=lambda: [10],
            get_booking_inclusion_list=lambda: ["Adult Pass Booking"],
            included_service_choice_ids=lambda svcs: {10},
        )
        result = calculate_booking_price(
            service=kids,
            guests=5,
            bundle=bundle,
            bundle_guests=3,
            booking_items=[(kids, 2)],
        )
        # Bundle 900 + 2 * Kids 295 = 1490
        self.assertEqual(result.total_guests, 5)
        self.assertEqual(result.bundle_guests, 3)
        self.assertEqual(result.subtotal, 1490.0)
        self.assertEqual(result.total, 1490.0)
        self.assertEqual(len(result.lines), 2)
        breakdown = result.as_dict()
        self.assertEqual(breakdown["total_guests"], 5)
        self.assertEqual(breakdown["bundle_guests"], 3)
        self.assertEqual(len(breakdown["booking_items"]), 1)
        self.assertEqual(breakdown["booking_items"][0]["service_id"], 11)
        self.assertEqual(breakdown["booking_items"][0]["guests"], 2)

    def test_structured_bundle_excludes_included_booking_from_items(self):
        adult = SimpleNamespace(id=10, zoo_id=7, name="Adult Pass", price=345, max_guest_capacity=50)
        bundle = SimpleNamespace(
            id=20, zoo_id=7, service_id=None, name="Adult Safari Bundle", price=900,
            discount_type="none", discount_value=0, min_guests=2, max_guests=6,
            valid_from=None, valid_until=None, is_active=True,
            get_service_id_list=lambda: [10],
            included_service_choice_ids=lambda svcs: {10},
        )
        with self.assertRaises(PricingError):
            calculate_booking_price(
                service=adult,
                guests=4,
                bundle=bundle,
                bundle_guests=3,
                booking_items=[(adult, 1)],
            )

    def test_structured_bundle_guest_min_max_enforced(self):
        bundle = SimpleNamespace(
            id=20, zoo_id=7, service_id=None, name="Group Pack", price=1500,
            discount_type="none", discount_value=0, min_guests=3, max_guests=8,
            valid_from=None, valid_until=None, is_active=True,
            get_service_id_list=lambda: [],
            included_service_choice_ids=lambda svcs: set(),
        )
        with self.assertRaises(PricingError):
            calculate_booking_price(guests=2, bundle=bundle, bundle_guests=2, booking_items=[])
        with self.assertRaises(PricingError):
            calculate_booking_price(guests=9, bundle=bundle, bundle_guests=9, booking_items=[])

    def test_structured_multiple_bundles_and_union_exclusion(self):
        adult = SimpleNamespace(id=10, zoo_id=7, name="Adult Pass", price=345, max_guest_capacity=50)
        kids = SimpleNamespace(id=11, zoo_id=7, name="Kids Pass", price=295, max_guest_capacity=30)
        safari = SimpleNamespace(id=12, zoo_id=7, name="VIP Safari", price=650, max_guest_capacity=20)
        adult_bundle = SimpleNamespace(
            id=20, zoo_id=7, service_id=None, name="Adult Pack", price=900,
            discount_type="none", discount_value=0, min_guests=1, max_guests=6,
            valid_from=None, valid_until=None, is_active=True,
            get_service_id_list=lambda: [10],
            included_service_choice_ids=lambda svcs: {10},
        )
        kids_bundle = SimpleNamespace(
            id=21, zoo_id=7, service_id=None, name="Kids Pack", price=645,
            discount_type="none", discount_value=0, min_guests=1, max_guests=10,
            valid_from=None, valid_until=None, is_active=True,
            get_service_id_list=lambda: [11],
            included_service_choice_ids=lambda svcs: {11},
        )

        result = calculate_booking_price(
            service=safari,
            guests=6,
            bundle_items=[(adult_bundle, 2), (kids_bundle, 3)],
            booking_items=[(safari, 1)],
        )
        self.assertEqual(result.total_guests, 6)
        self.assertEqual(result.bundle_guests, 5)
        self.assertEqual(result.total, 2195.0)
        self.assertEqual(len(result.lines), 3)
        breakdown = result.as_dict()
        self.assertEqual(len(breakdown["bundle_items"]), 2)
        self.assertEqual(breakdown["bundle_items"][0]["bundle_id"], 20)
        self.assertEqual(breakdown["bundle_items"][1]["bundle_id"], 21)

        with self.assertRaises(PricingError):
            calculate_booking_price(
                service=kids,
                guests=6,
                bundle_items=[(adult_bundle, 2), (kids_bundle, 3)],
                booking_items=[(kids, 1)],
            )

    def test_structured_service_items_exclusion_duplicate_and_discounted_subtotal(self):
        adult = SimpleNamespace(id=10, zoo_id=7, name="Adult Pass", price=345, max_guest_capacity=50)
        feeding = SimpleNamespace(id=12, zoo_id=7, name="Animal Feeding", price=250, max_guest_capacity=15)
        bundle = SimpleNamespace(
            id=20, zoo_id=7, service_id=None, name="Discounted Adult Pack", price=1000,
            discount_type="percent", discount_value=10, min_guests=1, max_guests=6,
            valid_from=None, valid_until=None, is_active=True,
            get_service_id_list=lambda: [10],
            included_service_choice_ids=lambda svcs: {10},
        )

        # Services-only pricing
        res_svc_only = calculate_booking_price(service=feeding, guests=3, service_items=[(feeding, 3)])
        self.assertEqual(res_svc_only.total_guests, 3)
        self.assertEqual(res_svc_only.total, 750.0)
        self.assertEqual(len(res_svc_only.service_items_info), 1)
        self.assertEqual(res_svc_only.service_items_info[0]["participating_guests"], 3)
        self.assertEqual(res_svc_only.as_dict()["service_items"][0]["participating_guests"], 3)

        # Discounted bundle (1000 - 10% = 900) + 2 * Animal Feeding (500) => subtotal 1500, discount 100, total 1400
        res_combo = calculate_booking_price(
            service=feeding,
            guests=3,
            bundle_items=[(bundle, 3)],
            service_items=[(feeding, 2)],
        )
        self.assertEqual(res_combo.total_guests, 3)
        self.assertEqual(res_combo.subtotal, 1500.0)
        self.assertEqual(res_combo.discount, 100.0)
        self.assertEqual(res_combo.total, 1400.0)

        # Bundle-excluded service selected in service_items must raise PricingError
        with self.assertRaises(PricingError):
            calculate_booking_price(
                service=adult,
                guests=3,
                bundle_items=[(bundle, 3)],
                service_items=[(adult, 1)],
            )

        # Same service selected in both booking_items and service_items must raise PricingError
        with self.assertRaises(PricingError):
            calculate_booking_price(
                service=feeding,
                guests=2,
                booking_items=[(feeding, 1)],
                service_items=[(feeding, 1)],
            )


if __name__ == "__main__":
    unittest.main()
