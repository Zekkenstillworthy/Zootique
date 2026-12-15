from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from models import BookingBundle, LoyaltyAccount, LoyaltySetting, Promotion, Service, User, db
from services.loyalty import get_settings, points_discount


class PricingError(ValueError):
    pass


def guest_limits(*, service: Service, bundle: BookingBundle | None = None) -> tuple[int, int]:
    """Return the selectable guest range for the chosen experience or bundle."""
    service_max = max(int(service.max_guest_capacity or 50), 1)
    if not bundle:
        return 1, service_max
    minimum = max(int(bundle.min_guests or 1), 1)
    maximum = min(
        service_max,
        max(int(bundle.max_guests or service_max), 1),
    )
    # Invalid legacy data should never produce an inverted selectable range.
    return minimum, max(minimum, maximum)


DEFAULT_PWD_SENIOR_DISCOUNT_PERCENT = 20.0
CM_PER_FOOT = Decimal("30.48")


@dataclass(frozen=True)
class PriceLine:
    name: str
    quantity: int
    unit_price: float
    discount: float
    total: float


@dataclass(frozen=True)
class PriceBreakdown:
    lines: tuple[PriceLine, ...]
    subtotal: float
    discount: float
    loyalty_discount: float
    total: float
    currency: str = "PHP"
    pwd_senior_discount: float = 0.0
    kids_discount: float = 0.0
    pwd_senior_info: dict | None = None
    kids_info: dict | None = None
    total_guests: int | None = None
    bundle_guests: int | None = None
    bundle_items_info: list[dict] | None = None
    booking_items_info: list[dict] | None = None
    service_items_info: list[dict] | None = None

    def as_dict(self) -> dict:
        data = {
            "lines": [asdict(line) for line in self.lines],
            "subtotal": self.subtotal,
            "discount": self.discount,
            "loyalty_discount": self.loyalty_discount,
            "total": self.total,
            "currency": self.currency,
            "pwd_senior_discount": self.pwd_senior_discount,
            "kids_discount": self.kids_discount,
        }
        if self.pwd_senior_info:
            data["pwd_senior"] = self.pwd_senior_info
        if self.kids_info:
            data["kids"] = self.kids_info
        if self.total_guests is not None:
            data["total_guests"] = int(self.total_guests)
        if self.bundle_guests is not None:
            data["bundle_guests"] = int(self.bundle_guests)
        if self.bundle_items_info is not None:
            data["bundle_items"] = list(self.bundle_items_info)
        if self.booking_items_info is not None:
            data["booking_items"] = list(self.booking_items_info)
        if self.service_items_info is not None:
            data["service_items"] = list(self.service_items_info)
        return data


