from flask_sqlalchemy import SQLAlchemy
from datetime import datetime, timedelta
import json
from sqlalchemy import event, inspect as sqlalchemy_inspect
from werkzeug.security import generate_password_hash, check_password_hash

db = SQLAlchemy()

class User(db.Model):
    __tablename__ = 'users'
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(120), unique=True, nullable=False)
    username = db.Column(db.String(80), unique=True, nullable=True)
    password_hash = db.Column(db.String(256), nullable=False)
    role = db.Column(db.String(50), nullable=False, default='visitor') 
    full_name = db.Column(db.String(100))
    zoo_id = db.Column(db.Integer, db.ForeignKey('zoos.id', ondelete="CASCADE"), nullable=True)
    status = db.Column(db.String(20), nullable=False, default='active')  # active|suspended
    profile_image = db.Column(db.String(500), nullable=True)
    phone = db.Column(db.String(50), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    notification_prefs = db.Column(db.Text, nullable=True)  # JSON-encoded notification preferences

    zoo = db.relationship('Zoo', back_populates='users', lazy=True)
    bookings = db.relationship('Booking', foreign_keys='Booking.user_id', back_populates='user', lazy=True)
    assigned_bookings = db.relationship('Booking', foreign_keys='Booking.assigned_staff_user_id', back_populates='assigned_staff_user', lazy=True)
    booking_payments = db.relationship('BookingPayment', back_populates='payer', lazy=True)
    feedbacks = db.relationship('Feedback', back_populates='user', lazy=True)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

class Zoo(db.Model):
    __tablename__ = 'zoos'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    type = db.Column(db.String(50))
    location = db.Column(db.String(255))
    contact_phone = db.Column(db.String(40), nullable=True)
    description = db.Column(db.Text)
    image_url = db.Column(db.String(500))
    landing_map_title = db.Column(db.String(160), nullable=True)
    landing_map_description = db.Column(db.Text, nullable=True)
    landing_map_image_url = db.Column(db.String(500), nullable=True)
    landing_map_updated_at = db.Column(db.DateTime, nullable=True)
    landing_promo_title = db.Column(db.String(160), nullable=True)
    landing_promo_description = db.Column(db.Text, nullable=True)
    landing_promo_image_url = db.Column(db.String(500), nullable=True)
    cancellation_refund_hours = db.Column(db.Integer, nullable=False, default=24)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    
    animals = db.relationship('Animal', backref='zoo', lazy=True)
    services = db.relationship('Service', backref='zoo', lazy=True)
    users = db.relationship('User', back_populates='zoo', lazy=True)

    subscriptions = db.relationship('ZooSubscription', back_populates='zoo', lazy=True)
    admin_feedbacks = db.relationship('ZooAdminFeedback', back_populates='zoo', lazy=True)
    layout_config = db.relationship('ZooLayoutConfig', back_populates='zoo', uselist=False, cascade='all, delete-orphan', lazy=True)
    park_rules = db.relationship('ParkRule', back_populates='zoo', cascade='all, delete-orphan', lazy=True)

    zones = db.relationship('ZooZone', back_populates='zoo', lazy=True)
    staff_tasks = db.relationship('StaffTask', back_populates='zoo', lazy=True)


class EstablishmentType(db.Model):
    __tablename__ = 'establishment_types'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False, unique=True)
    description = db.Column(db.String(255), nullable=True)
    icon_class = db.Column(db.String(100), nullable=True, default='fa-solid fa-tree')
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)


class EstablishmentRegistration(db.Model):
    __tablename__ = 'establishment_registrations'
    id = db.Column(db.Integer, primary_key=True)
    establishment_name = db.Column(db.String(100), nullable=False)
    establishment_type = db.Column(db.String(50), nullable=False)
    location = db.Column(db.String(255), nullable=False)
    admin_full_name = db.Column(db.String(100), nullable=True)
    admin_email = db.Column(db.String(120), nullable=True)
    admin_phone = db.Column(db.String(40), nullable=True)
    admin_password_hash = db.Column(db.String(256), nullable=True)
    establishment_contact_name = db.Column(db.String(100), nullable=True)
    establishment_contact_email = db.Column(db.String(120), nullable=True)
    establishment_contact_phone = db.Column(db.String(40), nullable=True)
    acknowledgement_email_status = db.Column(db.String(20), nullable=False, default='pending')
    confirmation_email_status = db.Column(db.String(20), nullable=False, default='pending')
    business_permit_url = db.Column(db.String(800), nullable=True)
    wildlife_license_url = db.Column(db.String(800), nullable=True)
    proof_of_address_url = db.Column(db.String(800), nullable=True)
    representative_id_url = db.Column(db.String(800), nullable=True)
    status = db.Column(db.String(30), nullable=False, default='pending')
    zoo_id = db.Column(db.Integer, db.ForeignKey('zoos.id', ondelete='SET NULL'), nullable=True)
    approved_by = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    approved_at = db.Column(db.DateTime, nullable=True)
    rejected_by = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    rejected_at = db.Column(db.DateTime, nullable=True)
    rejection_note = db.Column(db.Text, nullable=True)
    reviewer_note = db.Column(db.Text, nullable=True)
    document_reviews = db.Column(db.JSON, nullable=False, default=dict)
    email_verification_token_hash = db.Column(db.String(128), nullable=True)
    email_verification_expires_at = db.Column(db.DateTime, nullable=True)
    email_verified_at = db.Column(db.DateTime, nullable=True)
    activation_token_hash = db.Column(db.String(128), nullable=True)
    activation_expires_at = db.Column(db.DateTime, nullable=True)
    resubmission_token_hash = db.Column(db.String(128), nullable=True)
    resubmission_expires_at = db.Column(db.DateTime, nullable=True)
    resubmitted_at = db.Column(db.DateTime, nullable=True)
    is_legacy_migration = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, nullable=True, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    zoo = db.relationship('Zoo', foreign_keys=[zoo_id], lazy=True)
    approver = db.relationship('User', foreign_keys=[approved_by], lazy=True)
    rejector = db.relationship('User', foreign_keys=[rejected_by], lazy=True)


class RegistrationEmailAttempt(db.Model):
    __tablename__ = 'registration_email_attempts'
    id = db.Column(db.Integer, primary_key=True)
    registration_id = db.Column(db.Integer, db.ForeignKey('establishment_registrations.id', ondelete='CASCADE'), nullable=False, index=True)
    recipient = db.Column(db.String(120), nullable=False)
    subject = db.Column(db.String(255), nullable=False, default="")
    body = db.Column(db.Text, nullable=False, default="")
    notification_type = db.Column(db.String(40), nullable=False)
    status = db.Column(db.String(20), nullable=False)
    error_message = db.Column(db.String(500), nullable=True)
    attempted_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    registration = db.relationship('EstablishmentRegistration', lazy=True)


