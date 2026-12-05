"""Canonical subscription plan and feature metadata."""
from __future__ import annotations

from typing import Any
import json


TIER_METADATA: dict[int, dict[str, Any]] = {
    0: {
        "name": "Free",
        "label": "Free Tier",
        "description": "Explore the platform with limited configuration access.",
        "features": ("Dashboard exploration", "Basic visitor and booking visibility"),
        "limits": {
            "staff_accounts": 0,
            "zones": 0,
            "animals": 0,
            "bookings_per_month": 0,
            "promo_bundles": 0,
        },
    },
    1: {
        "name": "Standard",
        "label": "Standard Tier",
        "description": "Core zoo operations and visitor configuration.",
        "features": (
            "Bookings, services, and animals",
            "Promotions, park rules, and revenue",
            "Availability and payment-method settings",
            "Pricing configuration and trivia management",
        ),
        "limits": {
            "staff_accounts": 3,
            "zones": 5,
            "animals": 100,
            "bookings_per_month": 500,
            "promo_bundles": 5,
        },
    },
    2: {
        "name": "Pro",
        "label": "Pro Tier",
        "description": "Advanced operations, reporting, and team management.",
        "features": (
            "Everything in Standard",
            "Map and zone management",
            "Analytics, graph builder, and staff management",
        ),
        "limits": {
            "staff_accounts": -1,
            "zones": -1,
            "animals": -1,
            "bookings_per_month": -1,
            "promo_bundles": -1,
        },
    },
}

PLAN_NAME_TIER: dict[str, int] = {
    "free": 0,
    "standard": 1,
    "pro": 2,
}


def resolve_tier_level(tier_level: Any, default: int = 1) -> int:
    """Parse a tier_level integer without treating 0 (Free Tier) as falsy."""
    if tier_level is None or tier_level == "":
        return default
    try:
        return int(tier_level)
    except (TypeError, ValueError):
        return default


def _format_price(amount: float) -> str:
    return f"{amount:,.0f}" if amount == int(amount) else f"{amount:,.2f}"


def tier_metadata(tier_level: int | None) -> dict[str, Any]:
    """Return canonical metadata for a tier, falling back safely to Standard."""
    level = resolve_tier_level(tier_level, default=1)
    return TIER_METADATA.get(level, TIER_METADATA[1])


def tier_label(tier_level: int | None) -> str:
    return str(tier_metadata(tier_level)["label"])


def tier_name(tier_level: int | None) -> str:
    return str(tier_metadata(tier_level)["name"])


def infer_tier_level(name: str, requested: int | None = None) -> int:
    """Resolve a stored canonical plan name, preferring its explicit tier."""
    if requested is not None:
        level = resolve_tier_level(requested, default=-1)
        if level in TIER_METADATA:
            return level
    return PLAN_NAME_TIER.get((name or "").strip().lower(), 1)


def plan_duration_details(plan: Any) -> dict[str, Any]:
    """Return normalized duration fields and human-readable labels for a plan."""
    dur = (getattr(plan, "duration", "monthly") or "monthly").strip().lower()
    raw_val = getattr(plan, "duration_value", None)
    if raw_val is None or raw_val == "":
        raw_val = getattr(plan, "duration_months", 1) if dur == "months" else 1
    try:
        val = max(int(raw_val), 1)
    except (TypeError, ValueError):
        val = 1

    if dur == "yearly":
        return {
            "duration": "yearly",
            "duration_value": val,
            "duration_short": "/ yr",
            "duration_period": "/ year",
            "duration_display": "Yearly" if val == 1 else f"{val} Years",
            "is_yearly": True,
        }
    if dur == "days":
        unit = "day" if val == 1 else "days"
        return {
            "duration": "days",
            "duration_value": val,
            "duration_short": f"/ {val} {unit}" if val > 1 else "/ day",
            "duration_period": f"/ {val} {unit}",
            "duration_display": f"{val} {'Day' if val == 1 else 'Days'}",
            "is_yearly": False,
        }
    if dur == "weeks":
        unit = "week" if val == 1 else "weeks"
        return {
            "duration": "weeks",
            "duration_value": val,
            "duration_short": f"/ {val} {unit}" if val > 1 else "/ week",
            "duration_period": f"/ {val} {unit}",
            "duration_display": f"{val} {'Week' if val == 1 else 'Weeks'}",
            "is_yearly": False,
        }
    if dur == "months":
        unit = "month" if val == 1 else "months"
        return {
            "duration": "months",
            "duration_value": val,
            "duration_short": "/ mo" if val == 1 else f"/ {val} {unit}",
            "duration_period": "/ month" if val == 1 else f"/ {val} {unit}",
            "duration_display": "Monthly" if val == 1 else f"{val} Months",
            "is_yearly": False,
        }
    return {
        "duration": "monthly",
        "duration_value": 1,
        "duration_short": "/ mo",
        "duration_period": "/ month",
        "duration_display": "Monthly",
        "is_yearly": False,
    }


