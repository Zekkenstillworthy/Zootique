from __future__ import annotations

from datetime import datetime, date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from zoneinfo import ZoneInfo
import calendar
from functools import wraps
import json
import math
import os
import re
import secrets
from urllib.parse import urlparse, unquote

from flask import Blueprint, current_app, render_template, abort, request, redirect, url_for, flash, session, jsonify
from sqlalchemy import func, or_, and_
from sqlalchemy.orm import joinedload
from werkzeug.utils import secure_filename

from models import db, Zoo, Animal, Service, Booking, BookingPayment, BookingBundle, BookingTicket, Event, Promotion, Feedback, ParkRule, User, ZooZone, EstablishmentType, EstablishmentRegistration, Notification, TriviaQuestion, VisitorTriviaLog, VisitorBadge, LoyaltyAccount, LoyaltyTransaction, UserLinkedAccount
from services import (
    BookingAuthorizationError,
    BookingValidationError,
    process_booking_checkout,
    validate_booking_details,
    reserve_booking_capacity,
    FeedbackAuthorizationError,
    FeedbackValidationError,
    create_visitor_feedback,
    delete_visitor_feedback,
    feedback_aliases_for_user,
    is_feedback_owned_by_user,
    update_visitor_feedback,
)
from services.storage import save_uploaded_image as _save_uploaded_image
from services.visitor_notifications import ensure_visitor_notifications
from services.pricing import PricingError, calculate_booking_price, extract_guest_options, guest_limits
from services.service_catalog import (
    BOOKING_VENUE_CATEGORIES,
    SERVICE_CATEGORIES,
    SERVICE_CATEGORY_VALUES,
    is_booking_pass_service as _is_booking_pass_service,
    validate_promotion_for_selection,
)
from services.tickets import issue_ticket, sign_ticket, qr_data_uri
from services.loyalty import get_settings, points_discount, record_transaction
from services.cancellation import cancel_visitor_booking
from services.zoo_settings import get_payment_methods, get_availability_settings, get_zoo_visiting_hours

visitor_bp = Blueprint("visitor", __name__)


@visitor_bp.before_request
def require_visitor_csrf():
    if request.method not in {"POST", "PUT", "PATCH", "DELETE"} or request.path.startswith(("/visitor/api/", "/visitor/notifications/")):
        return None

    expected = session.get("_csrf_token")
    provided = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
    if not expected or not provided or not secrets.compare_digest(str(expected), str(provided)):
        abort(400, description="Invalid or missing CSRF token.")
    return None


def _site_today() -> date:
    timezone_name = (str(current_app.config.get("SITE_TIMEZONE", "Asia/Manila")) or "Asia/Manila").strip()
    try:
        return datetime.now(ZoneInfo(timezone_name)).date()
    except Exception:
        return datetime.now(ZoneInfo("Asia/Manila")).date()


def _is_user_active(user: User | None) -> bool:
    if not user:
        return False
    status = getattr(user, "status", "active")
    return str(status or "active").strip().lower() == "active"


@visitor_bp.before_request
def _activate_saved_visitor_role():
    """Activate the saved Visitor role (if present) for all visitor pages.

    Some visitor routes are intentionally public (e.g. promotions/events). Without
    this hook, those pages won't call the login guard and the base navbar will
    render the guest header even when the user has previously signed in as a
    Visitor (stored in session['auth_by_role']).
    """

    auth_by_role = session.get("auth_by_role")
    if not isinstance(auth_by_role, dict):
        return None

    role_state = auth_by_role.get("visitor")
    if not isinstance(role_state, dict):
        return None

    role_user_id = role_state.get("user_id")
    if not role_user_id:
        return None

    # If Visitor role is already active, nothing to do.
    if session.get("role") == "visitor" and session.get("user_id"):
        return None

    try:
        visitor_user_id = int(role_user_id)
    except Exception:
        return None

    user = db.session.get(User, visitor_user_id)
    if not _is_user_active(user):
        # Stored role is stale; remove it so the UI doesn't flip-flop.
        auth_by_role.pop("visitor", None)
        session["auth_by_role"] = auth_by_role
        return None

    session["user_id"] = int(user.id)
    session["role"] = "visitor"
    session["full_name"] = user.full_name or role_state.get("full_name") or session.get("full_name")
    session.permanent = True
    session.modified = True
    return None


def _selected_zoo_id() -> int | None:
    # First check if zoo_id is provided in URL parameters or form
    arg_zoo = request.args.get("zoo_id") or request.form.get("zoo_id")
    if arg_zoo and str(arg_zoo).isdigit():
        val = int(arg_zoo)
        if val > 0:
            session["selected_zoo_id"] = val
            session.modified = True
            return val

    zoo_id = session.get("selected_zoo_id")
    if zoo_id is None:
        return None
    try:
        zoo_id_int = int(zoo_id)
    except Exception:
        return None
    return zoo_id_int if zoo_id_int > 0 else None


def _maybe_filter_by_selected_zoo(query, model):
    """Filter a SQLAlchemy query strictly by the selected zoo."""
    selected_zoo_id = _selected_zoo_id()
    if not selected_zoo_id:
        return query
    if hasattr(model, "zoo_id"):
        return query.filter(model.zoo_id == selected_zoo_id)
    return query


