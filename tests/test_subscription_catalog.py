from datetime import datetime, timedelta
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from services.subscription_catalog import (
    get_landing_pricing_tiers,
    infer_tier_level,
    plan_context,
    plan_duration_details,
    resolve_tier_level,
    sort_plans,
    tier_label,
)
from services.subscription_guard import (
    can_edit_feature,
    feature_required_tier,
    get_zoo_subscription_tier,
    limit_allows,
)
from services.subscription_service import (
    SubscriptionValidationError,
    _duration_to_timedelta,
    plan_duration_timedelta,
    set_zoo_free_tier_duration,
    subscribe_zoo_to_plan,
)


class SubscriptionCatalogTestCase(unittest.TestCase):
    def test_stored_plan_names_have_distinct_canonical_tiers(self):
        self.assertEqual(infer_tier_level("Standard"), 1)
        self.assertEqual(infer_tier_level("Pro"), 2)
        self.assertEqual(tier_label(1), "Standard Tier")
        self.assertEqual(tier_label(2), "Pro Tier")

    def test_plan_sorting_uses_tier_then_price(self):
        plans = [
            SimpleNamespace(name="Pro", tier_level=2, price=9999),
            SimpleNamespace(name="Standard", tier_level=1, price=4999),
            SimpleNamespace(name="Free", tier_level=0, price=0),
        ]
        self.assertEqual([plan.name for plan in sort_plans(plans)], ["Free", "Standard", "Pro"])

    def test_plan_context_uses_real_plan_tier(self):
        context = plan_context(SimpleNamespace(
            id=3,
            name="Pro",
            tier_level=2,
            price=9999,
            duration="monthly",
            duration_months=1,
            features="Everything in Standard\nAnalytics",
            is_active=True,
        ))
        self.assertEqual(context["tier_label"], "Pro Tier")
        self.assertEqual(context["features"], ("Everything in Standard", "Analytics"))

    def test_guard_uses_canonical_tier_requirements(self):
        zoo = SimpleNamespace(id=1)
        with patch("services.subscription_guard.get_zoo_subscription_tier", return_value=1):
            self.assertFalse(can_edit_feature(zoo, "analytics"))

    def test_staff_management_and_limits_match_standard_plan(self):
        self.assertEqual(feature_required_tier("staff_management"), 1)
        zoo = SimpleNamespace(id=1)
        with patch("services.subscription_guard.feature_limit", return_value=3):
            self.assertTrue(limit_allows(zoo, "staff_accounts", 2))
            self.assertFalse(limit_allows(zoo, "staff_accounts", 3))

    def test_landing_pricing_tiers_returns_dynamic_tiers(self):
        sample_plans = [
            SimpleNamespace(id=1, name="Standard", tier_level=1, price=299, duration="monthly", features="Feature 1\nFeature 2", limits='{"staff_accounts":3}', is_active=True),
            SimpleNamespace(id=2, name="Pro", tier_level=2, price=499, duration="monthly", features="Feature P1", limits='{"staff_accounts":-1}', is_active=True),
            SimpleNamespace(id=3, name="Pro Yearly Plan", tier_level=2, price=4999, duration="yearly", features="Feature P1", limits='{"staff_accounts":-1}', is_active=True),
        ]
        tiers = get_landing_pricing_tiers(sample_plans)

        self.assertEqual(len(tiers), 2)
        tier_names = [t["tier_name"] for t in tiers]
        self.assertNotIn("Free", tier_names)
        self.assertIn("Standard", tier_names)
        self.assertIn("Pro", tier_names)

        standard_tier = next(t for t in tiers if t["tier_name"] == "Standard")
        self.assertEqual(standard_tier["monthly_price_formatted"], "299")
        self.assertTrue(standard_tier["is_popular"])

        pro_tier = next(t for t in tiers if t["tier_name"] == "Pro")
        self.assertEqual(pro_tier["monthly_price_formatted"], "499")
        self.assertEqual(pro_tier["yearly_price_formatted"], "4,999")
        self.assertEqual(pro_tier["monthly_plan_id"], 2)
        self.assertEqual(pro_tier["yearly_plan_id"], 3)

    def test_free_tier_zero_is_preserved_and_not_paired_with_standard_yearly(self):
        sample_plans = [
            SimpleNamespace(id=12, name="Free Trial", tier_level=0, price=0, duration="monthly", features="Basic access", limits='{"staff_accounts":2}', is_active=True),
            SimpleNamespace(id=2, name="Standard", tier_level=1, price=299, duration="monthly", features="Standard feature", limits='{"staff_accounts":3}', is_active=True),
            SimpleNamespace(id=9, name="Standard Yearly", tier_level=1, price=2870, duration="yearly", features="Standard feature", limits='{"staff_accounts":3}', is_active=True),
            SimpleNamespace(id=3, name="Pro", tier_level=2, price=499, duration="monthly", features="Pro feature", limits='{"staff_accounts":-1}', is_active=True),
            SimpleNamespace(id=8, name="Pro Yearly", tier_level=2, price=4999, duration="yearly", features="Pro feature", limits='{"staff_accounts":-1}', is_active=True),
        ]
        tiers = get_landing_pricing_tiers(sample_plans)

        self.assertEqual([t["tier_level"] for t in tiers], [0, 1, 2])

        free_tier = tiers[0]
        self.assertEqual(free_tier["tier_name"], "Free")
        self.assertTrue(free_tier["has_monthly"])
        self.assertFalse(free_tier["has_yearly"])
        self.assertEqual(free_tier["monthly_price_formatted"], "0")
        self.assertEqual(free_tier["yearly_price_formatted"], "")
        self.assertEqual(free_tier["yearly_savings_pct"], 0)
        self.assertEqual(free_tier["monthly_plan_id"], 12)
        self.assertIsNone(free_tier["yearly_plan_id"])
        self.assertFalse(free_tier["is_popular"])
        self.assertEqual(free_tier["cta_label"], "Start with Free Trial")

        standard_tier = tiers[1]
        self.assertEqual(standard_tier["tier_name"], "Standard")
        self.assertTrue(standard_tier["has_monthly"])
        self.assertTrue(standard_tier["has_yearly"])
        self.assertEqual(standard_tier["monthly_price_formatted"], "299")
        self.assertEqual(standard_tier["yearly_price_formatted"], "2,870")
        self.assertEqual(standard_tier["monthly_plan_id"], 2)
        self.assertEqual(standard_tier["yearly_plan_id"], 9)
        self.assertTrue(standard_tier["is_popular"])
        self.assertEqual(standard_tier["cta_label"], "Start with Standard")

    def test_no_automatic_plan_fabrication_for_missing_billing_cycle(self):
        monthly_only = [
            SimpleNamespace(id=1, name="Standard", tier_level=1, price=299, duration="monthly", features="Core", limits='{}', is_active=True),
        ]
        tiers = get_landing_pricing_tiers(monthly_only)
        self.assertEqual(len(tiers), 1)
        self.assertTrue(tiers[0]["has_monthly"])
        self.assertFalse(tiers[0]["has_yearly"])
        self.assertIsNone(tiers[0]["yearly_plan_id"])
        self.assertEqual(tiers[0]["yearly_price_formatted"], "")

        yearly_only = [
            SimpleNamespace(id=9, name="Pro Yearly", tier_level=2, price=4999, duration="yearly", features="Pro", limits='{}', is_active=True),
        ]
        tiers_y = get_landing_pricing_tiers(yearly_only)
        self.assertEqual(len(tiers_y), 1)
        self.assertFalse(tiers_y[0]["has_monthly"])
        self.assertTrue(tiers_y[0]["has_yearly"])
        self.assertIsNone(tiers_y[0]["monthly_plan_id"])
        self.assertEqual(tiers_y[0]["monthly_price_formatted"], "")
        self.assertEqual(tiers_y[0]["yearly_price_formatted"], "4,999")

    def test_resolve_tier_level_and_guard_preserve_zero(self):
        self.assertEqual(resolve_tier_level(0), 0)
        self.assertEqual(resolve_tier_level("0"), 0)
        self.assertEqual(resolve_tier_level(None), 1)
        ctx = plan_context(SimpleNamespace(id=12, name="Free Trial", tier_level=0, price=0, duration="monthly", duration_months=1, features="", is_active=True))
        self.assertEqual(ctx["tier_level"], 0)

        zoo = SimpleNamespace(id=1)
        fake_sub = SimpleNamespace(plan=SimpleNamespace(tier_level=0))
        with patch("services.subscription_guard.get_zoo_active_subscription", return_value=fake_sub):
            self.assertEqual(get_zoo_subscription_tier(zoo), 0)

    def test_duration_to_timedelta_supports_days_weeks_months(self):
        self.assertEqual(_duration_to_timedelta(5, "days"), timedelta(days=5))
        self.assertEqual(_duration_to_timedelta(2, "weeks"), timedelta(days=14))
        self.assertEqual(_duration_to_timedelta(3, "months"), timedelta(days=90))
        with self.assertRaises(SubscriptionValidationError):
            _duration_to_timedelta(1, "hours")

    def test_set_zoo_free_tier_duration_updates_existing_free_subscription(self):
        free_plan = SimpleNamespace(id=12, tier_level=0, is_active=True)
        now = datetime(2026, 12, 5, 12, 0, 0)
        existing_free = SimpleNamespace(
            id=101,
            zoo_id=29,
            plan_id=12,
            plan=free_plan,
            start_date=datetime(2026, 12, 1, 12, 0, 0),
            end_date=datetime(2026, 12, 10, 12, 0, 0),
            status="active",
        )
        paid_sub = SimpleNamespace(
            id=99,
            zoo_id=29,
            plan_id=3,
            plan=SimpleNamespace(id=3, tier_level=2),
            start_date=datetime(2026, 11, 1, 12, 0, 0),
            end_date=datetime(2026, 12, 15, 12, 0, 0),
            status="active",
        )

        mock_query = MagicMock()
        mock_query.filter_by.return_value.order_by.return_value.all.return_value = [existing_free, paid_sub]

        with patch("services.subscription_service.ZooSubscription") as mock_sub_cls, \
             patch("services.subscription_service.db") as mock_db, \
             patch("services.subscription_service.datetime") as mock_dt:
            mock_sub_cls.query = mock_query
            mock_dt.utcnow.return_value = now

            result = set_zoo_free_tier_duration(
                zoo_id=29,
                duration_value=2,
                duration_unit="weeks",
                apply_from="extend",
                free_plan=free_plan,
            )

        self.assertIs(result, existing_free)
        self.assertEqual(existing_free.end_date, datetime(2026, 12, 24, 12, 0, 0))
        self.assertEqual(existing_free.status, "active")
        self.assertEqual(paid_sub.status, "expired")
        mock_db.session.commit.assert_called_once()

    def test_plan_duration_supports_days_weeks_months_and_landing_period(self):
        free_14d = SimpleNamespace(
            id=12, name="Free Trial", tier_level=0, price=0,
            duration="days", duration_value=14, duration_months=1,
            features="14-day trial", limits="{}", is_active=True,
        )
        free_2w = SimpleNamespace(
            id=13, name="Free 2W", tier_level=0, price=0,
            duration="weeks", duration_value=2, duration_months=1,
            features="2-week trial", limits="{}", is_active=True,
        )
        self.assertEqual(plan_duration_timedelta(free_14d), timedelta(days=14))
        self.assertEqual(plan_duration_timedelta(free_2w), timedelta(weeks=2))
        details = plan_duration_details(free_14d)
        self.assertEqual(details["duration_display"], "14 Days")
        self.assertEqual(details["duration_period"], "/ 14 days")

        tiers = get_landing_pricing_tiers([free_14d])
        self.assertEqual(len(tiers), 1)
        self.assertTrue(tiers[0]["has_monthly"])
        self.assertFalse(tiers[0]["has_yearly"])
        self.assertEqual(tiers[0]["monthly_period_label"], "/ 14 days")

    def test_expired_free_tier_cannot_be_re_subscribed_by_same_facility(self):
        free_plan = SimpleNamespace(
            id=12, name="Free Trial", tier_level=0, price=0,
            duration="days", duration_value=7, duration_months=1, is_active=True,
        )
        with patch("services.subscription_service.has_zoo_used_free_tier", return_value=True):
            with self.assertRaises(SubscriptionValidationError):
                subscribe_zoo_to_plan(zoo_id=99, plan=free_plan, auto_approve=True, payment_method="Free Trial")


if __name__ == "__main__":
    unittest.main()