class ZooLayoutConfig(db.Model):
    __tablename__ = 'zoo_layout_configs'
    id = db.Column(db.Integer, primary_key=True)
    zoo_id = db.Column(db.Integer, db.ForeignKey('zoos.id', ondelete='CASCADE'), nullable=False, unique=True)
    widget_visibility = db.Column(db.JSON, nullable=False, default=dict)
    widget_order = db.Column(db.JSON, nullable=False, default=list)
    layout_style = db.Column(db.String(20), nullable=False, default='grid')
    theme_variant = db.Column(db.String(30), nullable=False, default='light')
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    zoo = db.relationship('Zoo', back_populates='layout_config', lazy=True)


class ZooGraphConfig(db.Model):
    __tablename__ = 'zoo_graph_configs'
    id = db.Column(db.Integer, primary_key=True)
    zoo_id = db.Column(db.Integer, db.ForeignKey('zoos.id', ondelete='CASCADE'), nullable=False, index=True)
    name = db.Column(db.String(120), nullable=False)
    chart_type = db.Column(db.String(30), nullable=False, default='bar')
    data_source = db.Column(db.String(40), nullable=False, default='bookings')
    date_range = db.Column(db.String(20), nullable=False, default='last_6_months')
    group_by = db.Column(db.String(20), nullable=False, default='month')
    filters = db.Column(db.JSON, nullable=False, default=dict)
    is_visible = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    zoo = db.relationship('Zoo', lazy=True)


class ParkRule(db.Model):
    __tablename__ = 'park_rules'
    id = db.Column(db.Integer, primary_key=True)
    zoo_id = db.Column(db.Integer, db.ForeignKey('zoos.id', ondelete='CASCADE'), nullable=False, index=True)
    title = db.Column(db.String(160), nullable=False)
    description = db.Column(db.Text, nullable=False)
    display_order = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    zoo = db.relationship('Zoo', back_populates='park_rules', lazy=True)

class Animal(db.Model):
    __tablename__ = 'animals'
    id = db.Column(db.Integer, primary_key=True)
    zoo_id = db.Column(db.Integer, db.ForeignKey('zoos.id', ondelete="CASCADE"), nullable=False)
    zone_id = db.Column(db.Integer, db.ForeignKey('zoo_zones.id', ondelete='SET NULL'), nullable=True)
    name = db.Column(db.String(100), nullable=True)
    species = db.Column(db.String(100), nullable=False)
    habitat = db.Column(db.String(100))
    status = db.Column(db.String(50))
    description = db.Column(db.Text)
    image_url = db.Column(db.String(500))
    age = db.Column(db.String(50), nullable=True)
    fun_facts = db.Column(db.Text, nullable=True)

    zone = db.relationship('ZooZone', backref=db.backref('animals', lazy=True))

def _parse_inclusion_items(raw_text: str | None) -> list[str]:
    """Split line-separated or sentence-separated text into clean inclusion items."""
    raw = (raw_text or '').strip()
    if not raw:
        return []
    import re as _re
    lines = [line.strip().lstrip('•*- ').strip() for line in raw.splitlines() if line.strip()]
    if len(lines) > 1:
        return [line for line in lines if line]
    sentences = [part.strip() for part in _re.split(r'(?<=[.!])\s+', raw) if part.strip()]
    return sentences or [raw]


def _format_metric_number(value) -> str:
    """Format numeric age, height, or percentage cleanly without trailing '.0'."""
    if value is None or str(value).strip() == '':
        return ''
    try:
        num = float(value)
    except (TypeError, ValueError):
        return str(value).strip()
    if num.is_integer():
        return str(int(num))
    return f"{num:g}"


def _format_kid_profile(kp: dict, *, prefix: str) -> dict:
    """Format a kid age/height profile dict into structured display text and label."""
    age_str = _format_metric_number(kp.get('age'))
    age_text = f"Age {age_str}" if age_str else ""

    unit = (kp.get('height_unit') or 'ft').strip().lower()
    h_ft = kp.get('height_ft')
    h_cm = kp.get('height_cm')
    h_val = kp.get('height_value')
    ft_str = _format_metric_number(h_ft)
    cm_str = _format_metric_number(h_cm)
    val_str = _format_metric_number(h_val)

    if unit == 'cm' and cm_str:
        height_text = f"{cm_str} cm ({ft_str} ft)" if ft_str else f"{cm_str} cm"
    elif ft_str:
        height_text = f"{ft_str} ft"
    elif val_str:
        height_text = f"{val_str} {unit}"
    else:
        height_text = ""

    tier = (kp.get('tier') or '').strip()
    if tier == 'infant_free':
        tier_text = 'Free Entry'
    elif tier == 'kid_discount':
        tier_text = '50% Kid Rate'
    elif tier == 'kid_regular':
        tier_text = 'Regular Rate'
    else:
        tier_text = (kp.get('tier_label') or '').strip()

    metrics = ", ".join(part for part in (age_text, height_text) if part)
    label = f"{prefix}: {metrics}" if metrics else prefix
    if tier_text:
        label = f"{label} • {tier_text}"

    return {
        'age_str': age_str,
        'age_text': age_text,
        'height_text': height_text,
        'height_ft': h_ft,
        'tier_text': tier_text,
        'metrics': metrics,
        'label': label,
    }