def _strip_mvp_terms(value: str | None) -> str | None:
    if not value:
        return value
    cleaned = re.sub(r"\(\s*mvp\s*\)", "", value, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bmvp\b", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    return cleaned.strip()


@visitor_bp.app_template_filter("public_text")
def public_text(value: str | None) -> str | None:
    if not value:
        return value
    cleaned = re.sub(r"\[\s*zootique-[^\]]+\]", "", value, flags=re.IGNORECASE)
    return _strip_mvp_terms(cleaned)


def _current_user() -> User | None:
    user_id = session.get("user_id")
    if not user_id:
        return None
    return db.session.get(User, user_id)


def _require_visitor_login():
    auth_by_role = session.get("auth_by_role")
    if not isinstance(auth_by_role, dict):
        auth_by_role = {}

    role_state = auth_by_role.get("visitor") if isinstance(auth_by_role, dict) else None
    role_user_id = role_state.get("user_id") if isinstance(role_state, dict) else None

    # If we have a visitor role session saved, activate it for this request.
    if role_user_id:
        session["user_id"] = role_user_id
        session["role"] = "visitor"
        if role_state.get("full_name"):
            session["full_name"] = role_state.get("full_name")

    if session.get("user_id") and session.get("role") == "visitor":
        user = _current_user()
        if _is_user_active(user):
            # Keep role-specific state in sync.
            auth_by_role["visitor"] = {"user_id": int(user.id), "full_name": user.full_name}
            session["auth_by_role"] = auth_by_role
            session.permanent = True
            session.modified = True
            return None
        # Session is stale (user deleted/suspended). Force sign-in for visitor role only.
        auth_by_role.pop("visitor", None)
        session["auth_by_role"] = auth_by_role
        session.pop("user_id", None)
        session.pop("role", None)
    flash("Please sign in as a Visitor to continue.", "error")
    next_url = request.full_path
    if next_url.endswith("?"):
        next_url = next_url[:-1]
    return redirect(url_for("auth.login", module_name="visitor", next=next_url))


def visitor_login_required(view_func):
    @wraps(view_func)
    def _wrapped(*args, **kwargs):
        # Adopt zoo_id if passed in query string or form
        arg_zoo = request.args.get("zoo_id") or request.form.get("zoo_id")
        if arg_zoo and str(arg_zoo).isdigit():
            val = int(arg_zoo)
            if val > 0:
                session["selected_zoo_id"] = val
                session.modified = True

        maybe_redirect = _require_visitor_login()
        if maybe_redirect is not None:
            if request.path.startswith("/visitor/api/"):
                return jsonify({"success": False, "error": "Not authenticated"}), 401
            return maybe_redirect

        # Require Zoo selection before accessing protected visitor pages.
        if session.get("role") == "visitor":
            if (
                request.endpoint not in {
                    "visitor.choose_zoo",
                    "visitor.select_zoo",
                    "visitor.list_zoos",
                    "visitor.profile",
                    "visitor.visitor_availability",
                    "visitor.api_trivia_submit",
                    "visitor.mark_notification_read",
                    "visitor.mark_all_notifications_read",
                }
                and not session.get("selected_zoo_id")
            ):
                if request.path.startswith("/visitor/api/"):
                    return jsonify({
                        "success": False,
                        "error": "Select a zoo before using this API.",
                    }), 409
                next_url = request.full_path
                if next_url.endswith("?"):
                    next_url = next_url[:-1]
                return redirect(url_for("visitor.choose_zoo", next=next_url))
        return view_func(*args, **kwargs)

    return _wrapped


def _safe_relative_redirect(target: str | None):
    if not target:
        return None
    parsed = urlparse(target)
    if parsed.scheme == "" and parsed.netloc == "" and parsed.path.startswith("/"):
        return redirect(target)
    return None


@visitor_bp.post("/select-zoo")
def select_zoo():
    """Dedicated POST handler for zoo selection. Separated from the GET so the
    @visitor_login_required decorator doesn't block a cold-start serverless POST.
    We manually re-hydrate the session here from auth_by_role if needed.
    """
    # Re-hydrate session from stored role state (handles Vercel cold-starts)
    auth_by_role = session.get("auth_by_role")
    if isinstance(auth_by_role, dict):
        role_state = auth_by_role.get("visitor")
        if isinstance(role_state, dict) and role_state.get("user_id"):
            if not (session.get("user_id") and session.get("role") == "visitor"):
                session["user_id"] = int(role_state["user_id"])
                session["role"] = "visitor"
                session["full_name"] = role_state.get("full_name", "")
                session.permanent = True
                session.modified = True

    # Must be logged in as visitor to select a zoo
    if not (session.get("user_id") and session.get("role") == "visitor"):
        flash("Please sign in as a Visitor to continue.", "error")
        return redirect(url_for("auth.login", module_name="visitor"))

    zoo_id_raw = (request.form.get("zoo_id") or "").strip()
    next_raw = (request.form.get("next") or "").strip() or None

    if zoo_id_raw.isdigit():
        zoo_id = int(zoo_id_raw)
        if Zoo.query.count() > 0:
            zoo = db.session.get(Zoo, zoo_id)
            if not zoo:
                flash("Selected zoo was not found.", "error")
                return redirect(url_for("visitor.choose_zoo"))

        session["selected_zoo_id"] = zoo_id
        session.modified = True
        stored_next = (session.pop("post_login_next", None) or "").strip() or None
        maybe_next = _safe_relative_redirect(stored_next) or _safe_relative_redirect(next_raw)
        if maybe_next:
            return maybe_next
        return redirect(url_for("visitor.home"))

    flash("Please select a zoo.", "error")
    return redirect(url_for("visitor.choose_zoo"))


@visitor_bp.route("/choose-zoo", methods=["GET", "POST"])
@visitor_bp.route("/choose-zoo/<string:category_name>", methods=["GET", "POST"])
@visitor_login_required
def choose_zoo(category_name=None):
    if request.method == "POST":
        return select_zoo()

    session.pop("selected_zoo_id", None)

    all_zoos = Zoo.query.order_by(Zoo.id.asc()).all()

    def _zoo_field(zoo_obj, field: str):
        if zoo_obj is None:
            return None
        if hasattr(zoo_obj, field):
            return getattr(zoo_obj, field)
        if isinstance(zoo_obj, dict):
            return zoo_obj.get(field)
        return None

    def _zoo_type(zoo_obj) -> str | None:
        raw = _zoo_field(zoo_obj, "type")
        if raw is None:
            return None
        value = str(raw).strip()
        return value or None

    # Build the list of available categories from active EstablishmentTypes
    active_types = EstablishmentType.query.filter_by(is_active=True).order_by(EstablishmentType.name.asc()).all()

    category_counts: dict[str, int] = {}
    category_images: dict[str, str] = {}
    icon_map: dict[str, str] = {
        "Zoo Park": "fa-paw",
        "Farm Animal Attraction": "fa-cow",
        "Farm Attraction": "fa-tractor",
    }

    for et in active_types:
        category_counts[et.name] = 0
        icon = et.icon_class or "fa-tree"
        if " " in icon:
            icon = icon.split()[-1]
        icon_map[et.name] = icon

    for zoo in all_zoos:
        t = _zoo_type(zoo)
        if t:
            category_counts[t] = category_counts.get(t, 0) + 1
            if t not in category_images:
                img = _zoo_field(zoo, "image_url")
                if img:
                    category_images[t] = img

    categories = list(category_counts.keys())

    raw_selected = (category_name or request.args.get("type") or "").strip() or None
    selected_type = None
    if raw_selected:
        raw_selected = unquote(raw_selected).strip()
        # Match case-insensitively against known categories or raw string
        matched = next((c for c in category_counts if c.lower().strip() == raw_selected.lower().strip()), raw_selected)
        selected_type = matched

    filtered_zoos = (
        [z for z in all_zoos if _zoo_type(z) and _zoo_type(z).lower().strip() == selected_type.lower().strip()]
        if selected_type
        else []
    )

    selected_zoo = None
    selected_id = session.get("selected_zoo_id")
    if selected_id:
        if isinstance(all_zoos, list) and all_zoos and isinstance(all_zoos[0], dict):
            selected_zoo = next((z for z in all_zoos if z.get("id") == selected_id), None)
        else:
            selected_zoo = db.session.get(Zoo, int(selected_id))

    next_url = (request.args.get("next") or "").strip() or None
    return render_template(
        "visitor/choose_zoo.html",
        zoos=filtered_zoos,
        zoo_categories=categories,
        selected_type=selected_type,
        category_counts=category_counts,
        category_icon_map=icon_map,
        category_images=category_images,
        selected_zoo=selected_zoo,
        next_url=next_url,
    )


def _generate_booking_id() -> str:
    """Generate a unique booking ID using cryptographically random hex.

    Uses secrets.token_hex instead of DB max-query to avoid race conditions
    when multiple bookings are created simultaneously.
    """
    return f"BK-{secrets.token_hex(5).upper()}"


def _booking_supports_user_id() -> bool:
    """Use the migrated Booking model without blocking on schema reflection."""
    return "user_id" in Booking.__table__.columns


def _booking_owner_aliases(user: User) -> list[str]:
    aliases = sorted(_feedback_owner_aliases(user))
    # Ensure we always have at least one alias.
    if not aliases and user.email:
        aliases = [user.email]
    return aliases


def _booking_owner_filter(user: User):
    if _booking_supports_user_id():
        return Booking.user_id == user.id
    # Legacy fallback (pre-migration)
    return Booking.visitor_name.in_(_booking_owner_aliases(user))


def _booking_owner_filter_by_id(user: User, booking_id: str):
    if _booking_supports_user_id():
        return (Booking.id == booking_id) & (Booking.user_id == user.id)
    return (Booking.id == booking_id) & (Booking.visitor_name.in_(_booking_owner_aliases(user)))


def _is_pass_booking(booking: Booking) -> bool:
    pricing_breakdown = booking.pricing_breakdown
    return isinstance(pricing_breakdown, dict) and bool(pricing_breakdown.get("passes"))


def _feedback_owner_aliases(user: User) -> set[str]:
    return feedback_aliases_for_user(user)


def _feedback_owned_by_user(feedback: Feedback, user: User) -> bool:
    return is_feedback_owned_by_user(feedback, user)

@visitor_bp.get("/")
@visitor_login_required
def home():
    if session.get("user_id") and session.get("role") == "visitor" and not session.get("selected_zoo_id"):
        return redirect(url_for("visitor.choose_zoo"))

    zoos = Zoo.query.order_by(Zoo.id.asc()).all()
    services = _maybe_filter_by_selected_zoo(
        Service.query.filter(Service.catalog_type != "pass"), Service
    ).order_by(Service.id.asc()).all()
    promotions = _maybe_filter_by_selected_zoo(Promotion.query, Promotion).order_by(Promotion.id.asc()).all()
    events = _maybe_filter_by_selected_zoo(Event.query, Event).order_by(Event.id.asc()).all()

    selected_zoo_id = _selected_zoo_id()
    today = _site_today()
    week_start = today - timedelta(days=today.weekday())
    week_end = week_start + timedelta(days=6)
    events_this_week = []
    for event in events:
        try:
            event_day = date.fromisoformat((event.time or "").split()[0])
        except (TypeError, ValueError):
            continue
        if week_start <= event_day <= week_end:
            events_this_week.append(event)
    avg_rating = None
    if selected_zoo_id:
        avg_rating = db.session.query(func.avg(Feedback.rating)).filter(Feedback.zoo_id == selected_zoo_id).scalar()
    bookings_today = Booking.query.filter(Booking.zoo_id == selected_zoo_id, Booking.date == today.isoformat()).count() if selected_zoo_id else 0
    habitat_zone_names = {
        animal.habitat for animal in Animal.query.filter_by(zoo_id=selected_zoo_id).all() if animal.habitat
    } if selected_zoo_id else set()

    # Build zone → animals mapping for map popup
    # Priority: zone_id direct match → habitat name substring fallback
    zone_animals_map: dict[int, list[dict]] = {}
    if selected_zoo_id:
        _all_animals = Animal.query.filter_by(zoo_id=selected_zoo_id).all()
        _all_zones = ZooZone.query.filter_by(zoo_id=selected_zoo_id).all()
        for _zone in _all_zones:
            _zone_name_lower = (_zone.name or "").lower()
            matched = []
            for _a in _all_animals:
                # Prefer explicit zone_id assignment
                if getattr(_a, "zone_id", None) == _zone.id:
                    matched.append({"id": _a.id, "name": _a.name or _a.species or "Animal", "species": _a.species or "", "image_url": _a.image_url or ""})
                elif not getattr(_a, "zone_id", None):
                    # Fallback: match by habitat text if no zone_id set
                    _hab = (_a.habitat or "").lower()
                    if _zone_name_lower and (_zone_name_lower in _hab or _hab in _zone_name_lower or _hab == _zone_name_lower):
                        matched.append({"id": _a.id, "name": _a.name or _a.species or "Animal", "species": _a.species or "", "image_url": _a.image_url or ""})
            zone_animals_map[_zone.id] = matched

    user = _current_user()
    bookings: list[Booking] | list[dict]
    if user and session.get("role") == "visitor":
        booking_query = Booking.query.filter(_booking_owner_filter(user))
        if selected_zoo_id:
            booking_query = booking_query.filter(Booking.zoo_id == selected_zoo_id)
        bookings = booking_query.order_by(Booking.created_at.desc()).limit(5).all()
    else:
        # Never return cross-zoo booking data without a valid user context.
        bookings = []

    selected_zoo = None
    if selected_zoo_id:
        if zoos and isinstance(zoos[0], dict):
            selected_zoo = next((z for z in zoos if z.get("id") == selected_zoo_id), None)
        else:
            selected_zoo = db.session.get(Zoo, selected_zoo_id)

    if not selected_zoo:
        # selected_zoo_id in session no longer matches any zoo (deleted zoo, stale session).
        # Clear the stale selection and send the visitor to choose a valid zoo.
        session.pop("selected_zoo_id", None)
        return redirect(url_for("visitor.choose_zoo"))
    landing_map = None

    if selected_zoo:
        if isinstance(selected_zoo, dict):
            image_url = selected_zoo.get("landing_map_image_url")
            if image_url:
                landing_map = {
                    "title": _strip_mvp_terms(selected_zoo.get("landing_map_title") or f"{selected_zoo.get('name', 'Zoo')} Visitor Map") or "",
                    "description": _strip_mvp_terms(selected_zoo.get("landing_map_description") or "Use this map to plan your route before exploring.") or "",
                    "image_url": image_url,
                    "updated_at": selected_zoo.get("landing_map_updated_at"),
                }
        else:
            image_url = (getattr(selected_zoo, "landing_map_image_url", None) or "").strip()

            if image_url:
                landing_map = {
                    "title": _strip_mvp_terms(getattr(selected_zoo, "landing_map_title", None) or f"{selected_zoo.name} Visitor Map") or "",
                    "description": _strip_mvp_terms(getattr(selected_zoo, "landing_map_description", None) or "Use this map to plan your route before exploring.") or "",
                    "image_url": image_url,
                    "updated_at": getattr(selected_zoo, "landing_map_updated_at", None),
                }

    return render_template(
        "visitor/home.html",
        zoo=selected_zoo,
        services=services,
        bookings=bookings,
        promotions=promotions,
        events=events,
        events_this_week=events_this_week,
        avg_rating=round(float(avg_rating), 1) if avg_rating is not None else None,
        bookings_today=bookings_today,
        habitat_zone_names=habitat_zone_names,
        landing_map=landing_map,
        zone_animals_map=zone_animals_map,
    )

@visitor_bp.get("/zoos")
def list_zoos():
    db_zoos = Zoo.query.order_by(Zoo.id.asc()).all()
    if not db_zoos:
        return render_template("visitor/zoos.html", zoos=[])

    zoos = []
    for zoo in db_zoos:
        type_name = (zoo.type or "Zoo Park").strip()
        lowered_type = type_name.lower()
        if "wildlife" in lowered_type:
            type_slug = "wildlife"
        elif "farm" in lowered_type:
            type_slug = "farm"
        else:
            type_slug = "zoo"

        rating_value = (
            db.session.query(func.avg(Feedback.rating))
            .filter(Feedback.zoo_id == zoo.id)
            .scalar()
            or 0
        )
        min_price = (
            db.session.query(func.min(Service.price))
            .filter(Service.zoo_id == zoo.id)
            .scalar()
            or 0
        )

        zoos.append(
            {
                "id": zoo.id,
                "name": zoo.name,
                "type": type_name,
                "type_slug": type_slug,
                "location": zoo.location or "Location unavailable",
                "description": zoo.description or "Discover curated wildlife experiences.",
                "image_url": zoo.image_url or "",
                "rating": round(float(rating_value), 1),
                "price": float(min_price or 0),
            }
        )

    return render_template("visitor/zoos.html", zoos=zoos)

@visitor_bp.get("/zoos/<int:zoo_id>")
def zoo_detail(zoo_id: int):
    zoo = db.session.get(Zoo, zoo_id)
    if zoo:
        session["selected_zoo_id"] = zoo.id
        session.modified = True
        zoo_animals = Animal.query.filter_by(zoo_id=zoo_id).order_by(Animal.id.asc()).all()
        zoo_services = (
            Service.query
            .filter(Service.zoo_id == zoo_id, Service.catalog_type != "pass")
            .order_by(Service.id.asc())
            .all()
        )
        registration = EstablishmentRegistration.query.filter_by(zoo_id=zoo_id).order_by(EstablishmentRegistration.id.desc()).first()
        _, _, visiting_hours = get_zoo_visiting_hours(zoo.id, zoo_services)
        return render_template(
            "visitor/zoo_detail.html",
            zoo=zoo,
            animals=zoo_animals,
            services=zoo_services,
            registration=registration,
            visiting_hours=visiting_hours,
        )

    abort(404)

@visitor_bp.get("/animals")
def animals():
    zoo_animals = _maybe_filter_by_selected_zoo(Animal.query, Animal).order_by(Animal.id.asc()).all()
    selected_zoo_id = _selected_zoo_id()
    zoo_zones = []
    if selected_zoo_id:
        zoo_zones = [
            zone for zone in ZooZone.query.filter_by(zoo_id=selected_zoo_id).order_by(ZooZone.id.asc()).all()
            if Animal.query.filter_by(zoo_id=selected_zoo_id, habitat=zone.name).count() > 0
        ]
    zone_counts = {
        zone.name: Animal.query.filter_by(zoo_id=selected_zoo_id, habitat=zone.name).count()
        for zone in zoo_zones
    }
    habitat_count = 0
    try:
        habitat_count = len({(getattr(a, "habitat", None) or "").strip() for a in zoo_animals if (getattr(a, "habitat", None) or "").strip()})
    except Exception:
        habitat_count = 0

    return render_template(
        "visitor/animals.html",
        animals=zoo_animals,
        animal_count=(len(zoo_animals) if isinstance(zoo_animals, list) else 0),
        habitat_count=habitat_count,
        zoo_zones=zoo_zones,
        zone_counts=zone_counts,
    )

@visitor_bp.get("/animals/<int:animal_id>")
def animal_detail(animal_id: int):
    animal = db.session.get(Animal, animal_id)
    if animal:
        selected_zoo_id = _selected_zoo_id()
        if selected_zoo_id and int(getattr(animal, "zoo_id", 0) or 0) != selected_zoo_id:
            abort(404)

        fun_facts_list = []
        if animal.fun_facts:
            raw_facts = [f.strip() for f in animal.fun_facts.replace('\r', '').split('\n')]
            fun_facts_list = [f.lstrip('•-*1234567890. ') for f in raw_facts if f]

        zone = db.session.get(ZooZone, animal.zone_id) if getattr(animal, "zone_id", None) else None
        zoo = db.session.get(Zoo, animal.zoo_id) if animal.zoo_id else None

        return render_template(
            "visitor/animal_detail.html",
            animal=animal,
            zone=zone,
            zoo=zoo,
            fun_facts_list=fun_facts_list,
        )

    abort(404)

def _parse_structured_booking_selection(mapping, selected_zoo_id: int | None):
    """Parse multi-bundle, per-booking, and per-service guest quantities, or fall back to legacy service_id/guests."""
    raw_items_json = (mapping.get("booking_items") or "").strip()
    qty_entries: dict[int, int] = {}

    if raw_items_json:
        try:
            parsed = json.loads(raw_items_json)
            if isinstance(parsed, list):
                for entry in parsed:
                    if not isinstance(entry, dict):
                        continue
                    sid = entry.get("service_id")
                    qty = entry.get("guests", 0)
                    if str(sid).isdigit():
                        q_int = int(qty or 0)
                        if q_int > 0:
                            qty_entries[int(sid)] = q_int
        except (ValueError, TypeError):
            pass

    for key in mapping.keys():
        if key.startswith("booking_qty_"):
            sid_part = key[len("booking_qty_"):]
            if sid_part.isdigit():
                try:
                    q_int = int((mapping.get(key) or "0").strip() or 0)
                except (ValueError, TypeError) as exc:
                    raise PricingError("Per-booking guest quantity must be a whole number.") from exc
                if q_int > 0:
                    qty_entries[int(sid_part)] = q_int

    raw_services_json = (mapping.get("service_items") or "").strip()
    service_qty_entries: dict[int, int] = {}
    if raw_services_json:
        try:
            parsed_svcs = json.loads(raw_services_json)
            if isinstance(parsed_svcs, list):
                for entry in parsed_svcs:
                    if not isinstance(entry, dict):
                        continue
                    sid = entry.get("service_id")
                    qty = entry.get("guests", entry.get("participating_guests", 0))
                    if str(sid).isdigit():
                        q_int = int(qty or 0)
                        if q_int > 0:
                            service_qty_entries[int(sid)] = q_int
        except (ValueError, TypeError):
            pass

    for key in mapping.keys():
        if key.startswith("service_qty_"):
            sid_part = key[len("service_qty_"):]
            if sid_part.isdigit():
                try:
                    q_int = int((mapping.get(key) or "0").strip() or 0)
                except (ValueError, TypeError) as exc:
                    raise PricingError("Participating guest quantity must be a whole number.") from exc
                if q_int > 0:
                    service_qty_entries[int(sid_part)] = q_int

    raw_bundles_json = (mapping.get("bundle_items") or "").strip()
    bundle_qty_entries: dict[int, int] = {}
    if raw_bundles_json:
        try:
            parsed_bundles = json.loads(raw_bundles_json)
            if isinstance(parsed_bundles, list):
                for entry in parsed_bundles:
                    if not isinstance(entry, dict):
                        continue
                    bid = entry.get("bundle_id")
                    b_qty = entry.get("guests", 0)
                    if str(bid).isdigit():
                        q_int = int(b_qty or 0)
                        if q_int > 0:
                            bundle_qty_entries[int(bid)] = q_int
        except (ValueError, TypeError):
            pass

    for key in mapping.keys():
        if key.startswith("bundle_qty_"):
            bid_part = key[len("bundle_qty_"):]
            if bid_part.isdigit():
                try:
                    q_int = int((mapping.get(key) or "0").strip() or 0)
                except (ValueError, TypeError) as exc:
                    raise PricingError("Bundle guest quantity must be a whole number.") from exc
                if q_int > 0:
                    bundle_qty_entries[int(bid_part)] = q_int

    has_booking_qty_fields = bool(raw_items_json) or any(k.startswith("booking_qty_") for k in mapping.keys())
    has_service_qty_fields = bool(raw_services_json) or any(k.startswith("service_qty_") for k in mapping.keys())
    has_bundle_qty_fields = bool(raw_bundles_json) or any(k.startswith("bundle_qty_") for k in mapping.keys())
    has_bundle_guests = (mapping.get("bundle_guests") or "").strip() != ""
    structured_mode = has_booking_qty_fields or has_service_qty_fields or has_bundle_qty_fields or has_bundle_guests

    bundle_id_raw = mapping.get("bundle_id")
    bundle_id = int(bundle_id_raw) if bundle_id_raw and str(bundle_id_raw).isdigit() else None
    bundle = db.session.get(BookingBundle, bundle_id) if bundle_id else None
    if bundle_id and not bundle:
        raise PricingError("Selected booking bundle was not found.")

    if not structured_mode:
        sid_raw = mapping.get("service_id")
        service_id = int(sid_raw) if sid_raw and str(sid_raw).isdigit() else None
        service = db.session.get(Service, service_id) if service_id else None
        if service and service.catalog_type == "pass":
            raise PricingError("Zoo passes must be reserved through the pass booking form.")
        guests_raw = mapping.get("guests")
        guests = int(guests_raw) if guests_raw and str(guests_raw).lstrip("-").isdigit() else 1
        return {
            "structured": False,
            "service": service,
            "bundle": bundle,
            "bundle_guests": None,
            "bundle_items": None,
            "booking_items": None,
            "service_items": None,
            "guests": guests,
            "involved_services": [service] if service else [],
        }

    bundle_items: list[tuple[BookingBundle, int]] = []
    if bundle_qty_entries:
        bundles_by_id = {
            b.id: b
            for b in BookingBundle.query.filter(BookingBundle.id.in_(list(bundle_qty_entries.keys()))).all()
        }
        for bid, b_qty in bundle_qty_entries.items():
            b_obj = bundles_by_id.get(bid)
            if not b_obj or not b_obj.is_active:
                raise PricingError("One of the selected booking bundles is no longer available.")
            if selected_zoo_id and b_obj.zoo_id != selected_zoo_id:
                raise PricingError("Selected booking bundle is not available for your chosen zoo.")
            bundle_items.append((b_obj, b_qty))
    elif bundle:
        raw_bg = (mapping.get("bundle_guests") or "").strip()
        if raw_bg:
            try:
                single_bg = int(raw_bg)
            except ValueError as exc:
                raise PricingError("Bundle guest count must be a whole number.") from exc
        else:
            single_bg = max(int(bundle.min_guests or 1), 1)
        bundle_items.append((bundle, single_bg))
    elif has_bundle_guests:
        try:
            if int((mapping.get("bundle_guests") or "0").strip() or 0) > 0:
                raise PricingError("Please select a booking bundle for bundle guests.")
        except ValueError:
            pass

    primary_bundle = bundle_items[0][0] if bundle_items else None
    bundle_guests = sum(b_qty for _, b_qty in bundle_items)

    all_choice_ids = set(qty_entries.keys()) | set(service_qty_entries.keys())
    services_by_id = (
        {
            s.id: s
            for s in Service.query.filter(Service.id.in_(list(all_choice_ids))).all()
        }
        if all_choice_ids
        else {}
    )

    booking_items: list[tuple[Service, int]] = []
    for sid, qty in qty_entries.items():
        svc = services_by_id.get(sid)
        if not svc or svc.catalog_type == "pass" or svc.service_status != "Active":
            raise PricingError("One of the selected bookings is no longer available.")
        if selected_zoo_id and svc.zoo_id != selected_zoo_id:
            raise PricingError("Selected booking is not available for your chosen zoo.")
        booking_items.append((svc, qty))

    service_items: list[tuple[Service, int]] = []
    for sid, qty in service_qty_entries.items():
        svc = services_by_id.get(sid)
        if not svc or svc.catalog_type == "pass" or svc.service_status != "Active":
            raise PricingError("One of the selected services is no longer available.")
        if selected_zoo_id and svc.zoo_id != selected_zoo_id:
            raise PricingError("Selected service is not available for your chosen zoo.")
        service_items.append((svc, qty))

    if not bundle_items and not booking_items and not service_items:
        raise PricingError("Please select a Booking Bundle, Booking, or Service.")

    primary_service = (
        booking_items[0][0]
        if booking_items
        else (service_items[0][0] if service_items else None)
    )
    bundle_services: list[Service] = []
    all_bundle_svc_ids: set[int] = set()
    for b_obj, _ in bundle_items:
        all_bundle_svc_ids.update(b_obj.get_service_id_list())
    if all_bundle_svc_ids:
        bundle_services = Service.query.filter(Service.id.in_(list(all_bundle_svc_ids))).all()
        if not primary_service:
            active_bundle_svcs = [s for s in bundle_services if s.service_status == "Active"]
            primary_service = active_bundle_svcs[0] if active_bundle_svcs else (bundle_services[0] if bundle_services else None)
    if not primary_service:
        sid_raw = mapping.get("service_id")
        if sid_raw and str(sid_raw).isdigit():
            primary_service = db.session.get(Service, int(sid_raw))
    if not primary_service and primary_bundle:
        primary_service = (
            Service.query.filter_by(zoo_id=primary_bundle.zoo_id, service_status="Active")
            .order_by(Service.id.asc())
            .first()
        )

    base_guests = bundle_guests + sum(qty for _, qty in booking_items)
    if base_guests > 0:
        total_guests = max(base_guests, max((qty for _, qty in service_items), default=0))
    else:
        total_guests = sum(qty for _, qty in service_items)

    involved_services = [svc for svc, _ in booking_items]
    for svc, _ in service_items:
        if all(existing.id != svc.id for existing in involved_services):
            involved_services.append(svc)
    for bs in bundle_services:
        if all(existing.id != bs.id for existing in involved_services):
            involved_services.append(bs)
    if primary_service and all(existing.id != primary_service.id for existing in involved_services):
        involved_services.append(primary_service)

    return {
        "structured": True,
        "service": primary_service,
        "bundle": primary_bundle,
        "bundle_guests": bundle_guests,
        "bundle_items": bundle_items,
        "booking_items": booking_items,
        "service_items": service_items,
        "guests": total_guests,
        "involved_services": involved_services,
        "bundle_services": bundle_services,
    }


@visitor_bp.route("/passes", methods=["GET", "POST"])
@visitor_login_required
def pass_booking():
    user = _current_user()
    if not user:
        return _require_visitor_login()

    selected_zoo_id = _selected_zoo_id()
    zoo = db.session.get(Zoo, selected_zoo_id) if selected_zoo_id else None
    active_passes = (
        Service.query
        .filter_by(
            zoo_id=selected_zoo_id,
            catalog_type="pass",
            service_status="Active",
        )
        .order_by(Service.name.asc())
        .all()
        if selected_zoo_id else []
    )

    if request.method == "POST":
        if not zoo:
            flash("Select a zoo before booking passes.", "error")
            return redirect(url_for("visitor.pass_booking"))

        visit_date_raw = (request.form.get("visit_date") or "").strip()
        try:
            validate_booking_details(
                date_value=visit_date_raw,
                time_value="All Day",
                guests=1,
            )
        except BookingValidationError as exc:
            flash(str(exc), "error")
            return redirect(url_for("visitor.pass_booking"))

        quantities: dict[int, int] = {}
        for field_name in request.form.keys():
            if not field_name.startswith("pass_qty_"):
                continue
            pass_id_raw = field_name[len("pass_qty_"):]
            values = request.form.getlist(field_name)
            if not pass_id_raw.isdigit() or len(values) != 1:
                flash("Pass selection is invalid.", "error")
                return redirect(url_for("visitor.pass_booking"))
            quantity_raw = (values[0] or "").strip()
            if not quantity_raw.isdigit():
                flash("Pass quantities must be whole numbers of zero or more.", "error")
                return redirect(url_for("visitor.pass_booking"))
            quantity = int(quantity_raw)
            if quantity > 0:
                quantities[int(pass_id_raw)] = quantity

        if not quantities:
            flash("Choose at least one pass.", "error")
            return redirect(url_for("visitor.pass_booking"))

        selected_passes = (
            Service.query
            .filter(
                Service.id.in_(quantities.keys()),
                Service.zoo_id == selected_zoo_id,
                Service.catalog_type == "pass",
                Service.service_status == "Active",
            )
            .order_by(Service.id.asc())
            .all()
        )
        if len(selected_passes) != len(quantities):
            flash("One or more selected passes are no longer available for this zoo.", "error")
            return redirect(url_for("visitor.pass_booking"))

        total_guests = sum(quantities.values())
        try:
            validate_booking_details(
                date_value=visit_date_raw,
                time_value="All Day",
                guests=total_guests,
            )
            pass_snapshots = []
            total = Decimal("0.00")
            for pass_item in selected_passes:
                unit_price = Decimal(str(pass_item.price)).quantize(
                    Decimal("0.01"),
                    rounding=ROUND_HALF_UP,
                )
                if not unit_price.is_finite() or unit_price < 0:
                    raise ValueError("A selected pass has an invalid price.")
                quantity = quantities[pass_item.id]
                line_total = (unit_price * quantity).quantize(
                    Decimal("0.01"),
                    rounding=ROUND_HALF_UP,
                )
                total += line_total
                pass_snapshots.append({
                    "pass_id": pass_item.id,
                    "name": pass_item.name,
                    "quantity": quantity,
                    "unit_price": float(unit_price),
                    "line_total": float(line_total),
                })
            total_float = float(total)
            if not math.isfinite(total_float):
                raise ValueError("Pass total is too large to process.")
        except (BookingValidationError, InvalidOperation, ValueError) as exc:
            flash(str(exc), "error")
            return redirect(url_for("visitor.pass_booking"))

        display_name = " + ".join(
            f"{item['quantity']} × {item['name']}"
            for item in pass_snapshots
        )[:100]
        booking = Booking(
            id=_generate_booking_id(),
            user_id=(user.id if _booking_supports_user_id() else None),
            visitor_name=(user.full_name or user.email),
            service_id=None,
            zoo_id=selected_zoo_id,
            service_name=display_name,
            date=visit_date_raw,
            time="All Day",
            guests=total_guests,
            status="Pending",
            amount=total_float,
            pricing_breakdown={
                "passes": pass_snapshots,
                "subtotal": total_float,
                "total": total_float,
            },
            payment_status="unpaid",
        )
        db.session.add(booking)
        db.session.commit()

        flash("Pass booking submitted and is pending zoo confirmation.", "success")
        return redirect(url_for("visitor.my_reservations"))

    return render_template(
        "visitor/passes.html",
        zoo=zoo,
        passes=active_passes,
        selected_date=(request.args.get("date") or _site_today().isoformat()),
        today=_site_today().isoformat(),
    )


@visitor_bp.route("/bookings", methods=["GET", "POST"])
@visitor_login_required
def my_bookings():
    user = _current_user()
    if not user:
        return _require_visitor_login()

    if request.method == "POST":
        selected_zoo_id = _selected_zoo_id()
        booking_date = (request.form.get("date") or "").strip()
        time = (request.form.get("time") or "").strip()
        add_on_ids = {
            value for value in request.form.getlist("add_on_ids", type=int)
            if value
        }
        loyalty_points_raw = request.form.get("loyalty_points")
        try:
            loyalty_points = int(loyalty_points_raw or 0)
        except (TypeError, ValueError):
            flash("Redeemed points must be a whole number.", "error")
            return redirect(url_for("visitor.my_bookings"))
        if loyalty_points < 0 or loyalty_points % 100:
            flash("Redeemed points must be in steps of 100.", "error")
            return redirect(url_for("visitor.my_bookings"))

        try:
            parsed_sel = _parse_structured_booking_selection(request.form, selected_zoo_id)
        except PricingError as exc:
            flash(str(exc), "error")
            return redirect(url_for("visitor.my_bookings"))

        structured = parsed_sel["structured"]
        service = parsed_sel["service"]
        bundle = parsed_sel["bundle"]
        bundle_guests = parsed_sel["bundle_guests"]
        bundle_items = parsed_sel["bundle_items"]
        booking_items = parsed_sel["booking_items"]
        service_items = parsed_sel["service_items"]
        guests = parsed_sel["guests"]
        involved_services = parsed_sel["involved_services"]

        if not service:
            flash("Please select a booking or bundle to reserve.", "error")
            return redirect(url_for("visitor.my_bookings"))
        if service.service_status != "Active":
            flash("This service is not currently available for booking.", "error")
            return redirect(url_for("visitor.my_bookings"))

        target_zoo_id = service.zoo_id
        if not structured and bundle:
            if not bundle.is_active:
                flash("This booking bundle is not currently available.", "error")
                return redirect(url_for("visitor.my_bookings"))
            if bundle.zoo_id != target_zoo_id:
                flash("This booking bundle is not available for the selected park.", "error")
                return redirect(url_for("visitor.my_bookings"))
            if not bundle.applies_to_service(service.id):
                flash("This booking bundle does not include the selected experience.", "error")
                return redirect(url_for("visitor.my_bookings"))
            if not bundle.is_valid_today():
                flash("This booking bundle is outside its valid booking dates.", "error")
                return redirect(url_for("visitor.my_bookings"))

        if not structured:
            min_guests, max_guests = guest_limits(service=service, bundle=bundle)
            if guests < min_guests or guests > max_guests:
                flash(
                    f"Select between {min_guests} and {max_guests} guest(s) for this selection.",
                    "error",
                )
                return redirect(url_for("visitor.my_bookings"))
        elif bundle_items:
            for b_obj, b_qty in bundle_items:
                if not b_obj.is_active or b_obj.zoo_id != target_zoo_id or not b_obj.is_valid_today():
                    flash(f"'{b_obj.name}' is not available for the selected park or date.", "error")
                    return redirect(url_for("visitor.my_bookings"))
                min_bg = max(int(b_obj.min_guests or 1), 1)
                max_bg = max(int(b_obj.max_guests or 50), min_bg)
                if b_qty < min_bg or b_qty > max_bg:
                    flash(
                        f"Select between {min_bg} and {max_bg} guest(s) for {b_obj.name}.",
                        "error",
                    )
                    return redirect(url_for("visitor.my_bookings"))

        add_ons = Service.query.filter(
            Service.id.in_(add_on_ids),
            Service.zoo_id == target_zoo_id,
            Service.catalog_type != "pass",
        ).all() if add_on_ids else []
        if any(add_on.service_status != "Active" for add_on in add_ons):
            flash("Coming Soon services cannot be added to a booking.", "error")
            return redirect(url_for("visitor.my_bookings"))

        promotion_code = (request.form.get("promotion_code") or request.form.get("promotion_code_select") or "").strip().upper()
        promotion = (
            Promotion.query.filter_by(code=promotion_code, zoo_id=target_zoo_id).first()
            if promotion_code else None
        )
        promo_bundles = (
            [b for b, _ in bundle_items]
            if structured and bundle_items
            else ([bundle] if bundle else [])
        )
        promo_services = (involved_services or [service]) + list(add_ons or [])
        ok_promo, promo_err = validate_promotion_for_selection(
            promotion,
            bundles=promo_bundles,
            services=promo_services,
        )
        if not ok_promo:
            flash(promo_err or "This promotion cannot be applied to the selected items.", "error")
            return redirect(url_for("visitor.my_bookings"))
        if bundle_items:
            for b_obj, _ in bundle_items:
                if b_obj.zoo_id != target_zoo_id or any(
                    bundled_service.service_status != "Active"
                    for bundled_service in Service.query.filter(
                        Service.id.in_(b_obj.get_service_id_list())
                    ).all()
                ):
                    flash(f"'{b_obj.name}' is not currently available for booking.", "error")
                    return redirect(url_for("visitor.my_bookings"))
        elif bundle and (
            bundle.zoo_id != target_zoo_id
            or any(
                bundled_service.service_status != "Active"
                for bundled_service in Service.query.filter(
                    Service.id.in_(bundle.get_service_id_list())
                ).all()
            )
        ):
            flash("This bundle is not currently available for booking.", "error")
            return redirect(url_for("visitor.my_bookings"))

        if selected_zoo_id and int(getattr(service, "zoo_id", 0) or 0) != selected_zoo_id:
            flash("Selected service is not available for your chosen zoo.", "error")
            return redirect(url_for("visitor.my_bookings"))
        if not booking_date:
            flash("Please choose a date.", "error")
            return redirect(url_for("visitor.my_bookings"))
        if not time:
            time = (service.opening_time or "09:00 AM").strip()
        if guests < 1:
            guests = 1
        try:
            account = None
            if loyalty_points:
                account = (
                    LoyaltyAccount.query.filter_by(user_id=user.id)
                    .with_for_update()
                    .first()
                )
                if not account or loyalty_points > account.balance:
                    flash("You do not have enough Wild Points for this booking.", "error")
                    return redirect(url_for("visitor.my_bookings"))
                points_discount(loyalty_points)
            validate_booking_details(date_value=booking_date, time_value=time, guests=guests)
            reserve_booking_capacity(
                service=service,
                booking_date=date.fromisoformat(booking_date),
                booking_time=time,
                guests=guests,
            )
        except BookingValidationError as exc:
            flash(str(exc), "error")
            return redirect(url_for("visitor.my_bookings"))

        try:
            guest_opts = extract_guest_options(request.form, guests, allow_custom_pwd_rate=False)
            price = calculate_booking_price(
                service=service,
                guests=guests,
                bundle=bundle,
                bundle_guests=(bundle_guests if structured else None),
                bundle_items=(bundle_items if structured else None),
                booking_items=(booking_items if structured else None),
                service_items=(service_items if structured else None),
                promotion=promotion,
                add_ons=add_ons,
                loyalty_points=loyalty_points,
                user=user,
                visit_date=date.fromisoformat(booking_date),
                pwd_senior_count=guest_opts["pwd_senior_count"],
                pwd_senior_rate=guest_opts["pwd_senior_rate"],
                pwd_senior_id=guest_opts["pwd_senior_id"],
                kid_profiles=guest_opts["kid_profiles"],
            )
        except (PricingError, ValueError) as exc:
            flash(str(exc), "error")
            return redirect(url_for("visitor.my_bookings"))

        if structured:
            parts: list[str] = []
            for b_obj, b_qty in (bundle_items or []):
                parts.append(f"{b_obj.name} ({b_qty})")
            for item_svc, item_qty in (booking_items or []):
                parts.append(f"{item_qty}x {item_svc.name}")
            for svc_item, svc_qty in (service_items or []):
                parts.append(f"{svc_qty}x {svc_item.name}")
            display_service_name = (" + ".join(parts) if parts else service.name)[:100]
        else:
            display_service_name = service.name[:100]

        payment_method = (request.form.get("payment_method") or "").strip().lower()
        if payment_method == "cash":
            payment_method = "cash_on_arrival"
        valid_methods = set(get_payment_methods(target_zoo_id))
        if payment_method not in valid_methods:
            payment_method = ""
        if payment_method:
            session["preferred_payment_method"] = payment_method

        pricing_breakdown = price.as_dict()
        if payment_method:
            pricing_breakdown["payment_method"] = payment_method

        booking = Booking(
            id=_generate_booking_id(),
            user_id=(user.id if _booking_supports_user_id() else None),
            visitor_name=(user.full_name or user.email),
            service_id=service.id,
            zoo_id=service.zoo_id,
            service_name=display_service_name,
            date=booking_date,
            time=time,
            guests=guests,
            status="Pay At Zoo" if payment_method == "cash_on_arrival" else "Pending",
            bundle_id=bundle.id if bundle else None,
            amount=price.total,
            pricing_breakdown=pricing_breakdown,
            payment_status="unpaid",
        )
        booking.pricing_breakdown["promotion_code"] = promotion.code if promotion else None
        booking.pricing_breakdown["add_on_ids"] = sorted(add_on_ids)
        booking.pricing_breakdown["loyalty_points"] = loyalty_points
        booking.pricing_breakdown["points_discount"] = price.loyalty_discount
        db.session.add(booking)
        if loyalty_points:
            record_transaction(
                user=user,
                points=-loyalty_points,
                transaction_type="redeem",
                description=f"Points redeemed for booking {booking.id}",
                booking_id=booking.id,
            )
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
            flash("Unable to save the booking. Your Wild Points were not changed.", "error")
            return redirect(url_for("visitor.my_bookings"))

        try:
            from services.zoo_notifications import notify_zoo_team
            notify_zoo_team(
                zoo_id=booking.zoo_id,
                notification_type="new_booking",
                message=f"New booking #{booking.id} placed by {booking.visitor_name} for {booking.service_name} on {booking.date} at {booking.time} ({booking.guests} guest{'s' if booking.guests > 1 else ''}).",
                booking_id=booking.id,
                dedupe_prefix=f"zoo-new-booking:{booking.id}",
            )
        except Exception:
            pass

        flash("Booking created successfully! Complete payment below.", "success")
        return redirect(url_for("visitor.checkout", booking_id=booking.id))

    selected_zoo_id = _selected_zoo_id()
    bookings_page = max(request.args.get("page", 1, type=int) or 1, 1)
    bookings_page_size = 20
    booking_query = Booking.query.filter(_booking_owner_filter(user))
    if selected_zoo_id:
        booking_query = booking_query.filter(Booking.zoo_id == selected_zoo_id)

    total_bookings = booking_query.count()
    paid_spent_query = booking_query.filter(
        func.lower(Booking.payment_status) == "paid",
        func.lower(Booking.status) != "cancelled",
    )
    total_spent = paid_spent_query.with_entities(
        func.coalesce(func.sum(Booking.amount), 0)
    ).scalar() or 0
    status_rows = booking_query.with_entities(
        Booking.status, func.count(Booking.id)
    ).group_by(Booking.status).all()
    status_counts: dict[str, int] = {"Confirmed": 0, "Pending": 0, "Cancelled": 0, "Other": 0}
    for status, count in status_rows:
        key = (status or "Other").title()
        if key not in status_counts:
            key = "Other"
        status_counts[key] += int(count)

    total_pages = max(1, math.ceil(total_bookings / bookings_page_size))
    bookings_page = min(bookings_page, total_pages)
    bookings = (
        booking_query.options(joinedload(Booking.zoo), joinedload(Booking.service))
        .order_by(Booking.created_at.desc())
        .offset((bookings_page - 1) * bookings_page_size)
        .limit(bookings_page_size)
        .all()
    )
    booking_ids = [booking.id for booking in bookings]
    booking_point_transactions = (
        LoyaltyTransaction.query.filter(
            LoyaltyTransaction.account_id == (loyalty_account.id if (loyalty_account := LoyaltyAccount.query.filter_by(user_id=user.id).first()) else -1),
            LoyaltyTransaction.booking_id.in_(booking_ids),
        ).all()
        if booking_ids else []
    )
    point_transactions_by_booking: dict[str, list[LoyaltyTransaction]] = {}
    for transaction in booking_point_transactions:
        point_transactions_by_booking.setdefault(transaction.booking_id, []).append(transaction)
    for booking in bookings:
        transactions = point_transactions_by_booking.get(booking.id, [])
        booking._points_earned = sum(
            int(transaction.points) for transaction in transactions
            if transaction.transaction_type == "earn" and transaction.points > 0
        )
        booking._points_redeemed = sum(
            abs(int(transaction.points)) for transaction in transactions
            if transaction.transaction_type == "redeem" and transaction.points < 0
        )
        booking._points_discount = float(
            (booking.pricing_breakdown or {}).get("points_discount") or 0
        )
    notification_bookings = booking_query.all()
    services = _maybe_filter_by_selected_zoo(
        Service.query.filter(
            Service.service_status == "Active",
            Service.catalog_type != "pass",
        ),
        Service,
    ).order_by(Service.name.asc()).all()
    catalog_services = _maybe_filter_by_selected_zoo(
        Service.query.filter(
            Service.service_status.in_(("Active", "Coming Soon")),
            Service.catalog_type != "pass",
        ),
        Service,
    ).order_by(Service.id.asc()).all()
    bundles = [
        b for b in _maybe_filter_by_selected_zoo(BookingBundle.query, BookingBundle)
        .filter_by(is_active=True).order_by(BookingBundle.name.asc()).all()
        if b.is_valid_today()
        and all(
            service.service_status == "Active"
            for service in Service.query.filter(Service.id.in_(b.get_service_id_list())).all()
        )
    ]
    promotions = _maybe_filter_by_selected_zoo(Promotion.query, Promotion).order_by(Promotion.name.asc()).all()
    events = _maybe_filter_by_selected_zoo(Event.query, Event).order_by(Event.name.asc()).all()
    add_on_services = services
    availability_settings = get_availability_settings(selected_zoo_id) if selected_zoo_id else {}
    weekday_names = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
    availability_closure_days = [
        weekday_names[int(day)]
        for day in availability_settings.get("closure_days", [])
        if str(day).isdigit() and 0 <= int(day) <= 6
    ]
    availability_service = services[0] if services else None

    points = _get_visitor_total_points(user)
    loyalty_account = LoyaltyAccount.query.filter_by(user_id=user.id).first()
    booking_loyalty_transactions = (
        LoyaltyTransaction.query.filter(
            LoyaltyTransaction.account_id == (loyalty_account.id if loyalty_account else -1),
            LoyaltyTransaction.booking_id.isnot(None),
        ).all()
        if loyalty_account else []
    )
    booking_points_earned = sum(
        int(transaction.points) for transaction in booking_loyalty_transactions
        if transaction.transaction_type == "earn" and transaction.points > 0
    )
    booking_points_redeemed = sum(
        abs(int(transaction.points)) for transaction in booking_loyalty_transactions
        if transaction.transaction_type == "redeem" and transaction.points < 0
    )
    all_booking_breakdowns = (
        Booking.query.filter_by(user_id=user.id)
        .with_entities(Booking.pricing_breakdown)
        .all()
    )
    booking_points_discount = sum(
        float((breakdown or {}).get("points_discount") or 0)
        for (breakdown,) in all_booking_breakdowns
    )
    loyalty_transactions = (
        LoyaltyTransaction.query.filter_by(account_id=loyalty_account.id)
        .order_by(LoyaltyTransaction.created_at.desc())
        .limit(20).all()
        if loyalty_account else []
    )
    ensure_visitor_notifications(user.id, notification_bookings)
    visitor_notifications = Notification.query.filter_by(user_id=user.id).order_by(Notification.created_at.desc()).limit(10).all()
    visitor_unread_count = Notification.query.filter_by(user_id=user.id, read_at=None).count()
    next_booking = (
        booking_query.filter(db.func.lower(Booking.status) == "confirmed")
        .filter(Booking.date >= date.today().isoformat())
        .options(joinedload(Booking.zoo), joinedload(Booking.service))
        .order_by(Booking.date.asc(), Booking.time.asc(), Booking.created_at.desc())
        .first()
    )
    next_ticket = (
        BookingTicket.query.filter_by(booking_id=next_booking.id).first()
        if next_booking else None
    )
    next_ticket_qr = (
        qr_data_uri(next_ticket.token_payload)
        if next_ticket and next_ticket.token_payload else None
    )

    # URL parameters for pre-selection
    selected_service_id = request.args.get("service_id", type=int)
    selected_bundle_id = request.args.get("bundle_id", type=int)
    selected_promo_code = (request.args.get("promo") or request.args.get("code") or request.args.get("promotion_code") or "").strip().upper()
    selected_promotion = next(
        (promotion for promotion in promotions if promotion.code == selected_promo_code),
        None,
    )
    if selected_promotion:
        if selected_promotion.has_booking_or_service_target:
            if selected_promotion.bundle_id and not selected_bundle_id:
                selected_bundle_id = selected_promotion.bundle_id
            raw_bt = selected_promotion.booking_target_value
            if raw_bt.startswith("booking_svc:") and not selected_service_id:
                sid_part = raw_bt.split(":", 1)[1].strip()
                if sid_part.isdigit():
                    selected_service_id = int(sid_part)
            if selected_promotion.service_id and not selected_service_id:
                selected_service_id = selected_promotion.service_id
        elif selected_promotion.promo_type and selected_promotion.promo_type != "Valid For All":
            services = [
                service for service in services
                if service.category == selected_promotion.promo_type
            ]
            add_on_services = services
            availability_service = services[0] if services else None
    selected_event_id = request.args.get("event_id", type=int)
    selected_event_name = (request.args.get("event") or request.args.get("event_name") or "").strip()
    selected_event_time = (request.args.get("event_time") or request.args.get("time") or "").strip()
    selected_date = (request.args.get("date") or "").strip()

    if selected_event_id:
        ev_obj = db.session.get(Event, selected_event_id)
        if ev_obj:
            if not selected_event_name:
                selected_event_name = ev_obj.name
            if not selected_event_time and ev_obj.time:
                selected_event_time = ev_obj.time

    if selected_event_time and not selected_date:
        import re
        m = re.search(r"(\d{4}-\d{2}-\d{2})", selected_event_time)
        if m:
            selected_date = m.group(1)
            selected_event_time = selected_event_time.replace(m.group(1), "").strip()

    if (selected_event_name or selected_event_id) and not selected_service_id and services:
        ev_words = [w.lower() for w in (selected_event_name or "").split() if len(w) > 3]
        for s in services:
            s_name = s.name.lower()
            if any(w in s_name for w in ev_words):
                selected_service_id = s.id
                break
        if not selected_service_id and services:
            selected_service_id = services[0].id

    booking_services = [s for s in services if _is_booking_pass_service(s)]
    booking_service_ids = {s.id for s in booking_services}
    service_tab_items = [s for s in services if s.id not in booking_service_ids]
    raw_tab = (request.args.get("tab") or "").strip().lower()
    if raw_tab in {"bundle", "bookings", "services"}:
        active_select_tab = raw_tab
    elif selected_bundle_id:
        active_select_tab = "bundle"
    elif selected_service_id:
        active_select_tab = "bookings" if selected_service_id in booking_service_ids else "services"
    elif bundles:
        active_select_tab = "bundle"
    elif booking_services:
        active_select_tab = "bookings"
    elif service_tab_items:
        active_select_tab = "services"
    else:
        active_select_tab = "bookings"

    opening_disp, closing_disp, _ = get_zoo_visiting_hours(selected_zoo_id, [availability_service] if availability_service else services)
    bundle_excluded_service_ids = {
        bundle.id: sorted(bundle.included_service_choice_ids(services))
        for bundle in bundles
    }
    return render_template(
        "visitor/bookings.html",
        services=services,
        booking_services=booking_services,
        booking_service_ids=sorted(booking_service_ids),
        service_tab_items=service_tab_items,
        active_select_tab=active_select_tab,
        catalog_services=catalog_services,
        total_bookings=total_bookings,
        total_spent=total_spent,
        points=points,
        status_counts=status_counts,
        bundles=bundles,
        bundle_excluded_service_ids=bundle_excluded_service_ids,
        promotions=promotions,
        events=events,
        add_on_services=add_on_services,
        loyalty_balance=int(loyalty_account.balance if loyalty_account else 0),
        booking_points_earned=booking_points_earned,
        booking_points_redeemed=booking_points_redeemed,
        booking_points_discount=booking_points_discount,
        supported_methods=get_payment_methods(selected_zoo_id) if selected_zoo_id else ["card", "gcash", "maya", "cash_on_arrival"],
        availability_opening_time=opening_disp,
        availability_closing_time=closing_disp,
        availability_closure_days=availability_closure_days,
        selected_service_id=selected_service_id,
        selected_bundle_id=selected_bundle_id,
        selected_promo_code=selected_promo_code,
        selected_event_name=selected_event_name,
        selected_event_time=selected_event_time,
        selected_date=selected_date,
        service_categories=SERVICE_CATEGORIES,
        booking_categories=BOOKING_VENUE_CATEGORIES,
    )


@visitor_bp.get("/my-bookings")
@visitor_login_required
def my_reservations():
    user = _current_user()
    if not user:
        return _require_visitor_login()

    selected_zoo_id = _selected_zoo_id()
    bookings_page = max(request.args.get("page", 1, type=int) or 1, 1)
    bookings_page_size = 20
    booking_query = Booking.query.filter(_booking_owner_filter(user))
    if selected_zoo_id:
        booking_query = booking_query.filter(Booking.zoo_id == selected_zoo_id)

    total_bookings = booking_query.count()
    paid_spent_query = booking_query.filter(
        func.lower(Booking.payment_status) == "paid",
        func.lower(Booking.status) != "cancelled",
    )
    total_spent = paid_spent_query.with_entities(
        func.coalesce(func.sum(Booking.amount), 0)
    ).scalar() or 0
    status_rows = booking_query.with_entities(
        Booking.status, func.count(Booking.id)
    ).group_by(Booking.status).all()
    status_counts: dict[str, int] = {"Confirmed": 0, "Pending": 0, "Cancelled": 0, "Other": 0}
    for status, count in status_rows:
        key = (status or "Other").title()
        if key not in status_counts:
            key = "Other"
        status_counts[key] += int(count)

    total_pages = max(1, math.ceil(total_bookings / bookings_page_size))
    bookings_page = min(bookings_page, total_pages)
    bookings = (
        booking_query.options(joinedload(Booking.zoo), joinedload(Booking.service))
        .order_by(Booking.created_at.desc())
        .offset((bookings_page - 1) * bookings_page_size)
        .limit(bookings_page_size)
        .all()
    )

    loyalty_account = LoyaltyAccount.query.filter_by(user_id=user.id).first()
    booking_ids = [booking.id for booking in bookings]
    booking_point_transactions = (
        LoyaltyTransaction.query.filter(
            LoyaltyTransaction.account_id == (loyalty_account.id if loyalty_account else -1),
            LoyaltyTransaction.booking_id.in_(booking_ids),
        ).all()
        if booking_ids and loyalty_account else []
    )
    point_transactions_by_booking: dict[str, list[LoyaltyTransaction]] = {}
    for transaction in booking_point_transactions:
        point_transactions_by_booking.setdefault(transaction.booking_id, []).append(transaction)
    for booking in bookings:
        transactions = point_transactions_by_booking.get(booking.id, [])
        booking._points_earned = sum(
            int(transaction.points) for transaction in transactions
            if transaction.transaction_type == "earn" and transaction.points > 0
        )
        booking._points_redeemed = sum(
            abs(int(transaction.points)) for transaction in transactions
            if transaction.transaction_type == "redeem" and transaction.points < 0
        )
        booking._points_discount = float(
            (booking.pricing_breakdown or {}).get("points_discount") or 0
        )

    next_booking = (
        booking_query.filter(db.func.lower(Booking.status) == "confirmed")
        .filter(Booking.date >= date.today().isoformat())
        .options(joinedload(Booking.zoo), joinedload(Booking.service))
        .order_by(Booking.date.asc(), Booking.time.asc(), Booking.created_at.desc())
        .first()
    )
    next_ticket = (
        BookingTicket.query.filter_by(booking_id=next_booking.id).first()
        if next_booking else None
    )
    next_ticket_qr = (
        qr_data_uri(next_ticket.token_payload)
        if next_ticket and next_ticket.token_payload else None
    )

    points = _get_visitor_total_points(user)
    notification_bookings = booking_query.all()
    ensure_visitor_notifications(user.id, notification_bookings)
    visitor_notifications = Notification.query.filter_by(user_id=user.id).order_by(Notification.created_at.desc()).limit(10).all()
    visitor_unread_count = Notification.query.filter_by(user_id=user.id, read_at=None).count()

    return render_template(
        "visitor/my_bookings.html",
        bookings=bookings,
        next_booking=next_booking,
        next_ticket_qr=next_ticket_qr,
        total_bookings=total_bookings,
        total_spent=total_spent,
        points=points,
        status_counts=status_counts,
        bookings_page=bookings_page,
        total_pages=total_pages,
        visitor_notifications=visitor_notifications,
        visitor_unread_count=visitor_unread_count,
    )


@visitor_bp.get("/api/booking-quote")
@visitor_login_required
def booking_quote():
    user = _current_user()
    selected_zoo_id = _selected_zoo_id()
    try:
        parsed_sel = _parse_structured_booking_selection(request.args, selected_zoo_id)
    except PricingError as exc:
        return jsonify({"success": False, "error": str(exc)}), 422

    structured = parsed_sel["structured"]
    service = parsed_sel["service"]
    bundle = parsed_sel["bundle"]
    bundle_guests = parsed_sel["bundle_guests"]
    bundle_items = parsed_sel["bundle_items"]
    booking_items = parsed_sel["booking_items"]
    service_items = parsed_sel["service_items"]
    guests = parsed_sel["guests"]
    involved_services = parsed_sel["involved_services"]

    if (
        not service
        or service.service_status != "Active"
        or (selected_zoo_id and service.zoo_id != selected_zoo_id)
    ):
        return jsonify({"success": False, "error": "Selected service was not found."}), 404
    if not structured and bundle and (
        not bundle.is_active
        or bundle.zoo_id != service.zoo_id
        or not bundle.applies_to_service(service.id)
        or not bundle.is_valid_today()
    ):
        return jsonify({
            "success": False,
            "error": "The selected bundle is not available for this experience.",
        }), 422
    if structured and bundle_items:
        for b_obj, _ in bundle_items:
            if not b_obj.is_active or b_obj.zoo_id != service.zoo_id or not b_obj.is_valid_today():
                return jsonify({
                    "success": False,
                    "error": f"'{b_obj.name}' is not available for this experience.",
                }), 422
    add_on_ids = [value for value in request.args.getlist("add_on_ids", type=int) if value]
    add_ons = Service.query.filter(
        Service.id.in_(add_on_ids),
        Service.zoo_id == service.zoo_id,
        Service.catalog_type != "pass",
    ).all() if add_on_ids else []
    promotion_code = (request.args.get("promotion_code") or "").strip().upper()
    promotion = (
        Promotion.query.filter_by(code=promotion_code, zoo_id=service.zoo_id).first()
        if promotion_code else None
    )
    promo_bundles = (
        [b for b, _ in bundle_items]
        if structured and bundle_items
        else ([bundle] if bundle else [])
    )
    promo_services = (involved_services or [service]) + list(add_ons or [])
    ok_promo, promo_err = validate_promotion_for_selection(
        promotion,
        bundles=promo_bundles,
        services=promo_services,
    )
    if not ok_promo:
        return jsonify({
            "success": False,
            "error": promo_err or "This promotion cannot be applied to the selected items.",
        }), 422
    try:
        raw_date = (request.args.get("date") or "").strip()
        visit_date = date.fromisoformat(raw_date) if raw_date else None
        guest_opts = extract_guest_options(request.args, guests, allow_custom_pwd_rate=False)
        quote = calculate_booking_price(
            service=service,
            guests=guests,
            bundle=bundle,
            bundle_guests=(bundle_guests if structured else None),
            bundle_items=(bundle_items if structured else None),
            booking_items=(booking_items if structured else None),
            service_items=(service_items if structured else None),
            promotion=promotion,
            add_ons=add_ons,
            loyalty_points=max(request.args.get("loyalty_points", type=int) or 0, 0),
            user=user,
            visit_date=visit_date,
            pwd_senior_count=guest_opts["pwd_senior_count"],
            pwd_senior_rate=guest_opts["pwd_senior_rate"],
            pwd_senior_id=guest_opts["pwd_senior_id"],
            kid_profiles=guest_opts["kid_profiles"],
        )
    except (PricingError, ValueError) as exc:
        return jsonify({"success": False, "error": str(exc)}), 422
    return jsonify({"success": True, "quote": quote.as_dict()})


@visitor_bp.post("/notifications/<int:notification_id>/read")
@visitor_login_required
def mark_notification_read(notification_id: int):
    user = _current_user()
    if not user:
        return jsonify({"success": False}), 401

    notification = Notification.query.filter_by(id=notification_id, user_id=user.id).first()
    if not notification:
        return jsonify({"success": False}), 404

    if notification.read_at is None:
        notification.read_at = datetime.utcnow()
        db.session.commit()
    unread_count = Notification.query.filter_by(user_id=user.id, read_at=None).count()
    return jsonify({"success": True, "unread_count": unread_count})


@visitor_bp.post("/notifications/read-all")
@visitor_login_required
def mark_all_notifications_read():
    user = _current_user()
    if not user:
        return jsonify({"success": False}), 401
    Notification.query.filter_by(user_id=user.id, read_at=None).update({"read_at": datetime.utcnow()})
    db.session.commit()
    return jsonify({"success": True, "unread_count": 0})


def _normalize_booking_date(date_val: str | None) -> str | None:
    if not date_val:
        return None
    s = str(date_val).strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", s):
        return s
    for fmt in ["%B %d, %Y", "%b %d, %Y", "%Y/%m/%d", "%d/%m/%Y", "%m/%d/%Y"]:
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return None


@visitor_bp.get("/api/availability")
@visitor_login_required
def visitor_availability():
    """Returns calendar availability and time slots for a given month and service.

    Combines real bookings from the database with standard park operating schedules
    and capacity rules.
    """
    user = _current_user()
    if not user:
        return jsonify({"success": False, "error": "Not authenticated"}), 401

    service_id = request.args.get("service_id", type=int)
    month_arg = (request.args.get("month") or "").strip()

    now = datetime.now()
    year = now.year
    month = now.month

    if month_arg:
        try:
            parts = month_arg.split("-")
            if len(parts) == 2:
                parsed_y = int(parts[0])
                parsed_m = int(parts[1])
                if 2020 <= parsed_y <= 2040 and 1 <= parsed_m <= 12:
                    year = parsed_y
                    month = parsed_m
        except Exception:
            pass

    service = db.session.get(Service, service_id) if service_id else None
    if service and service.catalog_type == "pass":
        return jsonify({
            "success": False,
            "error": "Zoo passes do not use availability time slots.",
        }), 422
    selected_zoo_id = _selected_zoo_id()
    target_zoo_id = (service.zoo_id if service and service.zoo_id else selected_zoo_id)
    availability_settings = get_availability_settings(target_zoo_id) if target_zoo_id else {
        "closure_days": [0],
        "max_advance_days": 90,
    }
    reference_service = service or (
        Service.query
        .filter(Service.zoo_id == target_zoo_id, Service.catalog_type != "pass")
        .order_by(Service.id.asc())
        .first()
        if target_zoo_id else None
    )
    operating_hours = (
        f"{reference_service.opening_time} - {reference_service.closing_time}"
        if reference_service and reference_service.opening_time and reference_service.closing_time
        else "09:00 AM - 05:00 PM"
    )

    # Determine schedule & slot capacity dynamically from Service model
    slots = []
    active_service = service or reference_service
    slot_capacity = (
        (active_service.slot_capacity if active_service and active_service.slot_capacity else None)
        or (active_service.daily_capacity if active_service and active_service.daily_capacity else None)
        or 50
    )

    if active_service and active_service.opening_time and active_service.closing_time:
        try:
            from datetime import datetime as _dt, timedelta as _td
            start_t = _dt.strptime(active_service.opening_time.strip(), "%H:%M")
            end_t = _dt.strptime(active_service.closing_time.strip(), "%H:%M")
            dur = max(30, int(active_service.slot_duration_minutes or 60))
            curr = start_t
            while curr < end_t:
                slots.append(curr.strftime("%I:%M %p"))
                curr += _td(minutes=dur)
        except Exception:
            pass

    if not slots:
        if active_service and any(k in (active_service.name or "").lower() for k in ["tour", "feeding", "vip", "encounter"]):
            slots = ["10:00 AM", "02:00 PM"]
        else:
            slots = ["09:00 AM", "10:00 AM", "11:00 AM", "01:00 PM", "02:00 PM", "03:00 PM", "04:00 PM"]

    day_capacity = (
        (service.daily_capacity if service and service.daily_capacity else None)
        or (reference_service.daily_capacity if reference_service and reference_service.daily_capacity else None)
        or (slot_capacity * len(slots))
    )
    limited_threshold = 0.20

    # Query active bookings for this month, service, and zoo from the database.
    month_prefix = f"{year:04d}-{month:02d}"
    booking_query = Booking.query.filter(
        Booking.status.in_(["Confirmed", "Pending", "confirmed", "pending"]),
        Booking.date.like(f"{month_prefix}-%"),
    )
    if service_id:
        booking_query = booking_query.filter(Booking.service_id == service_id)
    elif target_zoo_id:
        booking_query = booking_query.filter(Booking.zoo_id == target_zoo_id)

    all_candidate_bookings = booking_query.all()

    booked_by_date: dict[str, int] = {}
    booked_by_slot: dict[tuple[str, str], int] = {}

    for b in all_candidate_bookings:
        raw_d = str(b.date or "").strip()
        parsed_d = _normalize_booking_date(raw_d)
        if not parsed_d:
            continue
        t_str = str(b.time or "").strip().lower()
        pax = int(b.guests or 1)
        booked_by_date[parsed_d] = booked_by_date.get(parsed_d, 0) + pax
        booked_by_slot[(parsed_d, t_str)] = booked_by_slot.get((parsed_d, t_str), 0) + pax

    _, num_days = calendar.monthrange(year, month)
    today = _site_today()
    closure_days = {
        int(day) for day in availability_settings.get("closure_days", [0])
        if str(day).isdigit() and 0 <= int(day) <= 6
    }
    max_advance_days = max(1, int(availability_settings.get("max_advance_days", 90)))
    max_advance_date = today + timedelta(days=max_advance_days)

    days: dict[str, dict] = {}
    for d in range(1, num_days + 1):
        day_date = date(year, month, d)
        date_key = day_date.strftime("%Y-%m-%d")
        weekday = day_date.weekday()  # 0 = Monday
        is_maintenance_day = weekday in closure_days
        is_today = (day_date == today)

        if day_date < today:
            days[date_key] = {
                "date": date_key,
                "day": d,
                "weekday": weekday,
                "status": "past",
                "status_label": "Past Date",
                "hours": operating_hours,
                "is_selectable": False,
                "is_today": False,
                "total_capacity": day_capacity,
                "remaining_capacity": 0,
                "slots": [],
            }
        elif is_maintenance_day:
            days[date_key] = {
                "date": date_key,
                "day": d,
                "weekday": weekday,
                "status": "closed",
                "status_label": "Closed",
                "reason": "Weekly Habitat Maintenance & Animal Rest",
                "hours": "Closed",
                "is_selectable": False,
                "is_today": is_today,
                "total_capacity": 0,
                "remaining_capacity": 0,
                "slots": [],
            }
        elif day_date > max_advance_date:
            days[date_key] = {
                "date": date_key,
                "day": d,
                "weekday": weekday,
                "status": "unavailable",
                "status_label": "Beyond Booking Window",
                "hours": operating_hours,
                "is_selectable": False,
                "is_today": False,
                "total_capacity": day_capacity,
                "remaining_capacity": 0,
                "slots": [],
            }
        else:
            day_slots = []
            day_booked = booked_by_date.get(date_key, 0)
            day_remaining = max(0, day_capacity - day_booked)

            for s_time in slots:
                s_key = s_time.strip().lower()
                slot_booked = booked_by_slot.get((date_key, s_key), 0)
                # Also check normalized version without spaces
                for (b_d, b_t), b_pax in booked_by_slot.items():
                    if b_d == date_key and b_t.replace(" ", "") == s_key.replace(" ", ""):
                        if (date_key, s_key) not in booked_by_slot:
                            slot_booked += b_pax

                slot_rem = max(0, slot_capacity - slot_booked)
                slot_status = "full" if slot_rem <= 0 else ("limited" if slot_rem <= max(1, int(slot_capacity * 0.25)) else "available")
                day_slots.append({
                    "time": s_time,
                    "capacity": slot_capacity,
                    "booked": slot_booked,
                    "remaining": slot_rem,
                    "status": slot_status,
                    "is_available": (slot_rem > 0),
                })

            if day_remaining <= 0 or all(not s["is_available"] for s in day_slots):
                status = "fully_booked"
                status_label = "Fully Booked"
                is_selectable = False
            elif day_remaining < day_capacity * limited_threshold:
                status = "limited"
                status_label = "Limited Slots"
                is_selectable = True
            else:
                status = "open"
                status_label = "Good Availability"
                is_selectable = True

            days[date_key] = {
                "date": date_key,
                "day": d,
                "weekday": weekday,
                "status": status,
                "status_label": status_label,
                "hours": operating_hours,
                "is_selectable": is_selectable,
                "is_today": is_today,
                "total_capacity": day_capacity,
                "booked_capacity": day_booked,
                "remaining_capacity": day_remaining,
                "slots": day_slots,
            }

    return jsonify({
        "success": True,
        "month": f"{year:04d}-{month:02d}",
        "year": year,
        "month_number": month,
        "month_name": calendar.month_name[month],
        "operating_hours": operating_hours,
        "limited_threshold": limited_threshold,
        "service": {
            "id": service.id,
            "name": service.name,
            "price": service.price,
        } if service else None,
        "days": days,
        "data_source_note": "Capacity computed from active database bookings for the selected service and zoo.",
    })

@visitor_bp.post("/bookings/<booking_id>/cancel")
@visitor_login_required
def cancel_booking(booking_id: str):
    user = _current_user()
    if not user:
        return _require_visitor_login()

    booking_query = Booking.query.filter(_booking_owner_filter_by_id(user, booking_id))
    selected_zoo_id = _selected_zoo_id()
    if selected_zoo_id:
        booking_query = booking_query.filter(Booking.zoo_id == selected_zoo_id)
    booking = booking_query.first()
    if not booking:
        abort(404)

    if (booking.status or "").lower() == "cancelled":
        flash("That booking is already cancelled.", "error")
        return redirect(url_for("visitor.my_reservations"))

    eligible_for_refund = cancel_visitor_booking(booking=booking, user=user)
    db.session.commit()
    flash(
        "Booking cancelled. Refund pending." if eligible_for_refund
        else "Booking cancelled. No refund applies inside the cancellation window.",
        "success",
    )
    return redirect(url_for("visitor.my_reservations"))


@visitor_bp.post("/bookings/<booking_id>/reschedule")
@visitor_login_required
def reschedule_booking(booking_id: str):
    user = _current_user()
    if not user:
        return _require_visitor_login()

    booking_query = Booking.query.filter(_booking_owner_filter_by_id(user, booking_id))
    selected_zoo_id = _selected_zoo_id()
    if selected_zoo_id:
        booking_query = booking_query.filter(Booking.zoo_id == selected_zoo_id)
    booking = booking_query.first()
    if not booking:
        abort(404)

    if (booking.status or "").lower() == "cancelled":
        flash("Cancelled bookings can’t be rescheduled.", "error")
        return redirect(url_for("visitor.my_reservations"))

    date = (request.form.get("date") or "").strip()
    time = (request.form.get("time") or "").strip()
    guests = request.form.get("guests", type=int) or 1

    if not date:
        flash("Please choose a date.", "error")
        return redirect(url_for("visitor.my_reservations"))
    if not time:
        flash("Please choose a time.", "error")
        return redirect(url_for("visitor.my_reservations"))
    if guests < 1:
        guests = 1
    try:
        validate_booking_details(date_value=date, time_value=time, guests=guests)
    except BookingValidationError as exc:
        flash(str(exc), "error")
        return redirect(url_for("visitor.my_reservations"))

    service = db.session.get(Service, booking.service_id) if booking.service_id else None
    if service:
        bundle = db.session.get(BookingBundle, booking.bundle_id) if booking.bundle_id else None
        min_guests, max_guests = guest_limits(service=service, bundle=bundle)
        if guests < min_guests or guests > max_guests:
            flash(f"Select between {min_guests} and {max_guests} guest(s) for this selection.", "error")
            return redirect(url_for("visitor.my_reservations"))
    booking.date = date
    booking.time = time
    booking.guests = guests
    if service:
        booking.amount = float(service.price or 0)
    # Reschedule implies reconfirmation
    booking.status = "Pending"
    db.session.commit()
    flash("Booking updated.", "success")
    return redirect(url_for("visitor.my_reservations"))

@visitor_bp.get("/events")
def events():
    # If a Visitor is logged in, require Zoo selection so the page matches
    # the admin module's zoo-scoped view.
    if session.get("user_id") and session.get("role") == "visitor" and not session.get("selected_zoo_id"):
        next_url = request.full_path
        if next_url.endswith("?"):
            next_url = next_url[:-1]
        return redirect(url_for("visitor.choose_zoo", next=next_url))

    selected_zoo_id = _selected_zoo_id()
    query = Event.query
    if selected_zoo_id:
        # Admin events are zoo-scoped; do the same here (exclude global NULL zoo events).
        query = query.filter(Event.zoo_id == selected_zoo_id)

    events_list = query.order_by(Event.id.asc()).all()
    filter_mode = (request.args.get("filter") or "upcoming").strip().lower()

    upcoming_events = [e for e in events_list if not e.is_past]
    past_events = [e for e in events_list if e.is_past]

    if filter_mode == "past":
        filtered_events = past_events
    elif filter_mode == "all":
        filtered_events = events_list
    else:
        filter_mode = "upcoming"
        filtered_events = upcoming_events

    return render_template(
        "visitor/events.html",
        events=filtered_events,
        all_count=len(events_list),
        upcoming_count=len(upcoming_events),
        past_count=len(past_events),
        current_filter=filter_mode,
    )

@visitor_bp.get("/services")
def services():
    if session.get("user_id") and session.get("role") == "visitor" and not session.get("selected_zoo_id"):
        next_url = request.full_path
        if next_url.endswith("?"):
            next_url = next_url[:-1]
        return redirect(url_for("visitor.choose_zoo", next=next_url))

    raw_cat = (request.args.get("category") or "").strip()
    selected_category = raw_cat if raw_cat in SERVICE_CATEGORY_VALUES else ""

    services_query = _maybe_filter_by_selected_zoo(
        Service.query.filter(
            Service.service_status.in_(("Active", "Coming Soon")),
            Service.catalog_type == "service",
        ),
        Service,
    )
    if selected_category:
        services_query = services_query.filter(Service.category == selected_category)
    all_services = services_query.order_by(Service.id.asc()).all()
    all_zoo_services = _maybe_filter_by_selected_zoo(
        Service.query.filter(
            Service.service_status.in_(("Active", "Coming Soon")),
            Service.catalog_type == "service",
        ),
        Service,
    ).order_by(Service.id.asc()).all()
    # Load active, currently-valid bundles for the visitor services page
    from datetime import date as _date
    _today = _date.today()
    _bundle_q = _maybe_filter_by_selected_zoo(BookingBundle.query, BookingBundle).filter_by(is_active=True)
    all_bundles = [
        b for b in _bundle_q.order_by(BookingBundle.name.asc()).all()
        if b.is_valid_today()
        and all(
            service.service_status == "Active"
            for service in Service.query.filter(Service.id.in_(b.get_service_id_list())).all()
        )
    ]
    return render_template(
        "visitor/services.html",
        services=all_services,
        all_services=all_zoo_services,
        bundles=all_bundles,
        service_categories=SERVICE_CATEGORIES,
        selected_category=selected_category,
    )

@visitor_bp.get("/promotions")
def promotions():
    if session.get("user_id") and session.get("role") == "visitor" and not session.get("selected_zoo_id"):
        next_url = request.full_path
        if next_url.endswith("?"):
            next_url = next_url[:-1]
        return redirect(url_for("visitor.choose_zoo", next=next_url))

    selected_zoo_id = _selected_zoo_id()
    query = Promotion.query

    # Keep visitor view consistent with the admin module:
    # show only the current/selected zoo's promotions (no cross-zoo fallbacks).
    if selected_zoo_id:
        query = query.filter(Promotion.zoo_id == selected_zoo_id)

    # Some environments keep promotions scoped by country in the admin UI.
    # Apply the same constraint when the model supports it.
    if getattr(Promotion, "country", None) is not None:
        query = query.filter(Promotion.country == "Philippines")

    promos = query.order_by(Promotion.id.asc()).all()

    ending_soon_count = 0
    today = date.today()
    for promo in promos:
        valid_until = (getattr(promo, "valid_until", None) or "").strip()
        try:
            days_left = (date.fromisoformat(valid_until) - today).days if valid_until else None
        except ValueError:
            days_left = None
        promo.is_expired = days_left is not None and days_left < 0
        promo.days_left = days_left
        if days_left is not None and 0 <= days_left <= 7:
            ending_soon_count += 1

    return render_template(
        "visitor/promotions.html",
        promotions=promos,
        ending_soon_count=ending_soon_count,
    )


@visitor_bp.get("/promotions/<int:promotion_id>")
def promotion_detail(promotion_id: int):
    promotion = Promotion.query.filter_by(id=promotion_id).first()
    if not promotion or not promotion.zoo:
        abort(404)

    valid_until = (promotion.valid_until or "").strip()
    days_left = None
    if valid_until:
        try:
            days_left = (date.fromisoformat(valid_until) - _site_today()).days
        except ValueError:
            pass
    expired = days_left is not None and days_left < 0

    promotion_url = url_for("visitor.promotion_detail", promotion_id=promotion.id, _external=True)
    image_url = (promotion.image_url or "").strip()
    if image_url.startswith("/"):
        image_url = request.host_url.rstrip("/") + image_url

    share_description = " - ".join(
        value for value in [promotion.discount, promotion.promo_type, promotion.zoo.name] if value
    ) or "A special offer from Zootique"
    context = {
        "promotion": promotion,
        "zoo": promotion.zoo,
        "promotion_url": promotion_url,
        "promotion_image_url": image_url,
        "share_description": share_description,
        "zoo_detail_url": url_for("visitor.zoo_detail", zoo_id=promotion.zoo_id, _external=True),
        "unavailable": expired,
        "is_expired": expired,
        "days_left": days_left,
    }
    return render_template("visitor/promotion_detail.html", **context), 410 if expired else 200

@visitor_bp.route("/feedback", methods=["GET", "POST"])
def feedback():
    user = _current_user()

    if request.method == "POST":
        if not (session.get("user_id") and session.get("role") == "visitor"):
            return _require_visitor_login()

        selected_zoo_id = _selected_zoo_id()
        zoo_id = request.form.get("zoo_id", type=int)
        if selected_zoo_id:
            zoo_id = selected_zoo_id
        rating = request.form.get("rating", type=int)
        comment = (request.form.get("comment") or "").strip()
        try:
            create_visitor_feedback(
                user=user,
                zoo_id=zoo_id,
                rating=rating,
                comment=comment,
            )
        except FeedbackValidationError as exc:
            flash(str(exc), "error")
            return redirect(url_for("visitor.feedback") + "#write-review")
        except FeedbackAuthorizationError as exc:
            flash(str(exc), "error")
            return _require_visitor_login()

        flash("Thanks! Your review has been submitted.", "success")
        return redirect(url_for("visitor.feedback"))

    zoos = Zoo.query.order_by(Zoo.name.asc()).all()

    # Explicit zoo filter from query parameters: allows selecting "All Zoos" by passing zoo_id="" or not provided
    if "zoo_id" in request.args:
        raw_zoo_id = (request.args.get("zoo_id") or "").strip()
        if raw_zoo_id.isdigit() and int(raw_zoo_id) > 0:
            selected_zoo_id = int(raw_zoo_id)
        else:
            selected_zoo_id = None  # User explicitly selected "All Zoos"
    else:
        # Default to selected zoo in session on first visit without query params
        selected_zoo_id = _selected_zoo_id()

    sort = (request.args.get("sort") or "recent").strip().lower()
    page = request.args.get("page", type=int) or 1
    if page < 1:
        page = 1

    per_page = 10

    base_query = Feedback.query
    stats_query = db.session.query(
        func.count(Feedback.id),
        func.avg(Feedback.rating),
    )

    if selected_zoo_id:
        base_query = base_query.filter(Feedback.zoo_id == selected_zoo_id)
        stats_query = stats_query.filter(Feedback.zoo_id == selected_zoo_id)
    else:
        # For All Zoos, only include feedbacks that belong to a zoo
        base_query = base_query.filter(Feedback.zoo_id.isnot(None))
        stats_query = stats_query.filter(Feedback.zoo_id.isnot(None))

    if sort in {"highest", "highest_rated", "rating"}:
        base_query = base_query.order_by(Feedback.rating.desc(), Feedback.id.desc())
        sort = "highest"
    else:
        base_query = base_query.order_by(Feedback.id.desc())
        sort = "recent"

    stats = stats_query.one()
    review_count = int(stats[0] or 0)
    avg_rating = float(stats[1] or 0)

    # Compute real star distribution from the database
    dist_query = db.session.query(
        Feedback.rating,
        func.count(Feedback.id),
    ).group_by(Feedback.rating)
    if selected_zoo_id:
        dist_query = dist_query.filter(Feedback.zoo_id == selected_zoo_id)
    else:
        dist_query = dist_query.filter(Feedback.zoo_id.isnot(None))

    dist_raw = {int(r): int(c) for r, c in dist_query.all() if r is not None}
    total_for_dist = sum(dist_raw.values()) or 1
    star_distribution = [
        (star, dist_raw.get(star, 0), round(dist_raw.get(star, 0) / total_for_dist * 100))
        for star in [5, 4, 3, 2, 1]
    ]  # list of (star_label, count, pct)

    # Compute real sentiment & satisfaction metrics directly from actual reviews
    positive_count = sum(dist_raw.get(r, 0) for r in [4, 5])
    neutral_count = dist_raw.get(3, 0)
    negative_count = sum(dist_raw.get(r, 0) for r in [1, 2])
    total_valid = review_count or 1
    positive_pct = round((positive_count / total_valid) * 100) if review_count else 0
    neutral_pct = round((neutral_count / total_valid) * 100) if review_count else 0
    negative_pct = round((negative_count / total_valid) * 100) if review_count else 0
    recommendation_rate = positive_pct

    # Real keyword extraction from actual review comments (no mock data)
    import re
    from collections import Counter
    stopwords = {
        "the", "and", "a", "an", "in", "on", "at", "to", "for", "of", "with", "is",
        "was", "are", "were", "it", "this", "that", "all", "our", "my", "we", "i",
        "you", "they", "very", "so", "had", "have", "be", "been", "from", "by", "as",
        "or", "but", "not", "great", "good", "nice", "also", "just", "would"
    }
    all_comments = [f.comment for f in base_query.all() if f.comment]
    words_collected = []
    for c in all_comments:
        tokens = re.findall(r"[a-zA-Z]{3,}", c.lower())
        words_collected.extend([t.capitalize() for t in tokens if t not in stopwords])
    frequent_keywords = [w for w, _ in Counter(words_collected).most_common(8)]

    pages = max(1, int(math.ceil(review_count / per_page)) if review_count else 1)
    if page > pages:
        page = pages

    feedbacks = (
        base_query
        .offset((page - 1) * per_page)
        .limit(per_page)
        .all()
    )

    return render_template(
        "visitor/feedback.html",
        feedbacks=feedbacks,
        zoos=zoos,
        review_count=review_count,
        avg_rating=avg_rating,
        star_distribution=star_distribution,
        positive_count=positive_count,
        neutral_count=neutral_count,
        negative_count=negative_count,
        positive_pct=positive_pct,
        neutral_pct=neutral_pct,
        negative_pct=negative_pct,
        recommendation_rate=recommendation_rate,
        frequent_keywords=frequent_keywords,
        page=page,
        pages=pages,
        sort=sort,
        selected_zoo_id=selected_zoo_id,
        current_user_id=(user.id if user else None),
        current_user_aliases=(list(_feedback_owner_aliases(user)) if user else []),
    )


@visitor_bp.post("/feedback/<int:feedback_id>/update")
@visitor_login_required
def update_feedback(feedback_id: int):
    user = _current_user()
    if not user:
        return _require_visitor_login()

    feedback = db.session.get(Feedback, feedback_id)
    selected_zoo_id = _selected_zoo_id()
    if selected_zoo_id and feedback and int(getattr(feedback, "zoo_id", 0) or 0) != selected_zoo_id:
        abort(404)
    zoo_id = request.form.get("zoo_id", type=int)
    if selected_zoo_id:
        zoo_id = selected_zoo_id
    rating = request.form.get("rating", type=int)
    comment = (request.form.get("comment") or "").strip()
    try:
        update_visitor_feedback(
            feedback=feedback,
            user=user,
            zoo_id=zoo_id,
            rating=rating,
            comment=comment,
        )
    except FeedbackValidationError as exc:
        flash(str(exc), "error")
        return redirect(url_for("visitor.feedback"))
    except FeedbackAuthorizationError as exc:
        flash(str(exc), "error")
        return redirect(url_for("visitor.feedback"))

    flash("Your review was updated.", "success")
    return redirect(url_for("visitor.feedback"))


@visitor_bp.post("/feedback/<int:feedback_id>/delete")
@visitor_login_required
def delete_feedback(feedback_id: int):
    user = _current_user()
    if not user:
        return _require_visitor_login()

    feedback = db.session.get(Feedback, feedback_id)
    selected_zoo_id = _selected_zoo_id()
    if selected_zoo_id and feedback and int(getattr(feedback, "zoo_id", 0) or 0) != selected_zoo_id:
        abort(404)
    try:
        delete_visitor_feedback(feedback=feedback, user=user)
    except FeedbackValidationError as exc:
        flash(str(exc), "error")
        return redirect(url_for("visitor.feedback"))
    except FeedbackAuthorizationError as exc:
        flash(str(exc), "error")
        return redirect(url_for("visitor.feedback"))

    flash("Your review was deleted.", "success")
    return redirect(url_for("visitor.feedback"))

@visitor_bp.route("/profile", methods=["GET", "POST"])
@visitor_login_required
def profile():
    user = _current_user()
    if not user:
        return _require_visitor_login()

    show_tab = (request.args.get("tab") or "profile").strip().lower()
    allowed_tabs = {"profile", "bookings", "security", "notifications", "visits", "payments", "linked-accounts"}
    if show_tab not in allowed_tabs:
        show_tab = "profile"

    bookings = (
        Booking.query
        .options(joinedload(Booking.zoo), joinedload(Booking.service))
        .filter(_booking_owner_filter(user))
        .order_by(Booking.created_at.desc())
        .all()
    )
    # Separate active from cancelled so the template can filter by default
    active_bookings_list = [b for b in bookings if (b.status or "").strip().lower() != "cancelled"]
    cancelled_bookings_list = [b for b in bookings if (b.status or "").strip().lower() == "cancelled"]
    review_aliases = list(_feedback_owner_aliases(user))
    reviews = (
        Feedback.query
        .filter(or_(Feedback.user_id == user.id, Feedback.visitor_name.in_(review_aliases)))
        .order_by(Feedback.id.desc())
        .all()
    )
    payment_history = (
        BookingPayment.query
        .join(Booking, BookingPayment.booking_id == Booking.id)
        .filter(or_(Booking.user_id == user.id, BookingPayment.payer_user_id == user.id))
        .order_by(BookingPayment.created_at.desc())
        .all()
    )

    if request.method == "POST":
        action = (request.form.get("action") or show_tab or "profile").strip().lower()

        if action == "profile":
            full_name = (request.form.get("full_name") or "").strip()
            email = (request.form.get("email") or "").strip().lower()
            username = (request.form.get("username") or "").strip() or None
            phone = (request.form.get("phone") or "").strip() or None

            if not full_name:
                flash("Full name is required.", "error")
                return redirect(url_for("visitor.profile", tab="profile", edit=1))

            if email and email != user.email:
                existing = User.query.filter(User.email == email, User.id != user.id).first()
                if existing:
                    flash("That email is already in use.", "error")
                    return redirect(url_for("visitor.profile", tab="profile", edit=1))
                user.email = email

            if username and username != user.username:
                existing_un = User.query.filter(User.username == username, User.id != user.id).first()
                if existing_un:
                    flash("That username is already in use.", "error")
                    return redirect(url_for("visitor.profile", tab="profile", edit=1))
                user.username = username

            profile_picture = request.files.get("profile_picture")
            if profile_picture and profile_picture.filename:
                uploaded_url = _save_uploaded_image(profile_picture, 'profile_pictures')
                if uploaded_url:
                    user.profile_image = uploaded_url
                    session["profile_image"] = uploaded_url

            user.full_name = full_name
            user.phone = phone
            db.session.commit()
            session["full_name"] = user.full_name
            flash("Profile updated.", "success")
            return redirect(url_for("visitor.profile", tab="profile"))

        if action == "avatar_upload":
            profile_picture = request.files.get("profile_picture")
            if profile_picture and profile_picture.filename:
                uploaded_url = _save_uploaded_image(profile_picture, 'profile_pictures')
                if uploaded_url:
                    user.profile_image = uploaded_url
                    session["profile_image"] = uploaded_url
                    db.session.commit()
                    flash("Profile photo updated successfully.", "success")
                else:
                    flash("Failed to upload image. Please try again.", "error")
            else:
                flash("No photo selected.", "warning")
            return redirect(url_for("visitor.profile", tab="profile"))

        if action == "security":
            current_password = request.form.get("current_password") or ""
            new_password = request.form.get("new_password") or ""
            confirm_password = request.form.get("confirm_password") or ""

            if not user.check_password(current_password):
                flash("Current password is incorrect.", "error")
                return redirect(url_for("visitor.profile", tab="security"))
            if len(new_password) < 8:
                flash("New password must be at least 8 characters.", "error")
                return redirect(url_for("visitor.profile", tab="security"))
            if new_password != confirm_password:
                flash("New password and confirmation do not match.", "error")
                return redirect(url_for("visitor.profile", tab="security"))

            user.set_password(new_password)
            db.session.commit()
            flash("Password updated.", "success")
            return redirect(url_for("visitor.profile", tab="security"))

        if action == "notifications":
            prefs = {
                "email_bookings": bool(request.form.get("email_bookings")),
                "email_promos": bool(request.form.get("email_promos")),
                "sms_alerts": bool(request.form.get("sms_alerts")),
                "visit_reminders": bool(request.form.get("visit_reminders")),
            }
            user.notification_prefs = json.dumps(prefs)
            db.session.commit()
            session["visitor_notification_prefs"] = prefs
            flash("Notification preferences saved.", "success")
            return redirect(url_for("visitor.profile", tab="notifications"))

        if action == "link_account":
            provider = (request.form.get("provider") or "").strip().lower()
            identifier = (request.form.get("account_identifier") or "").strip()
            display_name = (request.form.get("display_name") or "").strip() or None

            if provider not in {"gcash", "google", "facebook"}:
                flash("Invalid account provider selected.", "error")
                return redirect(url_for("visitor.profile", tab="linked-accounts"))

            if not identifier:
                if provider == "gcash":
                    flash("Please provide a valid GCash mobile number.", "error")
                elif provider == "google":
                    flash("Please provide a valid Google email address.", "error")
                else:
                    flash("Please provide your Facebook account name or ID.", "error")
                return redirect(url_for("visitor.profile", tab="linked-accounts"))

            if provider == "gcash":
                raw_digits = "".join(ch for ch in identifier if ch.isdigit())
                if len(raw_digits) < 10:
                    flash("Please enter a valid 11-digit GCash mobile number (e.g. 09171234567).", "error")
                    return redirect(url_for("visitor.profile", tab="linked-accounts"))
                if len(raw_digits) == 10 and raw_digits.startswith("9"):
                    raw_digits = "0" + raw_digits
                identifier = raw_digits
            elif provider == "google":
                identifier = identifier.lower()

            existing_link = UserLinkedAccount.query.filter_by(user_id=user.id, provider=provider).first()
            if existing_link:
                existing_link.account_identifier = identifier
                existing_link.display_name = display_name or user.full_name
                existing_link.linked_at = datetime.utcnow()
                existing_link.is_verified = True
            else:
                new_link = UserLinkedAccount(
                    user_id=user.id,
                    provider=provider,
                    account_identifier=identifier,
                    display_name=display_name or user.full_name,
                    linked_at=datetime.utcnow(),
                    is_verified=True,
                )
                db.session.add(new_link)

            db.session.commit()
            provider_titles = {"gcash": "GCash", "google": "Google", "facebook": "Facebook"}
            flash(f"Successfully connected your {provider_titles.get(provider, provider.title())} account!", "success")
            return redirect(url_for("visitor.profile", tab="linked-accounts"))

        if action == "unlink_account":
            provider = (request.form.get("provider") or "").strip().lower()
            link = UserLinkedAccount.query.filter_by(user_id=user.id, provider=provider).first()
            if link:
                db.session.delete(link)
                db.session.commit()
                provider_titles = {"gcash": "GCash", "google": "Google", "facebook": "Facebook"}
                flash(f"Your {provider_titles.get(provider, provider.title())} account has been disconnected.", "success")
            else:
                flash("No linked account was found for that provider.", "warning")
            return redirect(url_for("visitor.profile", tab="linked-accounts"))

        flash("Unknown profile action.", "error")
        return redirect(url_for("visitor.profile", tab=show_tab))

    notification_prefs = None
    if getattr(user, "notification_prefs", None):
        try:
            notification_prefs = json.loads(user.notification_prefs)
        except Exception:
            pass
    if not isinstance(notification_prefs, dict):
        notification_prefs = session.get("visitor_notification_prefs")
    if not isinstance(notification_prefs, dict):
        notification_prefs = {
            "email_bookings": True,
            "email_promos": True,
            "sms_alerts": False,
            "visit_reminders": True,
        }

    paid_spent_filter = and_(
        _booking_owner_filter(user),
        func.lower(Booking.payment_status) == "paid",
        func.lower(Booking.status) != "cancelled",
    )
    total_spent = db.session.query(
        func.coalesce(func.sum(Booking.amount), 0)
    ).filter(paid_spent_filter).scalar() or 0

    active_bookings = sum(1 for b in bookings if (b.status or "").strip().lower() in {"confirmed", "pending"})
    completed_visits = sum(
        1 for b in bookings
        if (b.status or "").strip().lower() in {"finished", "checked in", "checked_in", "completed"}
    )
    total_bookings = len(bookings)

    status_counts = {"Confirmed": 0, "Pending": 0, "Cancelled": 0, "Finished": 0}
    for b in bookings:
        st = (b.status or "Pending").strip().title()
        status_counts[st] = status_counts.get(st, 0) + 1

    # Dynamic profile completeness calculation
    missing_profile_fields = []
    completed_steps = 0
    total_steps = 4
    if user.full_name:
        completed_steps += 1
    else:
        missing_profile_fields.append({"label": "Add full name", "icon": "fa-user", "field": "full_name"})

    if user.email:
        completed_steps += 1
    else:
        missing_profile_fields.append({"label": "Add email address", "icon": "fa-envelope", "field": "email"})

    if user.phone:
        completed_steps += 1
    else:
        missing_profile_fields.append({"label": "Add mobile number for booking SMS alerts", "icon": "fa-phone", "field": "phone"})

    if getattr(user, "profile_image", None):
        completed_steps += 1
    else:
        missing_profile_fields.append({"label": "Upload a profile photo", "icon": "fa-camera", "field": "profile_image"})

    profile_completion_percent = int((completed_steps / total_steps) * 100)

    if getattr(user, "profile_image", None):
        if str(user.profile_image).startswith(("http://", "https://")):
            profile_image_url = user.profile_image
        else:
            profile_image_url = url_for("uploaded_file", filename=user.profile_image)
    else:
        profile_image_url = None
    linked_accounts = {
        "email": user.email,
        "username": user.username or "Not set",
        "member_since": user.created_at.strftime("%B %Y") if user.created_at else "Unknown",
    }

    user_links = UserLinkedAccount.query.filter_by(user_id=user.id).all()
    linked_providers = {}
    for l in user_links:
        masked_id = l.account_identifier
        if l.provider == "gcash" and len(l.account_identifier) == 11:
            masked_id = f"{l.account_identifier[:4]} ••• ••{l.account_identifier[-2:]}"
        elif l.provider == "google" and "@" in l.account_identifier:
            parts = l.account_identifier.split("@")
            name_part = parts[0]
            masked_name = name_part[:2] + "•••" if len(name_part) > 2 else name_part + "•••"
            masked_id = f"{masked_name}@{parts[1]}"

        linked_providers[l.provider] = {
            "id": l.id,
            "provider": l.provider,
            "raw_identifier": l.account_identifier,
            "masked_identifier": masked_id,
            "display_name": l.display_name,
            "linked_at": l.linked_at.strftime("%b %d, %Y") if l.linked_at else "Unknown",
            "is_verified": l.is_verified,
        }

    loyalty_account = LoyaltyAccount.query.filter_by(user_id=user.id).first()
    loyalty_transactions = (
        LoyaltyTransaction.query.filter_by(account_id=loyalty_account.id)
        .order_by(LoyaltyTransaction.created_at.desc())
        .limit(20).all()
        if loyalty_account else []
    )
    bookings_count = total_bookings
    review_aliases = list(_feedback_owner_aliases(user))
    reviews_count = (
        Feedback.query
        .filter(or_(Feedback.user_id == user.id, Feedback.visitor_name.in_(review_aliases)))
        .count()
    )
    points = _get_visitor_total_points(user)
    unlocked_badges = VisitorBadge.query.filter_by(user_id=user.id).order_by(VisitorBadge.unlocked_at.desc()).all()
    notifications_list = (
        Notification.query
        .filter_by(user_id=user.id)
        .order_by(Notification.created_at.desc())
        .all()
    )
    unread_notifications_count = sum(1 for n in notifications_list if not n.read_at)

    return render_template(
        "visitor/profile.html",
        user=user,
        bookings_count=bookings_count,
        completed_visits=completed_visits,
        reviews_count=reviews_count,
        total_spent=float(total_spent),
        points=points,
        bookings=bookings,
        active_bookings_list=active_bookings_list,
        cancelled_bookings_list=cancelled_bookings_list,
        total_bookings=total_bookings,
        active_bookings=active_bookings,
        status_counts=status_counts,
        profile_completion_percent=profile_completion_percent,
        missing_profile_fields=missing_profile_fields,
        recent_reviews=reviews[:5],
        payment_history=payment_history,
        notifications=notifications_list,
        unread_notifications_count=unread_notifications_count,
        notification_prefs=notification_prefs,
        profile_image_url=profile_image_url,
        linked_accounts=linked_accounts,
        linked_providers=linked_providers,
        show_tab=show_tab,
        unlocked_badges=unlocked_badges,
        loyalty_account=loyalty_account,
        loyalty_transactions=loyalty_transactions,
        edit=(request.args.get("edit") == "1"),
    )

@visitor_bp.get("/park-info")
def park_info():
    zoo_id = request.args.get("zoo_id", type=int) or _selected_zoo_id()
    if not zoo_id:
        return redirect(url_for("visitor.choose_zoo"))
    zoo = db.session.get(Zoo, zoo_id)
    if not zoo:
        abort(404)
    services = (
        Service.query
        .filter(Service.zoo_id == zoo.id, Service.catalog_type != "pass")
        .order_by(Service.id.asc())
        .all()
    )
    animals = Animal.query.filter_by(zoo_id=zoo.id).order_by(Animal.id.asc()).all()
    park_rules = ParkRule.query.filter_by(zoo_id=zoo.id).order_by(ParkRule.display_order.asc(), ParkRule.id.asc()).all()
    zones = ZooZone.query.filter_by(zoo_id=zoo.id).order_by(ZooZone.id.asc()).all()

    registration = (
        EstablishmentRegistration.query.filter_by(zoo_id=zoo.id, status="approved")
        .order_by(EstablishmentRegistration.id.desc())
        .first()
    )
    if not registration:
        registration = (
            EstablishmentRegistration.query.filter_by(zoo_id=zoo.id)
            .order_by(EstablishmentRegistration.id.desc())
            .first()
        )

    admin_user = User.query.filter_by(zoo_id=zoo.id, role="zoo_admin").first()

    contact_name = (
        (admin_user.full_name if admin_user and admin_user.full_name else None)
        or (registration.establishment_contact_name if registration and registration.establishment_contact_name else None)
        or (registration.admin_full_name if registration and registration.admin_full_name else None)
        or f"{zoo.name} Visitor Relations"
    )
    contact_phone = (
        (zoo.contact_phone if zoo.contact_phone else None)
        or (registration.establishment_contact_phone if registration and registration.establishment_contact_phone and registration.establishment_contact_phone != "None" else None)
        or (admin_user.phone if admin_user and admin_user.phone else None)
        or (registration.admin_phone if registration and registration.admin_phone and registration.admin_phone != "None" else None)
        or "09451437137"
    )
    contact_email = (
        (admin_user.email if admin_user and admin_user.email else None)
        or (registration.establishment_contact_email if registration and registration.establishment_contact_email and registration.establishment_contact_email != "None" else None)
        or (registration.admin_email if registration and registration.admin_email and registration.admin_email != "None" else None)
        or f"info@{zoo.name.lower().replace(' ', '')}.com"
    )
    _, _, visiting_hours = get_zoo_visiting_hours(zoo.id, services)

    return render_template(
        "visitor/park_info.html",
        zoo=zoo,
        zoo_type=zoo.type or "Zoo Park",
        zoo_location=zoo.location or "Location unavailable",
        service_count=len(services),
        animal_count=len(animals),
        featured_animals=[animal.name for animal in animals[:5]],
        featured_services=[service.name for service in services[:5]],
        park_rules=park_rules,
        zones=zones,
        contact_name=contact_name,
        contact_phone=contact_phone,
        contact_email=contact_email,
        visiting_hours=visiting_hours,
        facilities=[
            {"icon": "fa-ticket", "label": "Visitor ticketing"},
            {"icon": "fa-map", "label": "Park visitor map"},
        ],
    )


@visitor_bp.post("/park-info/contact")
def park_info_contact():
    zoo_id = request.form.get("zoo_id", type=int) or _selected_zoo_id()
    name = (request.form.get("name") or "").strip()
    email = (request.form.get("email") or "").strip()
    subject = (request.form.get("subject") or "General Inquiry").strip()
    message = (request.form.get("message") or "").strip()

    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.is_json

    if not name or not email or not message:
        err_msg = "Please provide your name, email, and message."
        if is_ajax:
            return jsonify({"success": False, "error": err_msg}), 400
        flash(err_msg, "error")
        return redirect(url_for("visitor.park_info", zoo_id=zoo_id) + "#contact")

    if zoo_id:
        try:
            from services.zoo_notifications import notify_zoo_team
            notify_zoo_team(
                zoo_id=zoo_id,
                notification_type="visitor_inquiry",
                message=f"Contact message from {name} ({email}) - {subject}: {message[:120]}...",
                dedupe_prefix=f"contact-inquiry:{email}",
            )
        except Exception:
            pass

    success_msg = "Thank you! Your message has been sent to our visitor support team. We will respond to your email shortly."
    if is_ajax:
        return jsonify({"success": True, "message": success_msg})

    flash(success_msg, "success")
    return redirect(url_for("visitor.park_info", zoo_id=zoo_id) + "#contact")


@visitor_bp.get("/api/zones/<int:zone_id>/animals")
def zone_animals(zone_id: int):
    zone = db.session.get(ZooZone, zone_id)
    if not zone:
        return jsonify({"success": False, "error": "Zone not found"}), 404

    # First try direct zone_id FK match
    animals = Animal.query.filter_by(zone_id=zone.id).order_by(Animal.name.asc()).all()

    # Fallback: match by habitat name substring (animals may not have zone_id set)
    if not animals and zone.name:
        zone_name_lower = zone.name.lower()
        all_zoo_animals = Animal.query.filter_by(zoo_id=zone.zoo_id).order_by(Animal.name.asc()).all()
        animals = [
            a for a in all_zoo_animals
            if (a.habitat or "").lower() and (
                zone_name_lower in (a.habitat or "").lower()
                or (a.habitat or "").lower() in zone_name_lower
            )
        ]

    return jsonify({
        "success": True,
        "zone": {
            "id": zone.id,
            "name": zone.name,
            "description": zone.description or "",
            "map_image_url": zone.map_image_url or "",
        },
        "animals": [
            {
                "id": a.id,
                "name": a.name or a.species or "Unknown Animal",
                "species": a.species or "",
                "image_url": a.image_url or "",
                "status": a.status or "Healthy",
                "habitat": a.habitat or "",
                "age": a.age or "Unknown",
                "detail_url": url_for("visitor.animal_detail", animal_id=a.id),
            }
            for a in animals
        ],
    })


@visitor_bp.get("/landing")
def general_landing():
    return redirect(url_for("visitor.home"), code=301)


@visitor_bp.get("/visitor-landing")
def visitor_landing():
    return redirect(url_for("visitor.home"), code=301)


@visitor_bp.get("/zoo-homepage")
def zoo_homepage():
    return redirect(url_for("visitor.home"), code=301)


@visitor_bp.get("/exclusive-offers")
def exclusive_offers():
    return redirect(url_for("visitor.promotions"), code=301)


@visitor_bp.get("/wildlife-directory")
def wildlife_directory():
    return redirect(url_for("visitor.animals"), code=301)


@visitor_bp.get("/park-events")
def park_events():
    return redirect(url_for("visitor.events"), code=301)


@visitor_bp.get("/experiences-services")
def experiences_services():
    return redirect(url_for("visitor.services"), code=301)


@visitor_bp.route("/checkout", methods=["GET", "POST"])
@visitor_login_required
def checkout():
    user = _current_user()
    if not user:
        return _require_visitor_login()

    if request.method == "POST":
        booking_id = (request.form.get("booking_id") or "").strip()
        payment_method = (request.form.get("payment_method") or "").strip()

        if not booking_id:
            flash("Booking ID is required for checkout.", "error")
            return redirect(url_for("visitor.checkout"))

        booking_query = Booking.query.filter(_booking_owner_filter_by_id(user, booking_id))
        selected_zoo_id = _selected_zoo_id()
        if selected_zoo_id:
            booking_query = booking_query.filter(Booking.zoo_id == selected_zoo_id)
        booking = booking_query.first()
        if not booking:
            abort(404)
        if _is_pass_booking(booking):
            flash("Payment is not available for zoo pass bookings in this MVP.", "error")
            return redirect(url_for("visitor.my_reservations"))

        normalized_method = payment_method.strip().lower().replace("-", "_").replace(" ", "_")
        if normalized_method in {"cash", "cash_on_arrival"}:
            allowed_methods = set(get_payment_methods(booking.zoo_id)) if booking.zoo_id else {
                "card", "gcash", "maya", "cash_on_arrival"
            }
            if "cash_on_arrival" not in allowed_methods:
                flash("Pay at Zoo is not enabled for this zoo.", "error")
                return redirect(url_for("visitor.checkout", booking_id=booking_id))
            if (booking.status or "").strip().lower() == "cancelled":
                flash("Cancelled bookings cannot be checked out.", "error")
                return redirect(url_for("visitor.checkout", booking_id=booking_id))
            if (booking.payment_status or "").strip().lower() == "paid":
                flash("This booking is already paid.", "error")
                return redirect(url_for("visitor.checkout", booking_id=booking_id))

            breakdown = (
                dict(booking.pricing_breakdown)
                if isinstance(booking.pricing_breakdown, dict)
                else {}
            )
            breakdown["payment_method"] = "cash_on_arrival"
            booking.pricing_breakdown = breakdown
            booking.status = "Pay At Zoo"
            db.session.commit()
            flash("Reservation saved. Please pay at the zoo when you arrive.", "success")
            return redirect(url_for("visitor.my_bookings"))

        try:
            payment = process_booking_checkout(
                booking=booking,
                payer=user,
                payment_method=payment_method,
            )
        except BookingValidationError as exc:
            flash(str(exc), "error")
            return redirect(url_for("visitor.checkout", booking_id=booking_id))
        except BookingAuthorizationError as exc:
            flash(str(exc), "error")
            return redirect(url_for("visitor.checkout"))

        flash(f"Payment successful. Reference: {payment.reference}", "success")
        try:
            issue_ticket(booking)
            settings = get_settings()
            if settings.booking_enabled:
                earned = int(float(booking.amount or 0) * settings.points_per_currency)
                if earned:
                    record_transaction(
                        user=user,
                        points=earned,
                        transaction_type="earn",
                        description=f"Points earned from booking {booking.id}",
                        booking_id=booking.id,
                    )
            db.session.commit()
        except ValueError:
            db.session.rollback()
        return redirect(url_for("visitor.checkout_confirmed", booking_id=booking.id))

    booking_id = (request.args.get("booking_id") or "").strip()

    base_query = Booking.query.filter(_booking_owner_filter(user)).order_by(Booking.created_at.desc())
    selected_zoo_id = _selected_zoo_id()
    if selected_zoo_id:
        base_query = base_query.filter(Booking.zoo_id == selected_zoo_id)
    unpaid_bookings = [
        booking for booking in base_query.all()
        if (booking.payment_status or "unpaid").lower() != "paid"
        and not _is_pass_booking(booking)
    ]

    booking = None
    if booking_id:
        booking_query = Booking.query.filter(_booking_owner_filter_by_id(user, booking_id))
        if selected_zoo_id:
            booking_query = booking_query.filter(Booking.zoo_id == selected_zoo_id)
        booking = booking_query.first()
        if not booking:
            abort(404)
        if _is_pass_booking(booking):
            flash("Payment is not available for zoo pass bookings in this MVP.", "error")
            return redirect(url_for("visitor.my_reservations"))
    elif unpaid_bookings:
        booking = unpaid_bookings[0]

    return render_template(
        "visitor/checkout.html",
        booking=booking,
        unpaid_bookings=unpaid_bookings,
        supported_methods=get_payment_methods(selected_zoo_id) if selected_zoo_id else ["card", "gcash", "maya", "cash_on_arrival"],
        preferred_payment_method=session.get("preferred_payment_method", ""),
    )


@visitor_bp.get("/bookings/<booking_id>/checkout")
@visitor_login_required
def checkout_booking(booking_id: str):
    return redirect(url_for("visitor.checkout", booking_id=booking_id), code=302)


@visitor_bp.get("/checkout/confirmed")
@visitor_login_required
def checkout_confirmed():
    user = _current_user()
    if not user:
        return redirect(url_for("auth.login", module_name="visitor"))
    booking_id = (request.args.get("booking_id") or "").strip()
    booking = Booking.query.filter(
        _booking_owner_filter_by_id(user, booking_id)
    ).first_or_404()

    latest_payment = (
        BookingPayment.query.filter_by(booking_id=booking.id, status="paid")
        .order_by(BookingPayment.created_at.desc())
        .first()
    )
    zoo = db.session.get(Zoo, booking.zoo_id) if booking.zoo_id else None
    service = db.session.get(Service, booking.service_id) if booking.service_id else None
    ticket = BookingTicket.query.filter_by(booking_id=booking.id).first()
    if not ticket and (booking.payment_status or "").lower() == "paid":
        try:
            ticket, _ = issue_ticket(booking)
            db.session.commit()
        except ValueError:
            db.session.rollback()
            ticket = BookingTicket.query.filter_by(booking_id=booking.id).first()
    ticket_payload = ticket.token_payload if ticket else None
    qr_code = qr_data_uri(ticket_payload) if ticket_payload else None

    return render_template(
        "visitor/confirmed.html",
        booking=booking,
        payment=latest_payment,
        zoo=zoo,
        service=service,
        user=user,
        ticket=ticket,
        qr_code=qr_code,
    )


@visitor_bp.get("/bookings/<booking_id>/ticket")
@visitor_login_required
def view_ticket(booking_id: str):
    user = _current_user()
    if not user:
        return redirect(url_for("auth.login", module_name="visitor"))
    booking = Booking.query.filter(
        Booking.id == booking_id,
        _booking_owner_filter(user),
    ).first_or_404()

    latest_payment = (
        BookingPayment.query.filter_by(booking_id=booking.id, status="paid")
        .order_by(BookingPayment.created_at.desc())
        .first()
    )
    zoo = db.session.get(Zoo, booking.zoo_id) if booking.zoo_id else None
    service = db.session.get(Service, booking.service_id) if booking.service_id else None
    ticket = BookingTicket.query.filter_by(booking_id=booking.id).first()
    if not ticket and (booking.payment_status or "").lower() == "paid":
        try:
            ticket, _ = issue_ticket(booking)
            db.session.commit()
        except ValueError:
            db.session.rollback()
            ticket = BookingTicket.query.filter_by(booking_id=booking.id).first()
    ticket_payload = ticket.token_payload if ticket else None
    qr_code = qr_data_uri(ticket_payload) if ticket_payload else None

    return render_template(
        "visitor/ticket.html",
        booking=booking,
        payment=latest_payment,
        zoo=zoo,
        service=service,
        user=user,
        ticket=ticket,
        qr_code=qr_code,
    )


@visitor_bp.post("/api/notifications/<int:notification_id>/read")
def mark_visitor_notification_read(notification_id: int):
    user = _current_user()
    if not user:
        return jsonify({"success": False, "error": "Not authenticated"}), 401

    notif = Notification.query.filter_by(id=notification_id, user_id=user.id).first()
    if notif and not notif.read_at:
        notif.read_at = datetime.utcnow()
        db.session.commit()

    unread_count = Notification.query.filter(
        Notification.user_id == user.id,
        Notification.read_at.is_(None),
    ).count()

    return jsonify({"success": True, "unread_count": unread_count})


@visitor_bp.get("/api/visitor/notifications")
def get_visitor_notifications():
    user = _current_user()
    if not user:
        return jsonify({"success": False, "error": "Not authenticated"}), 401

    notifs = (
        Notification.query.filter_by(user_id=user.id)
        .order_by(Notification.created_at.desc())
        .limit(20)
        .all()
    )
    unread_count = sum(1 for n in notifs if not n.read_at)

    return jsonify({
        "success": True,
        "unread_count": unread_count,
        "notifications": [
            {
                "id": n.id,
                "message": n.message,
                "type": n.notification_type,
                "created_at": n.created_at.strftime("%b %d, %Y %I:%M %p") if n.created_at else "",
                "read": bool(n.read_at),
            }
            for n in notifs
        ],
    })



def _get_visitor_total_points(user: User | None) -> int:
    if not user:
        return 0
    account = LoyaltyAccount.query.filter_by(user_id=user.id).first()
    return int(account.balance if account else 0)


@visitor_bp.get("/trivia")
@visitor_login_required
def trivia():
    user = _current_user()
    if not user:
        return redirect(url_for("auth.login", module_name="visitor"))

    selected_zoo_id = _selected_zoo_id()
    base_query = TriviaQuestion.query.filter_by(is_active=True)
    if selected_zoo_id:
        questions = (
            base_query.filter(or_(TriviaQuestion.zoo_id == selected_zoo_id, TriviaQuestion.zoo_id.is_(None)))
            .order_by(TriviaQuestion.id.asc())
            .all()
        )
    else:
        questions = base_query.order_by(TriviaQuestion.id.asc()).all()

    categories = list(dict.fromkeys([q.category for q in questions if q.category]))

    user_logs = VisitorTriviaLog.query.filter_by(user_id=user.id).all()
    correct_count = sum(1 for log in user_logs if log.is_correct)

    recent_logs = (
        VisitorTriviaLog.query.filter_by(user_id=user.id)
        .order_by(VisitorTriviaLog.created_at.desc())
        .limit(15)
        .all()
    )
    current_streak = 0
    for l in recent_logs:
        if l.is_correct:
            current_streak += 1
        else:
            break

    total_points = _get_visitor_total_points(user)
    unlocked_badges = VisitorBadge.query.filter_by(user_id=user.id).all()

    all_badges = [
        {"badge_key": "junior_explorer", "badge_name": "Junior Explorer", "badge_description": "Answered your first wildlife trivia challenge correctly.", "badge_icon": "fa-solid fa-compass"},
        {"badge_key": "habitat_scholar", "badge_name": "Habitat Scholar", "badge_description": "Answered 5 trivia questions correctly.", "badge_icon": "fa-solid fa-graduation-cap"},
        {"badge_key": "safari_master", "badge_name": "Safari Master", "badge_description": "Answered 15 trivia questions correctly.", "badge_icon": "fa-solid fa-award"},
        {"badge_key": "philippine_expert", "badge_name": "Archipelago Ranger", "badge_description": "Mastered Philippine native wildlife trivia.", "badge_icon": "fa-solid fa-mountain-sun"},
        {"badge_key": "predator_specialist", "badge_name": "Apex Predator Specialist", "badge_description": "Aced the Big Cats & Predators challenge.", "badge_icon": "fa-solid fa-shield-cat"},
    ]

    import json
    questions_data = [
        {
            "id": q.id,
            "category": q.category,
            "difficulty": q.difficulty,
            "question": q.question,
            "options": q.options,
            "points_reward": q.points_reward,
        }
        for q in questions
    ]

    return render_template(
        "visitor/trivia.html",
        questions=questions,
        questions_json=json.dumps(questions_data),
        categories=categories,
        total_points=total_points,
        correct_count=correct_count,
        current_streak=current_streak,
        all_badges=all_badges,
        unlocked_badges=unlocked_badges,
    )


@visitor_bp.post("/api/trivia/submit")
@visitor_login_required
def api_trivia_submit():
    user = _current_user()
    if not user:
        return jsonify({"success": False, "error": "Not authenticated"}), 401

    data = request.get_json(silent=True) or {}
    question_id = data.get("question_id")
    selected_option = data.get("selected_option")

    if question_id is None or selected_option is None:
        return jsonify({"success": False, "error": "Missing question_id or selected_option"}), 400

    question = db.session.get(TriviaQuestion, int(question_id))
    if not question:
        return jsonify({"success": False, "error": "Question not found"}), 404

    is_correct = (int(selected_option) == int(question.correct_option_index))

    # Check if already answered correctly in the past (to prevent duplicate point farming)
    prev_correct = VisitorTriviaLog.query.filter_by(
        user_id=user.id,
        question_id=question.id,
        is_correct=True,
    ).first()

    points_to_award = 0
    if is_correct and not prev_correct:
        points_to_award = question.points_reward or 15

    log_entry = VisitorTriviaLog(
        user_id=user.id,
        question_id=question.id,
        selected_option=int(selected_option),
        is_correct=is_correct,
        points_awarded=points_to_award,
    )
    db.session.add(log_entry)
    if points_to_award:
        try:
            record_transaction(
                user=user,
                points=points_to_award,
                transaction_type="earn",
                description=f"Points earned from trivia question {question.id}",
            )
        except ValueError as exc:
            db.session.rollback()
            return jsonify({"success": False, "error": str(exc)}), 409

    newly_unlocked_badges = []
    if is_correct:
        existing_badge_keys = {b.badge_key for b in VisitorBadge.query.filter_by(user_id=user.id).all()}

        if "junior_explorer" not in existing_badge_keys:
            badge = VisitorBadge(user_id=user.id, badge_key="junior_explorer", badge_name="Junior Explorer", badge_description="Answered your first wildlife trivia challenge correctly.", badge_icon="fa-solid fa-compass")
            db.session.add(badge)
            newly_unlocked_badges.append("junior_explorer")

        total_correct = VisitorTriviaLog.query.filter_by(user_id=user.id, is_correct=True).count() + (1 if not prev_correct else 0)

        if total_correct >= 5 and "habitat_scholar" not in existing_badge_keys:
            badge = VisitorBadge(user_id=user.id, badge_key="habitat_scholar", badge_name="Habitat Scholar", badge_description="Answered 5 trivia questions correctly.", badge_icon="fa-solid fa-graduation-cap")
            db.session.add(badge)
            newly_unlocked_badges.append("habitat_scholar")

        if total_correct >= 15 and "safari_master" not in existing_badge_keys:
            badge = VisitorBadge(user_id=user.id, badge_key="safari_master", badge_name="Safari Master", badge_description="Answered 15 trivia questions correctly.", badge_icon="fa-solid fa-award")
            db.session.add(badge)
            newly_unlocked_badges.append("safari_master")

        if "Philippine" in (question.category or "") and "philippine_expert" not in existing_badge_keys:
            ph_count = db.session.query(VisitorTriviaLog).join(TriviaQuestion).filter(VisitorTriviaLog.user_id == user.id, VisitorTriviaLog.is_correct == True, TriviaQuestion.category.ilike("%Philippine%")).count()
            if ph_count >= 3:
                badge = VisitorBadge(user_id=user.id, badge_key="philippine_expert", badge_name="Archipelago Ranger", badge_description="Mastered Philippine native wildlife trivia.", badge_icon="fa-solid fa-mountain-sun")
                db.session.add(badge)
                newly_unlocked_badges.append("philippine_expert")

        if "Predator" in (question.category or "") and "predator_specialist" not in existing_badge_keys:
            pred_count = db.session.query(VisitorTriviaLog).join(TriviaQuestion).filter(VisitorTriviaLog.user_id == user.id, VisitorTriviaLog.is_correct == True, TriviaQuestion.category.ilike("%Predator%")).count()
            if pred_count >= 3:
                badge = VisitorBadge(user_id=user.id, badge_key="predator_specialist", badge_name="Apex Predator Specialist", badge_description="Aced the Big Cats & Predators challenge.", badge_icon="fa-solid fa-shield-cat")
                db.session.add(badge)
                newly_unlocked_badges.append("predator_specialist")

    db.session.commit()

    total_points = _get_visitor_total_points(user)
    correct_count = VisitorTriviaLog.query.filter_by(user_id=user.id, is_correct=True).count()

    return jsonify({
        "success": True,
        "is_correct": is_correct,
        "correct_index": question.correct_option_index,
        "explanation": question.explanation or "Great wildlife exploration!",
        "points_awarded": points_to_award,
        "total_points": total_points,
        "correct_count": correct_count,
        "newly_unlocked_badges": newly_unlocked_badges,
    })
