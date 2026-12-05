from __future__ import annotations

import secrets
from datetime import datetime, timedelta

from models import SubscriptionPayment, SubscriptionPlan, ZooSubscription, db
from services.subscription_catalog import resolve_tier_level


class SubscriptionServiceError(Exception):
    pass


class SubscriptionValidationError(SubscriptionServiceError):
    pass


def _months_to_duration(months: int) -> timedelta:
    return timedelta(days=30 * months)


def _duration_to_timedelta(duration_value: int, duration_unit: str) -> timedelta:
    unit = (duration_unit or "").strip().lower()
    if unit in {"day", "days"}:
        return timedelta(days=duration_value)
    if unit in {"week", "weeks"}:
        return timedelta(weeks=duration_value)
    if unit in {"month", "months", "monthly"}:
        return _months_to_duration(duration_value)
    if unit in {"year", "years", "yearly"}:
        return _months_to_duration(12 * duration_value)
    raise SubscriptionValidationError("Duration unit must be days, weeks, or months.")


def plan_duration_timedelta(plan: SubscriptionPlan) -> timedelta:
    """Compute the exact duration timedelta for a SubscriptionPlan (days, weeks, months, yearly)."""
    dur = (getattr(plan, "duration", "monthly") or "monthly").strip().lower()
    raw_val = getattr(plan, "duration_value", None)
    if raw_val is None:
        raw_val = getattr(plan, "duration_months", 12 if dur == "yearly" else 1)
    try:
        val = max(int(raw_val or 1), 1)
    except (TypeError, ValueError):
        val = 1

    if dur == "yearly":
        months = max(int(getattr(plan, "duration_months", 12) or 12), 12 * val)
        return _months_to_duration(months)
    if dur in {"days", "weeks", "months"}:
        return _duration_to_timedelta(val, dur)
    return _months_to_duration(max(int(getattr(plan, "duration_months", 1) or 1), 1))


def has_zoo_used_free_tier(zoo_id: int | None) -> bool:
    """Return True if this facility has already used any Free Tier (tier_level == 0) subscription."""
    if not zoo_id:
        return False
    existing_free = (
        ZooSubscription.query
        .join(SubscriptionPlan, ZooSubscription.plan_id == SubscriptionPlan.id)
        .filter(
            ZooSubscription.zoo_id == zoo_id,
            SubscriptionPlan.tier_level == 0,
        )
        .first()
    )
    return existing_free is not None


def _new_subscription_reference(prefix: str, subscription_id: int) -> str:
    return f"{prefix}-{subscription_id}-{secrets.token_hex(4).upper()}"


def renew_zoo_subscription(*, subscription: ZooSubscription, months: int | None = None, amount: float | None = None):
    if not subscription:
        raise SubscriptionValidationError("Subscription not found.")

    plan = subscription.plan
    if not plan or not plan.is_active:
        raise SubscriptionValidationError("Subscription plan is not active.")
    if float(plan.price or 0) <= 0:
        raise SubscriptionValidationError("Subscription plan price must be greater than zero.")

    cycle_months = months or int(plan.duration_months or 1)
    if cycle_months < 1:
        raise SubscriptionValidationError("Renewal duration must be at least 1 month.")

    now = datetime.utcnow()
    period_start = subscription.end_date if subscription.end_date and subscription.end_date > now else now
    period_end = period_start + _months_to_duration(cycle_months)

    normalized_amount = float(amount if amount is not None else plan.price * (cycle_months / max(plan.duration_months, 1)))
    if normalized_amount <= 0:
        raise SubscriptionValidationError("Renewal amount must be greater than zero.")

    payment = SubscriptionPayment(
        subscription_id=subscription.id,
        amount=normalized_amount,
        paid_at=now,
        period_start=period_start,
        period_end=period_end,
        reference=_new_subscription_reference("RENEW", subscription.id),
        status="paid",
    )

    subscription.end_date = period_end
    subscription.status = "active"

    db.session.add(payment)
    db.session.commit()
    return payment