class Service(db.Model):
    __tablename__ = 'services'
    id = db.Column(db.Integer, primary_key=True)
    zoo_id = db.Column(db.Integer, db.ForeignKey('zoos.id', ondelete="CASCADE"), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    price = db.Column(db.Float, nullable=False)
    category = db.Column(db.String(50), nullable=True)
    service_status = db.Column(db.String(30), nullable=True)
    max_guest_capacity = db.Column(db.Integer, nullable=False, default=50)
    description = db.Column(db.Text)
    image_url = db.Column(db.String(500))
    opening_time = db.Column(db.String(10), nullable=True, default='08:00')
    closing_time = db.Column(db.String(10), nullable=True, default='17:00')
    slot_duration_minutes = db.Column(db.Integer, nullable=True, default=60)
    daily_capacity = db.Column(db.Integer, nullable=True, default=50)
    slot_capacity = db.Column(db.Integer, nullable=True, default=15)
    catalog_type = db.Column(db.String(20), nullable=False, server_default='service', default='service')
    guest_rules = db.Column(db.JSON, nullable=True)
    bundles = db.relationship('BookingBundle', back_populates='service', cascade='all, delete-orphan', lazy=True)

    @property
    def is_booking_venue(self) -> bool:
        return (self.catalog_type or 'service').strip().lower() == 'booking'

    def get_kid_details(self) -> dict | None:
        rules = self.guest_rules if isinstance(self.guest_rules, dict) else {}
        kid_raw = rules.get('kids')
        if not isinstance(kid_raw, dict):
            return None
        formatted = _format_kid_profile(kid_raw, prefix='Kids Booking')
        result = dict(kid_raw)
        if formatted['metrics']:
            result['label'] = formatted['label']
        elif kid_raw.get('enabled'):
            result['label'] = 'Kids Booking (Age & Height Tiered)'
        else:
            return None
        return result

    def get_pwd_details(self) -> dict | None:
        rules = self.guest_rules if isinstance(self.guest_rules, dict) else {}
        pwd_raw = rules.get('pwd_senior')
        if not isinstance(pwd_raw, dict) or not pwd_raw.get('enabled'):
            return None
        rate_str = _format_metric_number(pwd_raw.get('rate_percent', 20)) or '20'
        result = dict(pwd_raw)
        result['label'] = f"PWD / Senior Citizen Discount ({rate_str}% Off)"
        return result

    def get_inclusion_items(self) -> list[str]:
        items: list[str] = []
        seen: set[str] = set()

        def _append_unique(text: str) -> None:
            cleaned = (text or '').strip()
            if not cleaned:
                return
            key = cleaned.lower()
            if key in seen:
                return
            seen.add(key)
            items.append(cleaned)

        kid_details = self.get_kid_details()
        if kid_details and kid_details.get('label'):
            _append_unique(kid_details['label'])

        pwd_details = self.get_pwd_details()
        if pwd_details and pwd_details.get('label'):
            _append_unique(pwd_details['label'])

        for line in _parse_inclusion_items(self.description):
            _append_unique(line)
        return items


class BookingBundle(db.Model):
    __tablename__ = 'booking_bundles'
    id = db.Column(db.Integer, primary_key=True)
    zoo_id = db.Column(db.Integer, db.ForeignKey('zoos.id', ondelete='CASCADE'), nullable=False, index=True)
    service_id = db.Column(db.Integer, db.ForeignKey('services.id', ondelete='CASCADE'), nullable=True, index=True)
    # service_ids stores a JSON list of service IDs for multi-service bundles.
    # Empty/null means the bundle applies to all services (same as service_id=None).
    service_ids = db.Column(db.Text, nullable=True)
    name = db.Column(db.String(100), nullable=False)
    description = db.Column(db.Text, nullable=True)
    eligibility = db.Column(db.String(255), nullable=True)
    min_guests = db.Column(db.Integer, nullable=False, default=1)
    max_guests = db.Column(db.Integer, nullable=False, default=50)
    price = db.Column(db.Float, nullable=False, default=0)
    discount_type = db.Column(db.String(20), nullable=False, default='none')
    discount_value = db.Column(db.Float, nullable=False, default=0)
    valid_from = db.Column(db.Date, nullable=True)
    valid_until = db.Column(db.Date, nullable=True)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    zoo = db.relationship('Zoo', lazy=True)
    service = db.relationship('Service', back_populates='bundles', lazy=True)

    def _parsed_bundle_config(self) -> dict:
        """Parse service_ids JSON into a normalized bundle config dict."""
        import json as _json
        if not self.service_ids:
            return {'services': [self.service_id] if self.service_id else [], 'bookings': []}
        try:
            parsed = _json.loads(self.service_ids)
            if isinstance(parsed, dict):
                return parsed
            if isinstance(parsed, list):
                return {'services': parsed, 'bookings': []}
        except (ValueError, TypeError):
            pass
        return {'services': [self.service_id] if self.service_id else [], 'bookings': []}

    def get_service_id_list(self) -> list:
        """Return the list of selected service IDs. Empty list = applies to all services."""
        ids = self._parsed_bundle_config().get('services') or []
        return [int(x) for x in ids if str(x).lstrip('-').isdigit()]

    def get_booking_inclusion_list(self) -> list[str]:
        """Return the list of selected booking passes/types included in this bundle."""
        items = self._parsed_bundle_config().get('bookings') or []
        return [str(x).strip() for x in items if str(x).strip()]

    def get_kid_details(self) -> dict | None:
        """Return stored kid age/height metadata for this bundle when Kids Pass is included."""
        cfg = self._parsed_bundle_config()
        bookings_l = [str(b).lower() for b in (cfg.get('bookings') or [])]
        if not any('kid' in b or 'child' in b for b in bookings_l):
            return None
        kid_raw = cfg.get('kid_details')
        if not isinstance(kid_raw, dict):
            return None
        formatted = _format_kid_profile(kid_raw, prefix='Kids Pass')
        if not formatted['metrics']:
            return None
        result = dict(kid_raw)
        result['label'] = formatted['label']
        return result

    def get_pwd_details(self) -> dict | None:
        """Return stored PWD/Senior rate metadata for this bundle when PWD/Senior Pass is included."""
        cfg = self._parsed_bundle_config()
        bookings_l = [str(b).lower() for b in (cfg.get('bookings') or [])]
        if not any('pwd' in b or 'senior' in b for b in bookings_l):
            return None
        pwd_raw = cfg.get('pwd_details')
        if not isinstance(pwd_raw, dict):
            return None
        rate_str = _format_metric_number(pwd_raw.get('rate_percent', 20)) or '20'
        result = dict(pwd_raw)
        result['label'] = f"PWD / Senior Citizen Pass ({rate_str}% Off)"
        return result

    def get_inclusion_items(self) -> list[str]:
        """Return bundle inclusion checklist lines including kid/PWD details and description lines."""
        items: list[str] = []
        seen: set[str] = set()

        def _append_unique(text: str) -> None:
            cleaned = (text or '').strip()
            if not cleaned:
                return
            key = cleaned.lower()
            if key in seen:
                return
            seen.add(key)
            items.append(cleaned)

        kid_details = self.get_kid_details()
        if kid_details and kid_details.get('label'):
            _append_unique(kid_details['label'])

        pwd_details = self.get_pwd_details()
        if pwd_details and pwd_details.get('label'):
            _append_unique(pwd_details['label'])

        for line in _parse_inclusion_items(self.description):
            _append_unique(line)
        return items

    def applies_to_service(self, service_id: int) -> bool:
        """True when this bundle covers the given service_id, or covers all services."""
        ids = self.get_service_id_list()
        return not ids or service_id in ids

    def included_service_choice_ids(self, services: list[Service]) -> set[int]:
        """Return IDs of individual Booking choices already covered by this bundle."""
        explicit_ids = set(self.get_service_id_list())
        booking_inclusions = [item.lower() for item in self.get_booking_inclusion_list()]
        matched: set[int] = set()
        for svc in services or []:
            if not svc:
                continue
            svc_id = getattr(svc, 'id', None)
            if svc_id in explicit_ids:
                matched.add(int(svc_id))
                continue
            svc_name = (getattr(svc, 'name', None) or '').lower()
            svc_cat = (getattr(svc, 'category', None) or '').lower()
            for inc in booking_inclusions:
                if inc == svc_name:
                    matched.add(int(svc_id))
                    break
                if 'adult' in inc and 'adult' in svc_name:
                    matched.add(int(svc_id))
                    break
                if ('kid' in inc or 'child' in inc) and ('kid' in svc_name or 'child' in svc_name):
                    matched.add(int(svc_id))
                    break
                if ('pwd' in inc or 'senior' in inc) and ('pwd' in svc_name or 'senior' in svc_name):
                    matched.add(int(svc_id))
                    break
                if 'guided tour' in inc and ('guided' in svc_name or 'guided tour' in svc_cat):
                    matched.add(int(svc_id))
                    break
                if 'vip' in inc and 'vip' in svc_name:
                    matched.add(int(svc_id))
                    break
                if 'park admission' in inc and ('admission' in svc_name or 'entrance' in svc_name):
                    matched.add(int(svc_id))
                    break
                if inc.startswith('event:'):
                    ev_part = inc.split('event:', 1)[1].strip()
                    if ev_part and ev_part in svc_name:
                        matched.add(int(svc_id))
                        break
        return matched

    def is_valid_today(self) -> bool:
        """True when today is within valid_from..valid_until (blank = no limit)."""
        from datetime import date as _date
        today = _date.today()
        if self.valid_from and today < self.valid_from:
            return False
        if self.valid_until and today > self.valid_until:
            return False
        return True

class Booking(db.Model):
    __tablename__ = 'bookings'
    # Keeping ID string specifically because the mock data has 'BK-1001' style IDs
    id = db.Column(db.String(20), primary_key=True)
    zoo_id = db.Column(db.Integer, db.ForeignKey('zoos.id', ondelete="CASCADE"), nullable=True)
    service_id = db.Column(db.Integer, db.ForeignKey('services.id', ondelete="CASCADE"), nullable=True)
    # New: true ownership. Existing databases need a one-time migration to add/backfill this column.
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete="CASCADE"), nullable=True)
    assigned_staff_user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete="CASCADE"), nullable=True)
    visitor_name = db.Column(db.String(100), nullable=False)
    service_name = db.Column(db.String(100))
    date = db.Column(db.String(20)) # Storing as string to match existing mock logic for simplicity
    time = db.Column(db.String(20))
    guests = db.Column(db.Integer)
    status = db.Column(db.String(50))
    amount = db.Column(db.Float)
    payment_status = db.Column(db.String(20), nullable=False, default='unpaid')  # unpaid|paid|refunded|failed
    bundle_id = db.Column(db.Integer, db.ForeignKey('booking_bundles.id', ondelete='SET NULL'), nullable=True)
    pricing_breakdown = db.Column(db.JSON, nullable=True)
    payment_reference = db.Column(db.String(100), nullable=True)
    paid_at = db.Column(db.DateTime, nullable=True)
    image_url = db.Column(db.String(500), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    zoo = db.relationship('Zoo', lazy=True)
    service = db.relationship('Service', lazy=True)
    user = db.relationship('User', foreign_keys=[user_id], back_populates='bookings', lazy=True)
    assigned_staff_user = db.relationship('User', foreign_keys=[assigned_staff_user_id], back_populates='assigned_bookings', lazy=True)
    payments = db.relationship('BookingPayment', back_populates='booking', cascade='all, delete-orphan', passive_deletes=True, lazy=True)
    tickets = db.relationship('BookingTicket', back_populates='booking', cascade='all, delete-orphan', passive_deletes=True, lazy=True)
    ticket_scans = db.relationship('BookingTicketScan', back_populates='booking', cascade='all, delete-orphan', passive_deletes=True, lazy=True)
    notifications = db.relationship('Notification', back_populates='booking', cascade='all, delete-orphan', passive_deletes=True, lazy=True)
    bundle = db.relationship('BookingBundle', lazy=True)

    @property
    def derived_status(self) -> str:
        st = (self.status or '').strip().lower()
        if st == 'cancelled':
            return 'Cancelled'
        if st == 'finished':
            return 'Finished'

        if getattr(self, '_is_checked_in', None) is not None:
            has_checked_in = bool(self._is_checked_in)
        else:
            has_checked_in = (
                any(getattr(s, 'result', '') == 'checked_in' for s in (self.ticket_scans or []))
                or any(getattr(t, 'status', '') == 'checked_in' for t in (self.tickets or []))
            )
        if has_checked_in:
            return 'Checked in'

        is_paid = (
            (self.payment_status or '').strip().lower() == 'paid'
            or any(getattr(p, 'status', '') == 'paid' for p in (self.payments or []))
        )
        if is_paid:
            return 'Paid'

        return 'Unpaid'

    @staticmethod
    def _fmt_metric(value) -> str:
        """Format numeric age or height cleanly without trailing '.0'."""
        return _format_metric_number(value)

    def get_inclusions_summary(self) -> dict:
        """Return structured kid profiles, PWD/Senior details, and package inclusions for UI display."""
        pb = self.pricing_breakdown if isinstance(self.pricing_breakdown, dict) else {}

        kids_list: list[dict] = []
        kids_meta = pb.get('kids') if isinstance(pb.get('kids'), dict) else {}
        for pos, kp in enumerate(kids_meta.get('profiles') or [], start=1):
            if not isinstance(kp, dict):
                continue
            idx = kp.get('index') or pos
            formatted = _format_kid_profile(kp, prefix=f"Kid #{idx}")
            age_str = formatted['age_str']
            h_ft = formatted['height_ft']
            if age_str and h_ft is not None:
                legacy_chip = f"Kid #{idx}: {age_str}y / {h_ft}ft"
            else:
                legacy_chip = f"Kid #{idx}: {formatted['metrics']}" if formatted['metrics'] else f"Kid #{idx}"

            kids_list.append({
                'index': idx,
                'age_text': formatted['age_text'],
                'height_text': formatted['height_text'],
                'tier_text': formatted['tier_text'],
                'label': formatted['label'],
                'legacy_chip': legacy_chip,
            })

        pwd_info = None
        pwd_meta = pb.get('pwd_senior') if isinstance(pb.get('pwd_senior'), dict) else {}
        pwd_count = int(pwd_meta.get('count') or 0)
        if pwd_count > 0:
            rate_val = pwd_meta.get('rate_percent', 20)
            rate_str = self._fmt_metric(rate_val) or '20'
            id_ref = (pwd_meta.get('id_reference') or '').strip()
            pwd_label = f"{pwd_count} PWD / Senior Citizen ({rate_str}% off)"
            if id_ref:
                pwd_label = f"{pwd_label} • ID: {id_ref}"
            pwd_info = {
                'count': pwd_count,
                'rate_percent': rate_val,
                'id_reference': id_ref,
                'label': pwd_label,
                'legacy_chip': f"{pwd_count} PWD/Senior ({rate_str}% off)",
            }

        package_inclusions: list[str] = []
        seen_inc: set[str] = set()

        def _add_inc(text: str) -> None:
            cleaned = (text or '').strip()
            if not cleaned:
                return
            key = cleaned.lower()
            if key in seen_inc:
                return
            seen_inc.add(key)
            package_inclusions.append(cleaned)

        bundle_items = pb.get('bundle_items') if isinstance(pb.get('bundle_items'), list) else []
        booking_items = pb.get('booking_items') if isinstance(pb.get('booking_items'), list) else []
        service_items = pb.get('service_items') if isinstance(pb.get('service_items'), list) else []
        pass_items = pb.get('passes') if isinstance(pb.get('passes'), list) else []
        has_structured = bool(bundle_items or booking_items or service_items or pass_items)

        if has_structured:
            for item in bundle_items:
                if isinstance(item, dict) and item.get('name'):
                    g_cnt = int(item.get('guests') or 1)
                    _add_inc(f"{item['name']} ({g_cnt} guest{'s' if g_cnt != 1 else ''})")
            for item in booking_items:
                if isinstance(item, dict) and item.get('name'):
                    g_cnt = int(item.get('guests') or 1)
                    _add_inc(f"{item['name']} ({g_cnt} guest{'s' if g_cnt != 1 else ''})")
            for item in service_items:
                if isinstance(item, dict) and item.get('name'):
                    g_cnt = int(item.get('participating_guests') or item.get('guests') or 1)
                    _add_inc(f"{item['name']} ({g_cnt} guest{'s' if g_cnt != 1 else ''})")
            for item in pass_items:
                if not isinstance(item, dict) or not item.get('name'):
                    continue
                try:
                    quantity = int(item.get('quantity') or 0)
                    unit_price = float(item.get('unit_price') or 0)
                    line_total = float(item.get('line_total') or 0)
                except (TypeError, ValueError):
                    continue
                if quantity > 0:
                    _add_inc(
                        f"{quantity} × {item['name']} "
                        f"(₱{unit_price:,.2f} each; ₱{line_total:,.2f} total)"
                    )

        if self.bundle:
            for bi in self.bundle.get_booking_inclusion_list():
                _add_inc(bi)
            for inc in self.bundle.get_inclusion_items():
                _add_inc(inc)

        if self.service:
            for inc in self.service.get_inclusion_items():
                _add_inc(inc)

        all_items = [k['label'] for k in kids_list]
        if pwd_info:
            all_items.append(pwd_info['label'])
        all_items.extend(package_inclusions)

        return {
            'kids': kids_list,
            'pwd_senior': pwd_info,
            'package_inclusions': package_inclusions,
            'items': all_items,
        }


class Notification(db.Model):
    __tablename__ = 'notifications'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    booking_id = db.Column(db.String(20), db.ForeignKey('bookings.id', ondelete='CASCADE'), nullable=True)
    notification_type = db.Column(db.String(40), nullable=False)
    message = db.Column(db.String(500), nullable=False)
    dedupe_key = db.Column(db.String(180), nullable=False, unique=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    read_at = db.Column(db.DateTime, nullable=True)

    user = db.relationship('User', lazy=True)
    booking = db.relationship('Booking', back_populates='notifications', lazy=True)


@event.listens_for(Booking, 'after_update')
def create_booking_confirmation_notification(mapper, connection, booking):
    status_history = sqlalchemy_inspect(booking).attrs.status.history
    if not status_history.has_changes() or (booking.status or '').lower() != 'confirmed' or not booking.user_id:
        return

    notification_table = Notification.__table__
    dedupe_key = f'booking-confirmed:{booking.id}'
    existing = connection.execute(
        db.select(notification_table.c.id).where(notification_table.c.dedupe_key == dedupe_key)
    ).first()
    if existing:
        return

    connection.execute(
        notification_table.insert().values(
            user_id=booking.user_id,
            booking_id=booking.id,
            notification_type='booking_confirmation',
            message=f'Booking confirmed: {booking.service_name} on {booking.date}.',
            dedupe_key=dedupe_key,
        )
    )


class BookingPayment(db.Model):
    __tablename__ = 'booking_payments'
    id = db.Column(db.Integer, primary_key=True)
    booking_id = db.Column(db.String(20), db.ForeignKey('bookings.id', ondelete="CASCADE"), nullable=False)
    payer_user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete="CASCADE"), nullable=True)
    amount = db.Column(db.Float, nullable=False)
    method = db.Column(db.String(30), nullable=False)  # card|gcash|cash_on_arrival
    status = db.Column(db.String(20), nullable=False, default='paid')  # paid|failed|refunded
    reference = db.Column(db.String(100), nullable=False, unique=True)
    provider = db.Column(db.String(50), nullable=False, default='simulated_gateway')
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    paid_at = db.Column(db.DateTime, nullable=True)
    provider_reference = db.Column(db.String(120), nullable=True)
    idempotency_key = db.Column(db.String(120), nullable=True, unique=True)
    failed_at = db.Column(db.DateTime, nullable=True)
    refunded_at = db.Column(db.DateTime, nullable=True)

    booking = db.relationship('Booking', back_populates='payments', lazy=True)
    payer = db.relationship('User', back_populates='booking_payments', lazy=True)