def classify_kid_guest(*, age: int | float | None = None, height_value: float | None = None, height_unit: str = "cm") -> dict:
    """Classify a child guest by age and height into ft/cm metrics and admission tier."""
    parsed_age = None
    if age is not None and str(age).strip() != "":
        parsed_age = float(age)
        if parsed_age < 0 or parsed_age > 17:
            raise PricingError("Kid age must be between 0 and 17 years.")

    unit = (height_unit or "cm").strip().lower()
    if unit not in {"cm", "ft"}:
        unit = "cm"

    height_cm = None
    height_ft = None
    if height_value is not None and str(height_value).strip() != "":
        h_dec = Decimal(str(height_value))
        if h_dec <= 0 or h_dec > (Decimal("250") if unit == "cm" else Decimal("8.5")):
            raise PricingError("Kid height must be a realistic positive measurement.")
        if unit == "ft":
            height_ft = float(h_dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
            height_cm = float((h_dec * CM_PER_FOOT).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
        else:
            height_cm = float(h_dec.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
            height_ft = float((h_dec / CM_PER_FOOT).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

    if (height_ft is not None and height_ft < 3.0) or (height_ft is None and parsed_age is not None and parsed_age <= 3):
        tier = "infant_free"
        tier_label = "Below 3 ft / Infant (Free Entry)"
        discount_percent = 100.0
    elif (height_ft is not None and height_ft <= 4.0) or (height_ft is None and parsed_age is not None and parsed_age <= 12):
        tier = "kid_discount"
        tier_label = "Kids Rate (3–4 ft / 50% off)"
        discount_percent = 50.0
    else:
        tier = "kid_regular"
        tier_label = "Youth Regular Rate (Over 4 ft)"
        discount_percent = 0.0

    return {
        "age": int(parsed_age) if parsed_age is not None and parsed_age.is_integer() else parsed_age,
        "height_value": height_ft if unit == "ft" else height_cm,
        "height_unit": unit,
        "height_ft": height_ft,
        "height_cm": height_cm,
        "tier": tier,
        "tier_label": tier_label,
        "discount_percent": discount_percent,
    }


def extract_guest_options(mapping, guests: int, *, allow_custom_pwd_rate: bool = False) -> dict:
    """Parse PWD/Senior Citizen discount and Kids Age & Height fields from form/query params."""
    def _get(key: str, default: str = "") -> str:
        val = mapping.get(key)
        return str(val).strip() if val is not None else default

    def _getlist(key: str) -> list[str]:
        if hasattr(mapping, "getlist"):
            return [str(v).strip() for v in mapping.getlist(key)]
        raw = mapping.get(key)
        if isinstance(raw, list):
            return [str(v).strip() for v in raw]
        return [str(raw).strip()] if raw is not None and str(raw).strip() else []

    pwd_flag = _get("pwd_senior_enabled").lower() in {"1", "true", "on", "yes"}
    raw_pwd_count = _get("pwd_senior_count")
    try:
        pwd_senior_count = int(raw_pwd_count) if raw_pwd_count else (1 if pwd_flag else 0)
    except ValueError as exc:
        raise PricingError("PWD/Senior guest count must be a whole number.") from exc
    if pwd_senior_count < 0:
        raise PricingError("PWD/Senior guest count cannot be negative.")
    if not pwd_flag and not raw_pwd_count:
        pwd_senior_count = 0

    pwd_rate = DEFAULT_PWD_SENIOR_DISCOUNT_PERCENT
    if allow_custom_pwd_rate and _get("pwd_senior_rate"):
        try:
            pwd_rate = float(_get("pwd_senior_rate"))
        except ValueError as exc:
            raise PricingError("PWD/Senior discount rate must be numeric.") from exc
        if pwd_rate < 0 or pwd_rate > 100:
            raise PricingError("PWD/Senior discount rate must be between 0% and 100%.")
    pwd_id_ref = _get("pwd_senior_id")[:120]

    kids_flag = _get("kids_enabled").lower() in {"1", "true", "on", "yes"}
    raw_kids_count = _get("kids_count")
    ages = _getlist("kid_age")
    heights = _getlist("kid_height")
    units = _getlist("kid_height_unit")

    try:
        kids_count = int(raw_kids_count) if raw_kids_count else (max(len(ages), 1) if kids_flag else 0)
    except ValueError as exc:
        raise PricingError("Kids count must be a whole number.") from exc
    if kids_count < 0:
        raise PricingError("Kids count cannot be negative.")
    if not kids_flag and not raw_kids_count and not ages and not heights:
        kids_count = 0

    if pwd_senior_count + kids_count > guests:
        raise PricingError(
            f"Combined PWD/Senior ({pwd_senior_count}) and Kids ({kids_count}) cannot exceed total guests ({guests})."
        )

    kid_profiles: list[dict] = []
    for idx in range(kids_count):
        raw_age = ages[idx] if idx < len(ages) else ""
        raw_height = heights[idx] if idx < len(heights) else ""
        raw_unit = units[idx] if idx < len(units) else "ft"
        if raw_age == "" and raw_height == "":
            raise PricingError(f"Please enter age and height for kid #{idx + 1}.")
        profile = classify_kid_guest(
            age=float(raw_age) if raw_age != "" else None,
            height_value=float(raw_height) if raw_height != "" else None,
            height_unit=raw_unit or "ft",
        )
        profile["index"] = idx + 1
        kid_profiles.append(profile)

    return {
        "pwd_senior_count": pwd_senior_count,
        "pwd_senior_rate": pwd_rate,
        "pwd_senior_id": pwd_id_ref,
        "kids_count": kids_count,
        "kid_profiles": kid_profiles,
    }


def _money(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _discount(amount: Decimal, discount_type: str, value: float) -> Decimal:
    if value < 0:
        raise PricingError("Discount cannot be negative.")
    if discount_type == "percent":
        if value > 100:
            raise PricingError("Percentage discount cannot exceed 100.")
        return amount * Decimal(str(value)) / Decimal("100")
    if discount_type == "fixed":
        return min(amount, Decimal(str(value)))
    if discount_type in {"none", ""}:
        return Decimal("0")
    raise PricingError("Unsupported discount type.")


def calculate_booking_price(
    *,
    service: Service | None = None,
    guests: int = 1,
    bundle: BookingBundle | None = None,
    bundle_guests: int | None = None,
    bundle_items: list[tuple[BookingBundle, int]] | None = None,
    booking_items: list[tuple[Service, int]] | None = None,
    service_items: list[tuple[Service, int]] | None = None,
    promotion: Promotion | None = None,
    add_ons: list[Service] | None = None,
    loyalty_points: int = 0,
    user: User | None = None,
    visit_date: date | None = None,
    pwd_senior_count: int = 0,
    pwd_senior_rate: float = DEFAULT_PWD_SENIOR_DISCOUNT_PERCENT,
    pwd_senior_id: str = "",
    kid_profiles: list[dict] | None = None,
) -> PriceBreakdown:
    if pwd_senior_count < 0:
        raise PricingError("PWD/Senior guest count cannot be negative.")
    if pwd_senior_rate < 0 or pwd_senior_rate > 100:
        raise PricingError("PWD/Senior discount rate must be between 0% and 100%.")
    normalized_kids = list(kid_profiles or [])

    structured_mode = (
        booking_items is not None
        or service_items is not None
        or bundle_items is not None
        or bundle_guests is not None
    )
    lines: list[PriceLine] = []
    discount = Decimal("0")
    selected_service_ids: set[int] = set()
    bundle_items_meta: list[dict] | None = None
    booking_items_meta: list[dict] | None = None
    service_items_meta: list[dict] | None = None
    effective_bundle_guests: int | None = None

    if not structured_mode:
        if not service or service.price is None or float(service.price) < 0:
            raise PricingError("Service price is invalid.")
        if guests < 1:
            raise PricingError("Guests must be at least one.")
        if pwd_senior_count + len(normalized_kids) > guests:
            raise PricingError("Combined PWD/Senior and Kids count cannot exceed total guests.")
        reference_zoo_id = service.zoo_id
        selected_service_ids.add(service.id)
        if bundle:
            if not bundle.is_active or bundle.zoo_id != service.zoo_id:
                raise PricingError("The selected bundle is unavailable for this service.")
            if callable(getattr(bundle, "applies_to_service", None)):
                if not bundle.applies_to_service(service.id):
                    raise PricingError("The selected bundle is not available for this service.")
            elif getattr(bundle, "service_id", None) and bundle.service_id != service.id:
                raise PricingError("The selected bundle is not available for this service.")
            if guests < bundle.min_guests or guests > bundle.max_guests:
                raise PricingError("Guest quantity is outside the selected bundle limits.")
            today = visit_date or date.today()
            if bundle.valid_from and today < bundle.valid_from:
                raise PricingError("The selected bundle is not active yet.")
            if bundle.valid_until and today > bundle.valid_until:
                raise PricingError("The selected bundle has expired.")

        if bundle:
            base_unit = Decimal(str(bundle.price))
            base_amount = base_unit
            bundle_discount = _discount(base_amount, bundle.discount_type, bundle.discount_value)
            lines.append(
                PriceLine(
                    bundle.name,
                    1,
                    _money(base_unit),
                    _money(bundle_discount),
                    _money(base_amount - bundle_discount),
                )
            )
        else:
            base_unit = Decimal(str(service.price))
            base_amount = base_unit * Decimal(str(guests))
            bundle_discount = Decimal("0")
            lines.append(
                PriceLine(
                    service.name,
                    guests,
                    _money(base_unit),
                    0.0,
                    _money(base_amount),
                )
            )

        net_base_amount = base_amount - bundle_discount
        subtotal = net_base_amount
        discount = bundle_discount
        total_guests = guests
    else:
        active_items = [
            (svc, int(qty))
            for svc, qty in (booking_items or [])
            if svc is not None and int(qty or 0) > 0
        ]
        active_services = [
            (svc, int(qty))
            for svc, qty in (service_items or [])
            if svc is not None and int(qty or 0) > 0
        ]
        if bundle_items is not None:
            active_bundles = [
                (b, int(qty))
                for b, qty in bundle_items
                if b is not None and int(qty or 0) > 0
            ]
        elif bundle is not None:
            single_bg = int(bundle_guests if bundle_guests is not None else 0)
            if single_bg < 1:
                raise PricingError("Bundle guest count must be at least 1.")
            active_bundles = [(bundle, single_bg)]
        else:
            active_bundles = []

        if not active_bundles and not active_items and not active_services:
            raise PricingError("Select a booking bundle, booking, or at least one service.")

        reference_zoo_id = (
            active_bundles[0][0].zoo_id
            if active_bundles
            else (
                active_items[0][0].zoo_id
                if active_items
                else (active_services[0][0].zoo_id if active_services else getattr(service, "zoo_id", None))
            )
        )

        today = visit_date or date.today()
        excluded_by_bundle: dict[int, str] = {}
        bundle_items_meta = []
        effective_bundle_guests = 0
        combined_choice_services = [s for s, _ in active_items] + [s for s, _ in active_services]

        for b, b_qty in active_bundles:
            if not b.is_active or (reference_zoo_id and b.zoo_id != reference_zoo_id):
                raise PricingError("One of the selected bundles is unavailable.")
            min_g = max(int(getattr(b, "min_guests", 1) or 1), 1)
            max_g = max(int(getattr(b, "max_guests", 50) or 50), min_g)
            if b_qty < min_g or b_qty > max_g:
                raise PricingError(
                    f"Guest quantity for '{b.name}' must be between {min_g} and {max_g}."
                )
            if b.valid_from and today < b.valid_from:
                raise PricingError(f"'{b.name}' is not active yet.")
            if b.valid_until and today > b.valid_until:
                raise PricingError(f"'{b.name}' has expired.")

            if combined_choice_services:
                if callable(getattr(b, "included_service_choice_ids", None)):
                    b_excluded = b.included_service_choice_ids(combined_choice_services)
                elif callable(getattr(b, "get_service_id_list", None)):
                    b_excluded = set(b.get_service_id_list())
                else:
                    sid = getattr(b, "service_id", None)
                    b_excluded = {sid} if sid else set()
                for ex_sid in b_excluded:
                    excluded_by_bundle.setdefault(int(ex_sid), b.name)

            effective_bundle_guests += b_qty
            bundle_unit = Decimal(str(b.price))
            bundle_discount = _discount(bundle_unit, b.discount_type, b.discount_value)
            discount += bundle_discount
            net_bundle = bundle_unit - bundle_discount
            lines.append(
                PriceLine(
                    f"{b.name} ({b_qty} guest{'s' if b_qty != 1 else ''})",
                    1,
                    _money(bundle_unit),
                    _money(bundle_discount),
                    _money(net_bundle),
                )
            )
            bundle_items_meta.append(
                {
                    "bundle_id": int(getattr(b, "id", 0) or 0),
                    "name": b.name,
                    "guests": int(b_qty),
                    "unit_price": _money(bundle_unit),
                    "discount": _money(bundle_discount),
                    "total": _money(net_bundle),
                }
            )

        if active_items and excluded_by_bundle:
            for svc, _ in active_items:
                if svc.id in excluded_by_bundle:
                    raise PricingError(
                        f"'{svc.name}' is already included in '{excluded_by_bundle[svc.id]}' and excluded from Booking Choices."
                    )

        if active_services and excluded_by_bundle:
            for svc, _ in active_services:
                if svc.id in excluded_by_bundle:
                    raise PricingError(
                        f"'{svc.name}' is already included in '{excluded_by_bundle[svc.id]}' and excluded from Select Services."
                    )

        booking_items_meta = []
        for svc, qty in active_items:
            if svc.price is None or float(svc.price) < 0:
                raise PricingError(f"Price for '{svc.name}' is invalid.")
            if reference_zoo_id and svc.zoo_id != reference_zoo_id:
                raise PricingError("All selected bookings must belong to the same park.")
            max_cap = max(int(getattr(svc, "max_guest_capacity", None) or 50), 1)
            if qty < 1 or qty > max_cap:
                raise PricingError(f"Guest quantity for '{svc.name}' must be between 1 and {max_cap}.")
            selected_service_ids.add(svc.id)
            unit_p = Decimal(str(svc.price))
            line_tot = unit_p * Decimal(str(qty))
            lines.append(
                PriceLine(
                    svc.name,
                    qty,
                    _money(unit_p),
                    0.0,
                    _money(line_tot),
                )
            )
            booking_items_meta.append(
                {
                    "service_id": int(svc.id),
                    "name": svc.name,
                    "guests": int(qty),
                    "unit_price": _money(unit_p),
                    "total": _money(line_tot),
                }
            )

        service_items_meta = []
        for svc, qty in active_services:
            if svc.id in selected_service_ids:
                raise PricingError(f"'{svc.name}' is already selected in Bookings.")
            if svc.price is None or float(svc.price) < 0:
                raise PricingError(f"Price for '{svc.name}' is invalid.")
            if reference_zoo_id and svc.zoo_id != reference_zoo_id:
                raise PricingError("All selected services must belong to the same park.")
            max_cap = max(int(getattr(svc, "max_guest_capacity", None) or 50), 1)
            if qty < 1 or qty > max_cap:
                raise PricingError(
                    f"Participating guests for '{svc.name}' must be between 1 and {max_cap}."
                )
            selected_service_ids.add(svc.id)
            unit_p = Decimal(str(svc.price))
            line_tot = unit_p * Decimal(str(qty))
            lines.append(
                PriceLine(
                    svc.name,
                    qty,
                    _money(unit_p),
                    0.0,
                    _money(line_tot),
                )
            )
            service_items_meta.append(
                {
                    "service_id": int(svc.id),
                    "name": svc.name,
                    "participating_guests": int(qty),
                    "unit_price": _money(unit_p),
                    "total": _money(line_tot),
                }
            )

        base_guests = effective_bundle_guests + sum(qty for _, qty in active_items)
        if base_guests > 0:
            total_guests = max(base_guests, max((qty for _, qty in active_services), default=0))
        else:
            total_guests = sum(qty for _, qty in active_services)
        if total_guests < 1:
            raise PricingError("Total guests must be at least one.")
        if pwd_senior_count + len(normalized_kids) > total_guests:
            raise PricingError("Combined PWD/Senior and Kids count cannot exceed total guests.")

        net_base_amount = sum(Decimal(str(line.total)) for line in lines)
        subtotal = net_base_amount

    per_guest_share = net_base_amount / Decimal(str(total_guests)) if total_guests > 0 else Decimal("0")

    pwd_senior_discount = Decimal("0")
    pwd_senior_info = None
    if pwd_senior_count > 0:
        pwd_senior_discount = min(
            subtotal,
            per_guest_share * Decimal(str(pwd_senior_count)) * Decimal(str(pwd_senior_rate)) / Decimal("100"),
        )
        discount += pwd_senior_discount
        subtotal -= pwd_senior_discount
        pwd_senior_info = {
            "applied": True,
            "count": int(pwd_senior_count),
            "rate_percent": float(pwd_senior_rate),
            "discount_amount": _money(pwd_senior_discount),
            "id_reference": (pwd_senior_id or "").strip(),
        }

    kids_discount = Decimal("0")
    kids_info = None
    if normalized_kids:
        for profile in normalized_kids:
            pct = Decimal(str(profile.get("discount_percent", 0) or 0))
            if pct > 0 and subtotal > 0:
                kid_disc = min(subtotal, per_guest_share * pct / Decimal("100"))
                kids_discount += kid_disc
                subtotal -= kid_disc
        discount += kids_discount
        kids_info = {
            "count": len(normalized_kids),
            "discount_amount": _money(kids_discount),
            "profiles": normalized_kids,
        }

    for add_on in add_ons or []:
        if (
            not add_on
            or add_on.id in selected_service_ids
            or (reference_zoo_id and add_on.zoo_id != reference_zoo_id)
            or add_on.price is None
            or float(add_on.price) < 0
        ):
            raise PricingError("An add-on service is invalid.")
        amount = Decimal(str(add_on.price))
        subtotal += amount
        lines.append(PriceLine(add_on.name, 1, _money(Decimal(str(add_on.price))), 0.0, _money(amount)))

    if promotion:
        if promotion.zoo_id not in {None, reference_zoo_id}:
            raise PricingError("Promotion does not belong to the selected zoo.")
        if not getattr(promotion, "is_active", True):
            raise PricingError("The selected promotion is inactive.")
        if promotion.valid_until:
            try:
                expiry_date = date.fromisoformat(str(promotion.valid_until))
            except ValueError as exc:
                raise PricingError("Promotion expiry is invalid.") from exc
            if (visit_date or date.today()) > expiry_date:
                raise PricingError("The selected promotion has expired.")
        if callable(getattr(promotion, "matches_selection", None)):
            promo_bundles = [b for b, _ in active_bundles] if structured_mode else ([bundle] if bundle else [])
            promo_services = (
                ([s for s, _ in active_items] + [s for s, _ in active_services] if structured_mode else ([service] if service else []))
                + list(add_ons or [])
            )
            ok_target, target_err = promotion.matches_selection(
                selected_bundles=promo_bundles,
                selected_services=promo_services,
            )
            if not ok_target:
                raise PricingError(target_err or "The selected promotion does not apply to this selection.")
        p_type = getattr(promotion, "effective_discount_type", promotion.discount_type or "percent")
        p_val = getattr(promotion, "effective_discount_value", float(promotion.discount_value or 0))
        promo_discount = _discount(subtotal, p_type, p_val)
        discount += promo_discount
        subtotal -= promo_discount

    loyalty_discount = Decimal("0")
    if loyalty_points:
        if loyalty_points < 0:
            raise PricingError("Loyalty points cannot be negative.")
        if not user:
            raise PricingError("A visitor account is required to redeem points.")
        account = LoyaltyAccount.query.filter_by(user_id=user.id).first()
        if not account or loyalty_points > account.balance:
            raise PricingError("Insufficient loyalty points.")
        try:
            loyalty_discount = Decimal(str(points_discount(loyalty_points)))
        except ValueError as exc:
            raise PricingError(str(exc)) from exc
        if loyalty_discount > subtotal:
            raise PricingError("Redeemed points cannot exceed the booking total.")

    total = subtotal - loyalty_discount
    if total < 0:
        raise PricingError("Final price cannot be negative.")
    pre_promotion_subtotal = sum(
        Decimal(str(line.unit_price)) * Decimal(str(line.quantity)) for line in lines
    )
    return PriceBreakdown(
        tuple(lines),
        _money(pre_promotion_subtotal),
        _money(discount),
        _money(loyalty_discount),
        _money(total),
        pwd_senior_discount=_money(pwd_senior_discount),
        kids_discount=_money(kids_discount),
        pwd_senior_info=pwd_senior_info,
        kids_info=kids_info,
        total_guests=(total_guests if structured_mode else None),
        bundle_guests=(effective_bundle_guests if structured_mode and effective_bundle_guests else None),
        bundle_items_info=(bundle_items_meta if structured_mode and bundle_items_meta else None),
        booking_items_info=(booking_items_meta if structured_mode else None),
        service_items_info=(service_items_meta if structured_mode and service_items_meta else None),
    )


def compute_admin_booking_pricing(
    form_data,
    *,
    service: Service | None,
    guests: int,
    amount_raw: str = "",
) -> tuple[float | None, dict | None]:
    """Calculate admin/staff booking amount and pricing_breakdown with PWD/Senior and Kids rules."""
    guest_opts = extract_guest_options(form_data, guests, allow_custom_pwd_rate=True)
    has_guest_meta = bool(guest_opts["pwd_senior_count"] or guest_opts["kid_profiles"])
    auto_calc = str(form_data.get("auto_calculate") or "").strip() == "1"

    pricing_breakdown = None
    computed_amount = None
    if service is not None:
        breakdown = calculate_booking_price(
            service=service,
            guests=guests,
            pwd_senior_count=guest_opts["pwd_senior_count"],
            pwd_senior_rate=guest_opts["pwd_senior_rate"],
            pwd_senior_id=guest_opts["pwd_senior_id"],
            kid_profiles=guest_opts["kid_profiles"],
        )
        pricing_breakdown = breakdown.as_dict()
        computed_amount = breakdown.total
    elif has_guest_meta:
        pricing_breakdown = {"currency": "PHP"}
        if guest_opts["pwd_senior_count"] > 0:
            pricing_breakdown["pwd_senior"] = {
                "applied": True,
                "count": int(guest_opts["pwd_senior_count"]),
                "rate_percent": float(guest_opts["pwd_senior_rate"]),
                "discount_amount": 0.0,
                "id_reference": guest_opts["pwd_senior_id"],
            }
        if guest_opts["kid_profiles"]:
            pricing_breakdown["kids"] = {
                "count": len(guest_opts["kid_profiles"]),
                "discount_amount": 0.0,
                "profiles": guest_opts["kid_profiles"],
            }

    final_amount = None
    cleaned_amount = (amount_raw or "").strip()
    if auto_calc and computed_amount is not None:
        final_amount = computed_amount
    elif cleaned_amount:
        try:
            final_amount = float(cleaned_amount)
        except ValueError as exc:
            raise PricingError("Amount must be a valid number.") from exc
        if final_amount < 0:
            raise PricingError("Amount cannot be negative.")
        if pricing_breakdown is not None and computed_amount is not None and abs(final_amount - computed_amount) > 0.01:
            pricing_breakdown["manual_override_amount"] = round(final_amount, 2)
    elif computed_amount is not None:
        final_amount = computed_amount

    return final_amount, pricing_breakdown