def cancel_zoo_subscription(*, subscription: ZooSubscription):
    if not subscription:
        raise SubscriptionValidationError("Subscription not found.")

    now = datetime.utcnow()
    subscription.end_date = now
    subscription.status = "expired"
    db.session.commit()
    return subscription


def change_zoo_subscription_plan(*, subscription: ZooSubscription, new_plan: SubscriptionPlan, bill_now: bool = True):
    if not subscription:
        raise SubscriptionValidationError("Subscription not found.")
    if not new_plan or not new_plan.is_active:
        raise SubscriptionValidationError("Selected plan is not active.")

    now = datetime.utcnow()
    new_end = now + plan_duration_timedelta(new_plan)

    subscription.plan_id = new_plan.id
    subscription.start_date = now
    subscription.end_date = new_end
    subscription.status = "active"

    payment = None
    if bill_now:
        payment = SubscriptionPayment(
            subscription_id=subscription.id,
            amount=float(new_plan.price),
            paid_at=now,
            period_start=now,
            period_end=new_end,
            reference=_new_subscription_reference("PLAN", subscription.id),
            status="paid",
        )
        db.session.add(payment)

    db.session.commit()
    return subscription, payment


def subscribe_zoo_to_plan(
    *,
    zoo_id: int,
    plan: SubscriptionPlan,
    auto_approve: bool = True,
    payment_method: str | None = None,
) -> ZooSubscription:
    """Create a new subscription for a Zoo Admin.

    Subscriptions are activated immediately upon subscribing, with an accompanying
    payment record created.
    """
    if not plan or not plan.is_active:
        raise SubscriptionValidationError("Selected plan is not available." if not plan else "Selected plan is not active.")

    if resolve_tier_level(getattr(plan, "tier_level", None), 1) == 0 and has_zoo_used_free_tier(zoo_id):
        raise SubscriptionValidationError(
            "Your Free Tier has already been used and is no longer available for your facility. Please upgrade to Standard or Pro."
        )

    now = datetime.utcnow()
    end_date = now + plan_duration_timedelta(plan)

    # Cancel any existing pending subscription for this zoo to avoid duplicates
    existing_pending = (
        ZooSubscription.query
        .filter_by(zoo_id=zoo_id, status="pending")
        .first()
    )
    if existing_pending:
        db.session.delete(existing_pending)
        db.session.flush()

    subscription = ZooSubscription(
        zoo_id=zoo_id,
        plan_id=plan.id,
        start_date=now,
        end_date=end_date,
        status="active" if auto_approve else "pending",
    )
    db.session.add(subscription)
    db.session.flush()  # get the id before creating payment

    if auto_approve:
        previous_active = (
            ZooSubscription.query
            .filter(
                ZooSubscription.zoo_id == zoo_id,
                ZooSubscription.id != subscription.id,
                ZooSubscription.status == "active",
            )
            .all()
        )
        for previous in previous_active:
            previous.status = "expired"
            previous.end_date = now

        payment = SubscriptionPayment(
            subscription_id=subscription.id,
            amount=float(plan.price),
            paid_at=now,
            period_start=now,
            period_end=end_date,
            reference=_new_subscription_reference("SELF", subscription.id),
            payment_method=payment_method,
            status="paid",
        )
        db.session.add(payment)

    db.session.commit()
    return subscription