class UserLinkedAccount(db.Model):
    __tablename__ = 'user_linked_accounts'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete="CASCADE"), nullable=False, index=True)
    provider = db.Column(db.String(50), nullable=False)  # gcash | google | facebook
    account_identifier = db.Column(db.String(255), nullable=False)
    display_name = db.Column(db.String(100), nullable=True)
    linked_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    is_verified = db.Column(db.Boolean, nullable=False, default=True)

    __table_args__ = (
        db.UniqueConstraint('user_id', 'provider', name='uq_user_provider'),
    )

    user = db.relationship('User', backref=db.backref('linked_accounts', cascade='all, delete-orphan', lazy=True))


class Event(db.Model):
    __tablename__ = 'events'
    id = db.Column(db.Integer, primary_key=True)
    zoo_id = db.Column(db.Integer, db.ForeignKey('zoos.id', ondelete="CASCADE"), nullable=True)
    name = db.Column(db.String(150), nullable=False)
    type = db.Column(db.String(50))
    time = db.Column(db.String(50))
    location = db.Column(db.String(150))
    image_url = db.Column(db.String(500), nullable=True)

    zoo = db.relationship('Zoo', lazy=True)

    @property
    def banner_url(self):
        # Backwards-compatible alias used by visitor templates.
        return self.image_url

    @property
    def event_date(self):
        val = getattr(self, 'time', None) or ""
        if not val:
            return None
        import re
        from datetime import date
        m = re.search(r'(\d{4}-\d{2}-\d{2})', str(val))
        if m:
            try:
                return date.fromisoformat(m.group(1))
            except ValueError:
                return None
        return None

    @property
    def is_past(self):
        from datetime import date
        d = self.event_date
        if d:
            return d < date.today()
        return False

