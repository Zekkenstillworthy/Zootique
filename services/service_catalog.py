"""Service and promotion category catalogs."""

SERVICE_CATEGORIES = (
    ("Animal Interaction", "Animal Interaction"),
    ("Guided Tours", "Guided Tours"),
    ("Educational Activities", "Educational Activities"),
    ("Recreational Activities", "Recreational Activities"),
    ("Special Experiences", "Special Experiences"),
)

SERVICE_CATEGORY_VALUES = tuple(value for value, _ in SERVICE_CATEGORIES)

BOOKING_VENUE_CATEGORIES = (
    ("Admission & Passes", "Admission & Passes"),
    ("Venue Rental", "Venue Rental"),
    ("Guided Tour Venue", "Guided Tour Venue"),
    ("Animal Pavilion", "Animal Pavilion"),
    ("VIP Area", "VIP Area"),
    ("Function Hall", "Function Hall"),
)

BOOKING_VENUE_CATEGORY_VALUES = tuple(value for value, _ in BOOKING_VENUE_CATEGORIES)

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


BOOKING_PASS_NAME_KEYWORDS = (
    "pass",
    "admission",
    "booking",
    "ticket",
    "entrance",
)


def is_booking_pass_service(svc) -> bool:
    """Return True when a Service row is a booking/venue offering or legacy pass/ticket item."""
    if not svc:
        return False
    if (getattr(svc, "catalog_type", None) or "service").strip().lower() == "booking":
        return True
    name = (getattr(svc, "name", None) or "").strip().lower()
    if not name:
        return False
    return any(token in name for token in BOOKING_PASS_NAME_KEYWORDS)


def promotion_target_options(zoo, *, edit_promotion=None) -> dict:
    """Return zoo-specific Booking (Booking Bundles) and Services (Service List) choices for Promotions."""
    from models import BookingBundle, Service

    if not zoo:
        return {
            "promo_bundles": [],
            "promo_booking_services": [],
            "promo_booking_labels": [],
            "promo_services": [],
        }

    bundles = (
        BookingBundle.query
        .filter_by(zoo_id=zoo.id, is_active=True)
        .order_by(BookingBundle.name.asc())
        .all()
    )
    if edit_promotion and getattr(edit_promotion, "bundle", None):
        edit_bundle = edit_promotion.bundle
        if getattr(edit_bundle, "zoo_id", None) == zoo.id and all(b.id != edit_bundle.id for b in bundles):
            bundles.append(edit_bundle)

    promo_services = (
        Service.query
        .filter_by(zoo_id=zoo.id, service_status="Active", catalog_type="service")
        .order_by(Service.name.asc())
        .all()
    )

    booking_services: list[Service] = (
        Service.query
        .filter_by(zoo_id=zoo.id, service_status="Active", catalog_type="booking")
        .order_by(Service.name.asc())
        .all()
    )
    booking_labels: list[str] = []

    # Preserve legacy/inactive target on edit only if that promotion already saved one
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
        edit_svc = getattr(edit_promotion, "service", None)
        if edit_svc and getattr(edit_svc, "zoo_id", None) == zoo.id:
            if all(s.id != edit_svc.id for s in promo_services):
                promo_services.append(edit_svc)

    return {
        "promo_bundles": bundles,
        "promo_booking_services": booking_services,
        "promo_booking_labels": booking_labels,
        "promo_services": promo_services,
    }


def resolve_promotion_targets(zoo_id: int, booking_target_raw: str | None, service_id_raw: str | None) -> tuple[int | None, str | None, int | None]:
    """Validate and resolve Promotion booking_target and service_id form values for zoo_id."""
    from models import BookingBundle, Service

    booking_raw = (booking_target_raw or "").strip()
    bundle_id: int | None = None
    booking_target: str | None = None
    booking_service_id: int | None = None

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
            booking_service_id = svc_obj.id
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
        if booking_service_id and svc_obj.id == booking_service_id:
            raise ValueError("The same item cannot be selected in both Booking and Services.")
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
