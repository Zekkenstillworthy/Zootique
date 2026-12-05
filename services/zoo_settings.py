from __future__ import annotations

from datetime import datetime
import json
from typing import Any

from models import SystemSetting, db


SUPPORTED_PAYMENT_METHODS = ("gcash", "maya", "card", "cash_on_arrival")
DEFAULT_PAYMENT_METHODS = list(SUPPORTED_PAYMENT_METHODS)


def _key(zoo_id: int, name: str) -> str:
    return f"zoo:{int(zoo_id)}:{name}"


def get_zoo_setting(zoo_id: int, name: str, default: Any) -> Any:
    setting = SystemSetting.query.filter_by(key=_key(zoo_id, name)).first()
    if not setting:
        return default
    try:
        return json.loads(setting.value)
    except (TypeError, ValueError):
        return default


def save_zoo_setting(zoo_id: int, name: str, value: Any) -> SystemSetting:
    key = _key(zoo_id, name)
    setting = SystemSetting.query.filter_by(key=key).first()
    if not setting:
        setting = SystemSetting(key=key, value="null")
        db.session.add(setting)
    setting.value = json.dumps(value)
    return setting


def get_payment_methods(zoo_id: int) -> list[str]:
    value = get_zoo_setting(zoo_id, "payment_methods", DEFAULT_PAYMENT_METHODS)
    if not isinstance(value, list):
        return list(DEFAULT_PAYMENT_METHODS)
    return [method for method in SUPPORTED_PAYMENT_METHODS if method in value]


def get_availability_settings(zoo_id: int) -> dict[str, Any]:
    defaults = {
        "closure_days": [0],
        "max_advance_days": 90,
    }
    value = get_zoo_setting(zoo_id, "availability", defaults)
    if not isinstance(value, dict):
        return defaults
    return {
        "closure_days": value.get("closure_days", defaults["closure_days"]),
        "max_advance_days": value.get("max_advance_days", defaults["max_advance_days"]),
        "daily_capacity": value.get("daily_capacity"),
        "opening_time": value.get("opening_time"),
        "closing_time": value.get("closing_time"),
    }


def _format_visiting_time(raw: str | None, fallback: str) -> str:
    value = (raw or "").strip()
    if not value:
        return fallback
    for fmt in ("%H:%M", "%I:%M %p", "%I:%M%p"):
        try:
            return datetime.strptime(value, fmt).strftime("%I:%M %p")
        except ValueError:
            continue
    return value


def get_zoo_visiting_hours(zoo_id: int | None, services: list[Any] | None = None) -> tuple[str, str, str]:
    """Return formatted (opening_display, closing_display, range_display) for a facility."""
    settings = get_availability_settings(zoo_id) if zoo_id else {}
    first_service = next((s for s in (services or []) if getattr(s, "opening_time", None) and getattr(s, "closing_time", None)), None)

    opening_raw = settings.get("opening_time") or (first_service.opening_time if first_service else None) or "08:00"
    closing_raw = settings.get("closing_time") or (first_service.closing_time if first_service else None) or "17:00"

    opening_disp = _format_visiting_time(opening_raw, "08:00 AM")
    closing_disp = _format_visiting_time(closing_raw, "05:00 PM")
    return opening_disp, closing_disp, f"{opening_disp} – {closing_disp}"