class Promotion(db.Model):
    __tablename__ = 'promotions'
    id = db.Column(db.Integer, primary_key=True)
    zoo_id = db.Column(db.Integer, db.ForeignKey('zoos.id', ondelete="CASCADE"), nullable=True)
    name = db.Column(db.String(100), nullable=False)
    code = db.Column(db.String(50), unique=True, nullable=False)
    promo_type = db.Column(db.String(50), nullable=True)  # Family|Group Tour|Student|Senior|Seasonal
    bundle_id = db.Column(db.Integer, db.ForeignKey('booking_bundles.id', ondelete='SET NULL'), nullable=True)
    booking_target = db.Column(db.String(160), nullable=True)  # bundle:<id> | booking_svc:<id> | booking:<label>
    service_id = db.Column(db.Integer, db.ForeignKey('services.id', ondelete='SET NULL'), nullable=True)
    country = db.Column(db.String(60), nullable=True, default='Philippines')
    discount = db.Column(db.String(20))
    discount_value = db.Column(db.Float, nullable=True, default=0.0)
    discount_type = db.Column(db.String(20), nullable=True, default='percent')  # fixed | percent
    valid_until = db.Column(db.String(20))
    image_url = db.Column(db.String(500), nullable=True)

    zoo = db.relationship('Zoo', lazy=True)
    bundle = db.relationship('BookingBundle', lazy=True)
    service = db.relationship('Service', lazy=True)

    @property
    def booking_target_value(self) -> str:
        raw = (self.booking_target or '').strip()
        if raw:
            return raw
        if self.bundle_id:
            return f'bundle:{self.bundle_id}'
        return ''

    @property
    def booking_target_label(self) -> str | None:
        raw = self.booking_target_value
        if not raw:
            return None
        if raw.startswith('bundle:'):
            if self.bundle:
                return f'Bundle: {self.bundle.name}'
            bid = raw.split(':', 1)[1].strip()
            if bid.isdigit():
                try:
                    b_obj = db.session.get(BookingBundle, int(bid))
                    if b_obj:
                        return f'Bundle: {b_obj.name}'
                except Exception:
                    pass
            return 'Selected Bundle'
        if raw.startswith('booking_svc:'):
            sid = raw.split(':', 1)[1].strip()
            if sid.isdigit():
                try:
                    svc = db.session.get(Service, int(sid))
                    if svc:
                        return svc.name
                except Exception:
                    pass
            return 'Selected Booking'
        if raw.startswith('booking:'):
            return raw.split(':', 1)[1].strip() or None
        return raw

    @property
    def service_target_label(self) -> str | None:
        if self.service:
            return self.service.name
        if self.service_id:
            try:
                svc = db.session.get(Service, int(self.service_id))
                if svc:
                    return svc.name
            except Exception:
                pass
        return None

    @property
    def has_booking_or_service_target(self) -> bool:
        return bool(self.bundle_id or (self.booking_target or '').strip() or self.service_id)

    @staticmethod
    def _booking_label_matches_service(label: str, svc: 'Service') -> bool:
        inc = (label or '').strip().lower()
        if not inc or not svc:
            return False
        svc_name = (getattr(svc, 'name', None) or '').lower()
        svc_cat = (getattr(svc, 'category', None) or '').lower()
        if inc in svc_name or svc_name in inc:
            return True
        if 'adult' in inc and 'adult' in svc_name:
            return True
        if ('kid' in inc or 'child' in inc) and ('kid' in svc_name or 'child' in svc_name):
            return True
        if ('pwd' in inc or 'senior' in inc) and ('pwd' in svc_name or 'senior' in svc_name):
            return True
        if 'tour' in inc and ('tour' in svc_name or 'tour' in svc_cat):
            return True
        if 'vip' in inc and ('vip' in svc_name or 'special' in svc_cat):
            return True
        if ('admission' in inc or 'entrance' in inc) and any(
            tok in svc_name for tok in ('admission', 'entrance', 'pass')
        ):
            return True
        if inc.startswith('event:'):
            ev_name = inc.split(':', 1)[1].strip()
            if ev_name and ev_name in svc_name:
                return True
        return False

    def matches_selection(
        self,
        *,
        selected_bundles: list['BookingBundle'] | None = None,
        selected_services: list['Service'] | None = None,
    ) -> tuple[bool, str | None]:
        raw_booking = self.booking_target_value
        target_service_id = int(self.service_id) if self.service_id else None
        if not raw_booking and not target_service_id:
            return True, None

        bundles = [b for b in (selected_bundles or []) if b is not None]
        services = [s for s in (selected_services or []) if s is not None]
        selected_bundle_ids = {int(b.id) for b in bundles if getattr(b, 'id', None)}
        selected_service_ids = {int(s.id) for s in services if getattr(s, 'id', None)}
        bundle_covered_svc_ids: set[int] = set()
        for b in bundles:
            if callable(getattr(b, 'get_service_id_list', None)):
                bundle_covered_svc_ids.update(int(x) for x in b.get_service_id_list())
            elif getattr(b, 'service_id', None):
                bundle_covered_svc_ids.add(int(b.service_id))

        booking_ok = False
        if raw_booking:
            if raw_booking.startswith('bundle:'):
                bid_str = raw_booking.split(':', 1)[1].strip()
                if bid_str.isdigit():
                    booking_ok = int(bid_str) in selected_bundle_ids
            elif raw_booking.startswith('booking_svc:'):
                sid_str = raw_booking.split(':', 1)[1].strip()
                if sid_str.isdigit():
                    sid_int = int(sid_str)
                    booking_ok = sid_int in selected_service_ids or sid_int in bundle_covered_svc_ids
            elif raw_booking.startswith('booking:'):
                label = raw_booking.split(':', 1)[1].strip()
                label_l = label.lower()
                for b in bundles:
                    if callable(getattr(b, 'get_booking_inclusion_list', None)):
                        if any(label_l == inc.lower() or label_l in inc.lower() for inc in b.get_booking_inclusion_list()):
                            booking_ok = True
                            break
                if not booking_ok:
                    booking_ok = any(self._booking_label_matches_service(label, svc) for svc in services)

        service_ok = False
        if target_service_id:
            service_ok = target_service_id in selected_service_ids or target_service_id in bundle_covered_svc_ids

        if raw_booking and target_service_id:
            if booking_ok or service_ok:
                return True, None
            b_lbl = self.booking_target_label or 'the required booking'
            s_lbl = self.service_target_label or 'the required service'
            return False, f"This promotion is only valid for {b_lbl} or {s_lbl}."
        if raw_booking:
            if booking_ok:
                return True, None
            b_lbl = self.booking_target_label or 'the selected booking'
            return False, f"This promotion is only valid for {b_lbl}."
        if target_service_id:
            if service_ok:
                return True, None
            s_lbl = self.service_target_label or 'the selected service'
            return False, f"This promotion is only valid for service '{s_lbl}'."
        return True, None

    @property
    def effective_discount_value(self):
        val = float(self.discount_value or 0.0)
        if val <= 0 and self.discount:
            import re
            m = re.search(r"(\d+(?:\.\d+)?)", str(self.discount))
            if m:
                return float(m.group(1))
        return val

    @property
    def effective_discount_type(self):
        dtype = (self.discount_type or 'percent').lower()
        if self.discount:
            text = str(self.discount).lower()
            if 'php' in text or '₱' in text:
                return 'fixed'
            elif '%' in text:
                return 'percent'
        return dtype

