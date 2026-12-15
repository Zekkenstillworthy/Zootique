"""Service and promotion category catalogs."""

SERVICE_CATEGORIES = (
    ("Animal Interaction", "Animal Interaction"),
    ("Guided Tours", "Guided Tours"),
    ("Educational Activities", "Educational Activities"),
    ("Recreational Activities", "Recreational Activities"),
    ("Special Experiences", "Special Experiences"),
)

SERVICE_CATEGORY_VALUES = tuple(value for value, _ in SERVICE_CATEGORIES)

PROMOTION_CATEGORIES = (
    ("Animal Interaction", "Animal Interaction"),
    ("Guided Tours", "Guided Tours"),
    ("Educational Activities", "Educational Activities"),
    ("Recreational Activities", "Recreational Activities"),
    ("Special Experiences", "Special Experiences"),
    ("Valid For All", "Valid For All"),
)

PROMOTION_CATEGORY_VALUES = tuple(value for value, _ in PROMOTION_CATEGORIES)
SERVICE_STATUSES = ("Active", "Coming Soon")

DEFAULT_BOOKING_PASS_TYPES = (
    "Park Admission Booking",
    "Adult Pass Booking",
    "Kids Pass Booking",
    "PWD / Senior Citizen Pass",
    "Guided Tour Booking",
    "VIP Experience Booking",
)


def is_booking_pass_service(svc) -> bool:
    """Return True when a Service represents an admission/pass/package booking option."""
    if not svc:
        return False
    haystack = f"{getattr(svc, 'name', '') or ''} {getattr(svc, 'category', '') or ''}".lower()
    return any(
        token in haystack
        for token in ("pass", "admission", "booking", "ticket", "entrance", "tour", "promo")
    )


def promotion_target_options(zoo, *, edit_promotion=None) -> dict:
    """Return Booking and Services dropdown choices for a zoo's promotion form."""
    from models import BookingBundle, Event, Service

    if not zoo:
        return {
            "promo_bundles": [],
            "promo_booking_services": [],
            "promo_booking_labels": list(DEFAULT_BOOKING_PASS_TYPES),
            "promo_services": [],
        }

    bundles = (
        BookingBundle.query
        .filter_by(zoo_id=zoo.id, is_active=True)
        .order_by(BookingBundle.name.asc())
        .all()
    )
    if edit_promotion and getattr(edit_promotion, "bundle", None):
        if all(b.id != edit_promotion.bundle.id for b in bundles):
            bundles.append(edit_promotion.bundle)

    services = (
        Service.query
        .filter_by(zoo_id=zoo.id, service_status="Active")
        .order_by(Service.name.asc())
        .all()
    )
    if edit_promotion and getattr(edit_promotion, "service", None):
        if all(s.id != edit_promotion.service.id for s in services):
            services.append(edit_promotion.service)

    booking_services = [s for s in services if is_booking_pass_service(s)]
    seen_lower = {s.name.strip().lower() for s in booking_services if s.name}

    booking_labels: list[str] = []
    for label in DEFAULT_BOOKING_PASS_TYPES:
        if label.lower() not in seen_lower and label not in booking_labels:
            booking_labels.append(label)

    events = Event.query.filter_by(zoo_id=zoo.id).order_by(Event.name.asc()).all()
    for ev in events:
        if ev.name:
            ev_label = f"Event: {ev.name}"
            if ev_label not in booking_labels:
                booking_labels.append(ev_label)

    # Preserve custom legacy booking:<label> on edit if not currently listed
    if edit_promotion:
        raw_bt = (getattr(edit_promotion, "booking_target", None) or "").strip()
        if raw_bt.startswith("booking:"):
            lbl = raw_bt.split(":", 1)[1].strip()
            if lbl and lbl not in booking_labels:
                booking_labels.append(lbl)
        elif raw_bt.startswith("booking_svc:"):
            sid_str = raw_bt.split(":", 1)[1].strip()
            if sid_str.isdigit():
                extra_svc = Service.query.filter_by(id=int(sid_str), zoo_id=zoo.id).first()
                if extra_svc and all(s.id != extra_svc.id for s in booking_services):
                    booking_services.append(extra_svc)

    return {
        "promo_bundles": bundles,
        "promo_booking_services": booking_services,
        "promo_booking_labels": booking_labels,
        "promo_services": services,
    }


def resolve_promotion_targets(zoo_id: int, booking_target_raw: str | None, service_id_raw: str | None) -> tuple[int | None, str | None, int | None]:
    """Validate and resolve Promotion booking_target and service_id form values for zoo_id."""
    from models import BookingBundle, Service

    booking_raw = (booking_target_raw or "").strip()
    bundle_id: int | None = None
    booking_target: str | None = None

    if booking_raw:
        if booking_raw.startswith("bundle:"):
            bid_str = booking_raw.split(":", 1)[1].strip()
            if not bid_str.isdigit():
                raise ValueError("Selected booking bundle is invalid.")
            bundle_obj = BookingBundle.query.filter_by(id=int(bid_str), zoo_id=zoo_id).first()
            if not bundle_obj:
                raise ValueError("Selected booking bundle does not belong to this zoo.")
            bundle_id = bundle_obj.id
            booking_target = f"bundle:{bundle_obj.id}"
        elif booking_raw.startswith("booking_svc:"):
            sid_str = booking_raw.split(":", 1)[1].strip()
            if not sid_str.isdigit():
                raise ValueError("Selected booking option is invalid.")
            svc_obj = Service.query.filter_by(id=int(sid_str), zoo_id=zoo_id).first()
            if not svc_obj:
                raise ValueError("Selected booking option does not belong to this zoo.")
            booking_target = f"booking_svc:{svc_obj.id}"
        elif booking_raw.startswith("booking:"):
            label = booking_raw.split(":", 1)[1].strip()
            if not label:
                raise ValueError("Selected booking type is invalid.")
            booking_target = f"booking:{label[:140]}"
        else:
            raise ValueError("Please select a valid booking option.")

    service_id: int | None = None
    svc_raw = (service_id_raw or "").strip()
    if svc_raw:
        if not svc_raw.isdigit():
            raise ValueError("Selected service is invalid.")
        svc_obj = Service.query.filter_by(id=int(svc_raw), zoo_id=zoo_id).first()
        if not svc_obj:
            raise ValueError("Selected service does not belong to this zoo.")
        service_id = svc_obj.id

    return bundle_id, booking_target, service_id


def validate_promotion_for_selection(promotion, *, bundles=None, services=None) -> tuple[bool, str | None]:
    """Validate Promotion eligibility against selected bundles and services."""
    if not promotion:
        return True, None
    has_explicit_target = bool(getattr(promotion, "has_booking_or_service_target", False))
    if callable(getattr(promotion, "matches_selection", None)):
        ok, err_msg = promotion.matches_selection(
            selected_bundles=bundles,
            selected_services=services,
        )
        if not ok:
            return False, err_msg
    if not has_explicit_target:
        promo_type = getattr(promotion, "promo_type", None)
        if promo_type and promo_type != "Valid For All":
            if not any(getattr(s, "category", None) == promo_type for s in (services or [])):
                return False, "This promotion is only valid for services in the same category."
    return True, None