def plan_context(plan: Any) -> dict[str, Any]:
    tier_lvl = resolve_tier_level(getattr(plan, "tier_level", None), default=1)
    metadata = tier_metadata(tier_lvl)
    dur_info = plan_duration_details(plan)
    raw_limits = getattr(plan, "limits", None)
    try:
        limits = json.loads(raw_limits) if raw_limits else metadata["limits"]
    except (TypeError, ValueError, json.JSONDecodeError):
        limits = metadata["limits"]
    return {
        "id": plan.id,
        "name": plan.name,
        "tier_level": tier_lvl,
        "tier_name": metadata["name"],
        "tier_label": metadata["label"],
        "description": metadata["description"],
        "features": tuple(
            line.strip()
            for line in (getattr(plan, "features", "") or "").splitlines()
            if line.strip()
        ) or tuple(metadata["features"]),
        "price": float(getattr(plan, "price", 0) or 0),
        "duration": dur_info["duration"],
        "duration_value": dur_info["duration_value"],
        "duration_short": dur_info["duration_short"],
        "duration_period": dur_info["duration_period"],
        "duration_display": dur_info["duration_display"],
        "duration_months": int(getattr(plan, "duration_months", 1) or 1),
        "is_active": bool(getattr(plan, "is_active", False)),
        "limits": limits,
    }


def sort_plans(plans: list[Any]) -> list[Any]:
    return sorted(
        plans,
        key=lambda plan: (
            resolve_tier_level(getattr(plan, "tier_level", None), default=1),
            float(getattr(plan, "price", 0) or 0),
            str(getattr(plan, "name", "")).lower(),
        ),
    )


def _landing_display_name(plan: Any | None, fallback_label: str) -> str:
    if not plan:
        return ""
    raw = (getattr(plan, "name", "") or "").strip()
    if not raw:
        return fallback_label
    return raw if raw.lower().endswith(("tier", "yearly", "monthly")) else f"{raw} Tier"