class Feedback(db.Model):
    __tablename__ = 'feedbacks'
    id = db.Column(db.Integer, primary_key=True)
    zoo_id = db.Column(db.Integer, db.ForeignKey('zoos.id', ondelete="CASCADE"), nullable=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete="CASCADE"), nullable=True)
    visitor_name = db.Column(db.String(100), nullable=False)
    rating = db.Column(db.Integer)
    comment = db.Column(db.Text)
    date = db.Column(db.String(20))
    created_at = db.Column(db.DateTime, nullable=True, default=datetime.utcnow)

    zoo = db.relationship('Zoo', lazy=True)
    user = db.relationship('User', back_populates='feedbacks', lazy=True)


class ZooZone(db.Model):
    __tablename__ = 'zoo_zones'
    id = db.Column(db.Integer, primary_key=True)
    zoo_id = db.Column(db.Integer, db.ForeignKey('zoos.id', ondelete="CASCADE"), nullable=False)
    name = db.Column(db.String(120), nullable=False)
    description = db.Column(db.Text, nullable=True)
    map_image_url = db.Column(db.String(500), nullable=True)
    image_urls_json = db.Column(db.Text, nullable=True)
    panorama_360_url = db.Column(db.String(800), nullable=True)
    position_x = db.Column(db.Float, nullable=True)
    position_y = db.Column(db.Float, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    zoo = db.relationship('Zoo', back_populates='zones', lazy=True)

    @property
    def image_urls(self) -> list[str]:
        """Return visitor-facing zone photos while tolerating legacy rows."""
        if not self.image_urls_json:
            return []
        try:
            values = json.loads(self.image_urls_json)
        except (TypeError, ValueError, json.JSONDecodeError):
            return []
        if not isinstance(values, list):
            return []
        return [str(value) for value in values if isinstance(value, str) and value.strip()]

    @image_urls.setter
    def image_urls(self, values: list[str]) -> None:
        self.image_urls_json = json.dumps(
            [str(value) for value in values if isinstance(value, str) and value.strip()]
        )


class StaffTask(db.Model):
    __tablename__ = 'staff_tasks'
    id = db.Column(db.Integer, primary_key=True)
    zoo_id = db.Column(db.Integer, db.ForeignKey('zoos.id', ondelete="CASCADE"), nullable=False)
    assigned_to_user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete="CASCADE"), nullable=True)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, nullable=True)
    due_date = db.Column(db.Date, nullable=True)
    status = db.Column(db.String(20), nullable=False, default='pending')  # pending|in_progress|done
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    zoo = db.relationship('Zoo', back_populates='staff_tasks', lazy=True)
    assigned_to_user = db.relationship('User', lazy=True)