def approve_pending_subscription(*, subscription: ZooSubscription) -> tuple[ZooSubscription, SubscriptionPayment]:
    """Super Admin approves a pending self-subscription request."""
    if not subscription:
        raise SubscriptionValidationError("Subscription not found.")
    if subscription.status != "pending":
        raise SubscriptionValidationError("Subscription is not pending approval.")

    now = datetime.utcnow()
    previous_active = (
        ZooSubscription.query
        .filter(
            ZooSubscription.zoo_id == subscription.zoo_id,
            ZooSubscription.id != subscription.id,
            ZooSubscription.status == "active",
        )
        .all()
    )
    for previous in previous_active:
        previous.status = "expired"
        previous.end_date = now
    subscription.status = "active"
    subscription.start_date = now
    subscription.end_date = now + plan_duration_timedelta(subscription.plan)

    payment = SubscriptionPayment(
        subscription_id=subscription.id,
        amount=float(subscription.plan.price),
        paid_at=now,
        period_start=subscription.start_date,
        period_end=subscription.end_date,
        reference=_new_subscription_reference("APPR", subscription.id),
        status="paid",
    )
    db.session.add(payment)
    db.session.commit()
    return subscription, payment


def set_zoo_free_tier_duration(
    *,
    zoo_id: int,
    duration_value: int,
    duration_unit: str,
    apply_from: str = "today",
    free_plan: SubscriptionPlan | None = None,
) -> ZooSubscription:
    """Assign or update a specific Zoo Admin's Free Tier duration in days, weeks, or months."""
    try:
        value = int(duration_value)
    except (TypeError, ValueError) as exc:
        raise SubscriptionValidationError("Duration must be a whole number.") from exc
    if value < 1 or value > 3650:
        raise SubscriptionValidationError("Duration must be between 1 and 3,650.")

    unit = (duration_unit or "").strip().lower()
    if unit not in {"days", "weeks", "months", "day", "week", "month"}:
        raise SubscriptionValidationError("Duration unit must be Days, Weeks, or Months.")

    mode = (apply_from or "today").strip().lower()
    if mode not in {"today", "extend", "start"}:
        mode = "today"

    if free_plan is None:
        free_plan = (
            SubscriptionPlan.query
            .filter_by(tier_level=0)
            .order_by(SubscriptionPlan.is_active.desc(), SubscriptionPlan.id.asc())
            .first()
        )
    if not free_plan:
        raise SubscriptionValidationError("No Free Tier plan is configured. Create a Free Tier plan first.")

    now = datetime.utcnow()
    delta = _duration_to_timedelta(value, unit)

    existing_subs = (
        ZooSubscription.query
        .filter_by(zoo_id=zoo_id)
        .order_by(ZooSubscription.end_date.desc(), ZooSubscription.id.desc())
        .all()
    )
    free_sub = next(
        (sub for sub in existing_subs if sub.plan and resolve_tier_level(sub.plan.tier_level, 1) == 0),
        None,
    )

    if free_sub is not None:
        if mode == "extend":
            base_dt = free_sub.end_date if (free_sub.end_date and free_sub.end_date > now) else now
        elif mode == "start":
            base_dt = free_sub.start_date or now
        else:
            base_dt = now
            free_sub.start_date = now

        new_end = base_dt + delta
        free_sub.plan_id = free_plan.id
        free_sub.end_date = new_end
        free_sub.status = "active" if new_end >= now else "expired"
        target_sub = free_sub
    else:
        base_dt = now
        if mode == "extend" and existing_subs:
            latest_end = existing_subs[0].end_date
            if latest_end and latest_end > now:
                base_dt = latest_end
        new_end = base_dt + delta
        target_sub = ZooSubscription(
            zoo_id=zoo_id,
            plan_id=free_plan.id,
            start_date=now,
            end_date=new_end,
            status="active" if new_end >= now else "expired",
        )
        db.session.add(target_sub)
        db.session.flush()

        payment = SubscriptionPayment(
            subscription_id=target_sub.id,
            amount=0.0,
            paid_at=now,
            period_start=now,
            period_end=new_end,
            reference=_new_subscription_reference("FREE", target_sub.id),
            payment_method="Super Admin Free Tier Limit",
            status="paid",
        )
        db.session.add(payment)

    for sub in existing_subs:
        if sub.id != target_sub.id and sub.status in {"active", "pending"}:
            sub.status = "expired"
            if sub.end_date and sub.end_date > now:
                sub.end_date = now

    db.session.commit()
    return target_sub