def _build_landing_tier_entry(
    *,
    tier_lvl: int,
    m_plan: Any | None,
    y_plan: Any | None,
    is_popular: bool,
    cta_label: str,
) -> dict[str, Any]:
    primary_plan = m_plan or y_plan
    ctx = plan_context(primary_plan)
    monthly_name = _landing_display_name(m_plan, ctx["tier_label"])
    yearly_name = _landing_display_name(y_plan, ctx["tier_label"])

    m_price = float(getattr(m_plan, "price", 0) or 0) if m_plan is not None else None
    y_price = float(getattr(y_plan, "price", 0) or 0) if y_plan is not None else None

    if y_price is not None:
        y_equiv = y_price / 12.0
        savings_pct = (
            max(0, round((1.0 - (y_price / (m_price * 12.0))) * 100))
            if (m_price is not None and m_price > 0)
            else 0
        )
    else:
        y_equiv = None
        savings_pct = 0

    m_ctx = plan_context(m_plan) if m_plan else None
    y_ctx = plan_context(y_plan) if y_plan else None

    return {
        "id": primary_plan.id,
        "monthly_plan_id": m_plan.id if m_plan else None,
        "yearly_plan_id": y_plan.id if y_plan else None,
        "has_monthly": m_plan is not None,
        "has_yearly": y_plan is not None,
        "tier_level": tier_lvl,
        "tier_name": ctx["tier_name"],
        "tier_label": ctx["tier_label"],
        "name": monthly_name or yearly_name,
        "monthly_name": monthly_name,
        "yearly_name": yearly_name,
        "description": ctx["description"],
        "monthly_price": m_price,
        "monthly_price_formatted": _format_price(m_price) if m_price is not None else "",
        "monthly_period_label": m_ctx["duration_period"] if m_ctx else "/ month",
        "monthly_duration_display": m_ctx["duration_display"] if m_ctx else "Monthly",
        "yearly_price": y_price,
        "yearly_price_formatted": _format_price(y_price) if y_price is not None else "",
        "yearly_period_label": y_ctx["duration_period"] if y_ctx else "/ year",
        "yearly_monthly_formatted": _format_price(y_equiv) if y_equiv is not None else "",
        "yearly_savings_pct": savings_pct,
        "features": ctx["features"],
        "limits": ctx["limits"],
        "is_popular": is_popular,
        "cta_label": cta_label,
    }


def get_landing_pricing_tiers(plans: list[Any] | None = None) -> list[dict[str, Any]]:
    """Build dynamic pricing tiers list for the landing page based on active Super Admin plans."""
    if plans is None:
        try:
            from models import SubscriptionPlan
            active_plans = SubscriptionPlan.query.filter_by(is_active=True).all()
        except Exception:
            active_plans = []
    else:
        active_plans = [p for p in plans if getattr(p, "is_active", True)]

    sorted_plans = sort_plans(active_plans)
    monthly_plans: dict[int, Any] = {}
    yearly_plans: dict[int, Any] = {}
    other_plans: list[Any] = []

    for p in sorted_plans:
        tier_lvl = resolve_tier_level(getattr(p, "tier_level", None), default=1)
        dur = (getattr(p, "duration", "monthly") or "monthly").strip().lower()
        if dur == "yearly" and tier_lvl not in yearly_plans:
            yearly_plans[tier_lvl] = p
        elif dur in {"monthly", "days", "weeks", "months"} and tier_lvl not in monthly_plans:
            monthly_plans[tier_lvl] = p
        else:
            other_plans.append(p)

    all_tiers = sorted(set(list(monthly_plans.keys()) + list(yearly_plans.keys())))
    tier_slots: list[tuple[int, Any | None, Any | None, bool]] = [
        (tier_lvl, monthly_plans.get(tier_lvl), yearly_plans.get(tier_lvl), True)
        for tier_lvl in all_tiers
    ]
    for o_plan in other_plans:
        tier_lvl = resolve_tier_level(getattr(o_plan, "tier_level", None), default=1)
        dur = (getattr(o_plan, "duration", "monthly") or "monthly").strip().lower()
        tier_slots.append(
            (tier_lvl, o_plan if dur != "yearly" else None, o_plan if dur == "yearly" else None, False)
        )

    landing_tiers: list[dict[str, Any]] = []
    for tier_lvl, m_plan, y_plan, is_primary_slot in tier_slots:
        primary_plan = m_plan or y_plan
        is_popular = is_primary_slot and (tier_lvl == 1)
        if is_primary_slot:
            cta = "Start with Standard" if tier_lvl == 1 else ("Go Pro" if tier_lvl == 2 else f"Start with {primary_plan.name}")
        else:
            cta = f"Choose {primary_plan.name}"
        landing_tiers.append(
            _build_landing_tier_entry(
                tier_lvl=tier_lvl,
                m_plan=m_plan,
                y_plan=y_plan,
                is_popular=is_popular,
                cta_label=cta,
            )
        )

    return landing_tiers