class SubscriptionPlan(db.Model):
    __tablename__ = 'subscription_plans'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(50), nullable=False, unique=True)  # Standard/Pro
    price = db.Column(db.Float, nullable=False)
    duration = db.Column(db.String(10), nullable=False)  # monthly|yearly|days|weeks|months
    duration_value = db.Column(db.Integer, nullable=False, default=1)
    duration_months = db.Column(db.Integer, nullable=False)
    features = db.Column(db.Text, nullable=True)
    limits = db.Column(db.Text, nullable=True)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    # tier_level: 0=free/basic, 1=standard, 2=pro/advanced
    tier_level = db.Column(db.Integer, nullable=False, default=1)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    subscriptions = db.relationship('ZooSubscription', back_populates='plan', lazy=True)


class ZooSubscription(db.Model):
    __tablename__ = 'zoo_subscriptions'
    id = db.Column(db.Integer, primary_key=True)
    zoo_id = db.Column(db.Integer, db.ForeignKey('zoos.id', ondelete="CASCADE"), nullable=False)
    plan_id = db.Column(db.Integer, db.ForeignKey('subscription_plans.id', ondelete="CASCADE"), nullable=False)
    start_date = db.Column(db.DateTime, nullable=False)
    end_date = db.Column(db.DateTime, nullable=False)
    status = db.Column(db.String(20), nullable=False, default='active')  # active|expired|pending
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    zoo = db.relationship('Zoo', back_populates='subscriptions', lazy=True)
    plan = db.relationship('SubscriptionPlan', back_populates='subscriptions', lazy=True)
    payments = db.relationship('SubscriptionPayment', back_populates='subscription', lazy=True)

    def refresh_status(self, now: datetime | None = None):
        now = now or datetime.utcnow()
        if self.status == 'pending':
            return  # pending stays pending until Super Admin approves
        self.status = 'active' if self.end_date >= now else 'expired'


class SubscriptionPayment(db.Model):
    __tablename__ = 'subscription_payments'
    id = db.Column(db.Integer, primary_key=True)
    subscription_id = db.Column(db.Integer, db.ForeignKey('zoo_subscriptions.id', ondelete="CASCADE"), nullable=False)
    amount = db.Column(db.Float, nullable=False)
    paid_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    period_start = db.Column(db.DateTime, nullable=True)
    period_end = db.Column(db.DateTime, nullable=True)
    reference = db.Column(db.String(100), nullable=True)
    payment_method = db.Column(db.String(50), nullable=True)
    status = db.Column(db.String(20), nullable=False, default='paid')  # paid|refunded|failed

    subscription = db.relationship('ZooSubscription', back_populates='payments', lazy=True)


class ZooAdminFeedback(db.Model):
    __tablename__ = 'zoo_admin_feedback'
    id = db.Column(db.Integer, primary_key=True)
    zoo_id = db.Column(db.Integer, db.ForeignKey('zoos.id', ondelete="CASCADE"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete="CASCADE"), nullable=True)
    category = db.Column(db.String(50), nullable=False)  # Features|Support
    rating = db.Column(db.Integer, nullable=False)
    comment = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    zoo = db.relationship('Zoo', back_populates='admin_feedbacks', lazy=True)
    user = db.relationship('User', lazy=True)
    replies = db.relationship('ZooAdminFeedbackReply', back_populates='feedback', lazy=True)


class ZooAdminFeedbackReply(db.Model):
    __tablename__ = 'zoo_admin_feedback_replies'
    id = db.Column(db.Integer, primary_key=True)
    feedback_id = db.Column(db.Integer, db.ForeignKey('zoo_admin_feedback.id', ondelete="CASCADE"), nullable=False)
    admin_user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete="CASCADE"), nullable=True)
    reply_text = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    feedback = db.relationship('ZooAdminFeedback', back_populates='replies', lazy=True)
    admin_user = db.relationship('User', lazy=True)


class TriviaQuestion(db.Model):
    __tablename__ = 'trivia_questions'
    id = db.Column(db.Integer, primary_key=True)
    zoo_id = db.Column(db.Integer, db.ForeignKey('zoos.id', ondelete='CASCADE'), nullable=True)  # None = platform-wide
    animal_id = db.Column(db.Integer, db.ForeignKey('animals.id', ondelete='SET NULL'), nullable=True)
    category = db.Column(db.String(80), nullable=False, default='General Wildlife')  # General Wildlife, Habitats, Diets, Conservation
    difficulty = db.Column(db.String(20), nullable=False, default='medium')  # easy, medium, hard
    question = db.Column(db.Text, nullable=False)
    options = db.Column(db.JSON, nullable=False)  # ["Option A", "Option B", "Option C", "Option D"]
    correct_option_index = db.Column(db.Integer, nullable=False, default=0)
    explanation = db.Column(db.Text, nullable=True)
    points_reward = db.Column(db.Integer, nullable=False, default=15)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    zoo = db.relationship('Zoo', lazy=True)
    animal = db.relationship('Animal', lazy=True)


class VisitorTriviaLog(db.Model):
    __tablename__ = 'visitor_trivia_logs'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    question_id = db.Column(db.Integer, db.ForeignKey('trivia_questions.id', ondelete='CASCADE'), nullable=False, index=True)
    selected_option = db.Column(db.Integer, nullable=False)
    is_correct = db.Column(db.Boolean, nullable=False)
    points_awarded = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    user = db.relationship('User', lazy=True)
    question = db.relationship('TriviaQuestion', lazy=True)


class VisitorBadge(db.Model):
    __tablename__ = 'visitor_badges'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    badge_key = db.Column(db.String(50), nullable=False)
    badge_name = db.Column(db.String(100), nullable=False)
    badge_description = db.Column(db.String(255), nullable=True)
    badge_icon = db.Column(db.String(80), nullable=False, default='fa-solid fa-medal')
    unlocked_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    user = db.relationship('User', lazy=True)


class LoyaltyAccount(db.Model):
    __tablename__ = 'loyalty_accounts'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, unique=True)
    balance = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    user = db.relationship('User', lazy=True)
    transactions = db.relationship('LoyaltyTransaction', back_populates='account', cascade='all, delete-orphan', lazy=True)


class LoyaltyTransaction(db.Model):
    __tablename__ = 'loyalty_transactions'
    id = db.Column(db.Integer, primary_key=True)
    account_id = db.Column(db.Integer, db.ForeignKey('loyalty_accounts.id', ondelete='CASCADE'), nullable=False, index=True)
    points = db.Column(db.Integer, nullable=False)
    transaction_type = db.Column(db.String(20), nullable=False)  # earn|redeem|adjust|reverse
    description = db.Column(db.String(255), nullable=False)
    booking_id = db.Column(db.String(20), db.ForeignKey('bookings.id', ondelete='SET NULL'), nullable=True)
    expires_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    account = db.relationship('LoyaltyAccount', back_populates='transactions', lazy=True)
    booking = db.relationship('Booking', lazy=True)


class LoyaltySetting(db.Model):
    __tablename__ = 'loyalty_settings'
    id = db.Column(db.Integer, primary_key=True)
    points_per_currency = db.Column(db.Float, nullable=False, default=1.0)
    minimum_redemption_points = db.Column(db.Integer, nullable=False, default=100)
    currency_per_point = db.Column(db.Float, nullable=False, default=0.01)
    maximum_redemption_percent = db.Column(db.Float, nullable=False, default=50.0)
    expiration_days = db.Column(db.Integer, nullable=True)
    trivia_enabled = db.Column(db.Boolean, nullable=False, default=True)
    booking_enabled = db.Column(db.Boolean, nullable=False, default=True)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class BookingTicket(db.Model):
    __tablename__ = 'booking_tickets'
    id = db.Column(db.Integer, primary_key=True)
    booking_id = db.Column(db.String(20), db.ForeignKey('bookings.id', ondelete='CASCADE'), nullable=False, unique=True)
    token_hash = db.Column(db.String(128), nullable=False, unique=True)
    token_payload = db.Column(db.String(300), nullable=False, unique=True)
    status = db.Column(db.String(20), nullable=False, default='issued')  # issued|checked_in|cancelled
    checked_in_at = db.Column(db.DateTime, nullable=True)
    checked_in_by = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    booking = db.relationship('Booking', back_populates='tickets', lazy=True)
    checker = db.relationship('User', lazy=True)


class BookingTicketScan(db.Model):
    __tablename__ = 'booking_ticket_scans'
    id = db.Column(db.Integer, primary_key=True)
    ticket_id = db.Column(db.Integer, db.ForeignKey('booking_tickets.id', ondelete='CASCADE'), nullable=True, index=True)
    booking_id = db.Column(db.String(20), db.ForeignKey('bookings.id', ondelete='SET NULL'), nullable=True, index=True)
    staff_user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    zoo_id = db.Column(db.Integer, db.ForeignKey('zoos.id', ondelete='CASCADE'), nullable=False, index=True)
    result = db.Column(db.String(30), nullable=False)  # checked_in|rejected|reversal
    reason = db.Column(db.String(255), nullable=True)
    scanned_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    ticket = db.relationship('BookingTicket', lazy=True)
    booking = db.relationship('Booking', back_populates='ticket_scans', lazy=True)
    staff_user = db.relationship('User', lazy=True)
    zoo = db.relationship('Zoo', lazy=True)


class SystemSetting(db.Model):
    __tablename__ = 'system_settings'
    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(100), unique=True, nullable=False, index=True)
    value = db.Column(db.Text, nullable=False)
    description = db.Column(db.String(255), nullable=True)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
