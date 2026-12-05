from __future__ import annotations

import os

import secrets

import json

import hashlib

from datetime import datetime, timedelta

from flask import Blueprint, current_app, render_template, redirect, url_for, request, flash, session, send_file, abort

from io import BytesIO

from urllib.request import urlopen

from sqlalchemy import case, or_

from werkzeug.utils import secure_filename

from services.storage import save_uploaded_image as _save_uploaded_image

from models import (

    db,

    Zoo,

    User,

    EstablishmentRegistration,

    Booking,

    Feedback,

    SubscriptionPlan,

    ZooSubscription,

    SubscriptionPayment,

    ZooAdminFeedback,

    ZooAdminFeedbackReply,

    EstablishmentType,

    LoyaltySetting,

    RegistrationEmailAttempt,
    SystemSetting,
)

from services import (

    SubscriptionValidationError,

    cancel_zoo_subscription,

    change_zoo_subscription_plan,

    renew_zoo_subscription,

    approve_pending_subscription,

    set_zoo_free_tier_duration,

)

from services.auth_guard import require_role_guard

from services.subscription_catalog import infer_tier_level, plan_context, resolve_tier_level, sort_plans, tier_label
from services.facility_scope import assigned_facility_ids

from services.registration_notifications import (

    send_registration_approved,

    send_registration_rejected,

    send_establishment_confirmation,

    send_registration_resubmission,

    send_registration_email_verification,

)

from services.zoo_notifications import notify_zoo_team

admin_bp = Blueprint("zootique_admin", __name__)

DOCUMENT_FIELDS = {

    "business_permit": ("Business/Establishment Permit", "business_permit_url"),

    "wildlife_license": ("Zoo or Wildlife Exhibition License", "wildlife_license_url"),

    "proof_of_address": ("Proof of Address", "proof_of_address_url"),

    "representative_id": ("Authorized Representative ID", "representative_id_url"),

}

@admin_bp.before_request

def require_admin_csrf():

    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:

        expected = session.get("_csrf_token")

        provided = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")

        if not expected or not provided or not secrets.compare_digest(str(expected), str(provided)):

            abort(400, description="Invalid or missing CSRF token.")

@admin_bp.route('/loyalty-settings', methods=['GET', 'POST'])

def loyalty_settings():

    setting = LoyaltySetting.query.first()

    if not setting:

        setting = LoyaltySetting()

        db.session.add(setting)

        db.session.flush()

    if request.method == 'POST':

        try:

            setting.points_per_currency = float(request.form.get('points_per_currency', '1'))

            setting.minimum_redemption_points = int(request.form.get('minimum_redemption_points', '100'))

            setting.currency_per_point = float(request.form.get('currency_per_point', '0.01'))

            setting.maximum_redemption_percent = float(request.form.get('maximum_redemption_percent', '50'))

            setting.expiration_days = request.form.get('expiration_days', type=int)

            setting.trivia_enabled = bool(request.form.get('trivia_enabled'))

            setting.booking_enabled = bool(request.form.get('booking_enabled'))

            if setting.points_per_currency < 0 or setting.minimum_redemption_points < 1 or setting.currency_per_point <= 0 or not 0 < setting.maximum_redemption_percent <= 100:

                raise ValueError('Loyalty values are outside the allowed range.')

            db.session.commit()

            flash('Loyalty conversion settings saved.', 'success')

        except (TypeError, ValueError) as exc:

            db.session.rollback()

            flash(str(exc), 'error')

    return render_template('zootique_admin/loyalty_settings.html', setting=setting)

@admin_bp.before_request

def require_zootique_admin():

    result = require_role_guard(expected_role='zootique_admin', login_module='zootique_admin')

    if result is not None:

        return result

from services.layout_config import (

    WIDGET_CATALOG,

    build_zoo_dashboard_widget_map,

    get_layout_config_for_zoo,

    order_dashboard_widgets,

    save_layout_config,

)

def _month_start(dt: datetime) -> datetime:

    return dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

def _next_month_start(dt: datetime) -> datetime:

    year = dt.year + (1 if dt.month == 12 else 0)

    month = 1 if dt.month == 12 else (dt.month + 1)

    return dt.replace(year=year, month=month, day=1, hour=0, minute=0, second=0, microsecond=0)

def _parse_date_yyyy_mm_dd(value: str | None) -> datetime | None:

    if not value:

        return None

    try:

        return datetime.strptime(value, '%Y-%m-%d')

    except ValueError:

        return None

def _current_user() -> User | None:
    auth_by_role = session.get('auth_by_role')
    user_id = None
    if isinstance(auth_by_role, dict) and 'zootique_admin' in auth_by_role:
        st = auth_by_role.get('zootique_admin')
        if isinstance(st, dict):
            user_id = st.get('user_id')
    if not user_id:
        user_id = session.get('user_id')
    if not user_id:
        return None
    try:
        user_id_int = int(user_id)
    except (TypeError, ValueError):
        return None
    return db.session.get(User, user_id_int)

@admin_bp.get("/")

def dashboard():

    now = datetime.utcnow()

    month_start = _month_start(now)

    month_end = _next_month_start(now)

    assigned_ids = assigned_facility_ids()
    total_zoos = len(assigned_ids)

    zoos_new_this_month = (

        db.session.query(db.func.count(Zoo.id))

        .filter(Zoo.id.in_(assigned_ids) if assigned_ids else db.text('FALSE'))
        .filter(Zoo.created_at >= month_start)

        .filter(Zoo.created_at < month_end)

        .scalar()

        or 0

    )

    # Count active/expired per zoo (deduplicated — one record per zoo based on best subscription)
    _all_zoo_subs = (
        db.session.query(ZooSubscription)
        .filter(
            ZooSubscription.zoo_id.in_(assigned_ids)
            if assigned_ids
            else db.text('FALSE')
        )
        .order_by(ZooSubscription.zoo_id.asc(), ZooSubscription.end_date.desc())
        .all()
    )
    _subs_by_zoo: dict = {}
    for _s in _all_zoo_subs:
        if _s.zoo_id not in _subs_by_zoo:
            _subs_by_zoo[_s.zoo_id] = _s
        elif _s.status == 'active' and _s.end_date >= now:
            # Prefer active over any previously-seen record for this zoo
            _subs_by_zoo[_s.zoo_id] = _s

    active_subs = sum(1 for _s in _subs_by_zoo.values() if _s.status == 'active' and _s.end_date >= now)
    expired_subs = sum(1 for _s in _subs_by_zoo.values() if not (_s.status == 'active' and _s.end_date >= now) and _s.status != 'pending')
    total_subs = len(_subs_by_zoo)

    subs_health_pct = int(round((active_subs / total_subs) * 100)) if total_subs else 0

    # New Zoo Registrations (last 6 months)

    reg_bars = []

    cursor = _month_start(now) - timedelta(days=5 * 30)

    cursor = _month_start(cursor)

    for _ in range(6):

        start = _month_start(cursor)

        end = _next_month_start(start)

        count = (

            db.session.query(db.func.count(Zoo.id))

            .filter(Zoo.id.in_(assigned_ids) if assigned_ids else db.text('FALSE'))
            .filter(Zoo.created_at >= start)

            .filter(Zoo.created_at < end)

            .scalar()

            or 0

        )

        reg_bars.append({

            'label': start.strftime('%b'),

            'count': int(count),

        })

        cursor = end

    max_reg = max([b['count'] for b in reg_bars], default=0) or 1

    for b in reg_bars:

        b['pct'] = int((b['count'] / max_reg) * 100)

    # Zoo Performance & Subscriptions

    zoo_rows = (
        db.session.query(Zoo.id, Zoo.name)
        .filter(Zoo.id.in_(assigned_ids) if assigned_ids else db.text('FALSE'))
        .order_by(Zoo.name.asc())
        .all()
    )

    zoo_ids = [zid for zid, _ in zoo_rows]

    # Active subscriptions per zoo (latest active subscription)

    active_sub_rows = (

        db.session.query(ZooSubscription)

        .filter(ZooSubscription.zoo_id.in_(zoo_ids) if zoo_ids else db.text('FALSE'))

        .filter(ZooSubscription.end_date >= now)

        .order_by(ZooSubscription.zoo_id.asc(), ZooSubscription.end_date.desc())

        .all()

    )

    tier_by_zoo: dict[int, str] = {}

    sub_monthly_by_zoo: dict[int, float] = {}

    tier_counts: dict[str, int] = {}

    tier_revenue: dict[str, float] = {}

    for s in active_sub_rows:

        if s.zoo_id not in tier_by_zoo:

            plan_name = s.plan.name if s.plan else 'Standard'

            tier_by_zoo[s.zoo_id] = plan_name

            dur = max(int(getattr(s.plan, 'duration_months', 1) or 1), 1)

            latest_payment = (
                SubscriptionPayment.query
                .join(ZooSubscription, SubscriptionPayment.subscription_id == ZooSubscription.id)
                .filter(ZooSubscription.zoo_id == s.zoo_id)
                .filter(SubscriptionPayment.status == 'paid')
                .order_by(SubscriptionPayment.paid_at.desc())
                .first()
            )
            plan_price = float(getattr(s.plan, 'price', 0.0) or 0.0)
            payment_amount = float(latest_payment.amount) if (latest_payment and latest_payment.amount) else 0.0
            price = plan_price

            monthly_val = price / dur

            sub_monthly_by_zoo[s.zoo_id] = monthly_val

            tier_counts[plan_name] = tier_counts.get(plan_name, 0) + 1

            tier_revenue[plan_name] = tier_revenue.get(plan_name, 0.0) + monthly_val

    # MRR = total paid payments for the current calendar month
    mrr_total_from_payments = (
        db.session.query(db.func.coalesce(db.func.sum(SubscriptionPayment.amount), 0.0))
        .filter(SubscriptionPayment.paid_at >= month_start)
        .filter(SubscriptionPayment.paid_at < month_end)
        .filter(SubscriptionPayment.status == 'paid')
        .scalar()
        or 0.0
    )
    mrr_total = float(mrr_total_from_payments) if mrr_total_from_payments > 0 else sum(sub_monthly_by_zoo.values())

    # Monthly subscription revenue = current month's paid total (same as mrr_total above)
    monthly_revenue = float(mrr_total)

    # All-time subscription payments per zoo

    all_time_rev_rows = (

        db.session.query(

            ZooSubscription.zoo_id,

            db.func.coalesce(db.func.sum(SubscriptionPayment.amount), 0.0).label('total'),

        )

        .join(SubscriptionPayment, SubscriptionPayment.subscription_id == ZooSubscription.id)

        .filter(SubscriptionPayment.status == 'paid')

        .group_by(ZooSubscription.zoo_id)

        .all()

    )

    all_time_by_zoo = {int(zid): float(total or 0.0) for zid, total in all_time_rev_rows}

    # Ratings

    rating_rows = (

        db.session.query(

            Feedback.zoo_id,

            db.func.avg(Feedback.rating).label('avg_rating'),

            db.func.count(Feedback.id).label('rating_count'),

        )

        .filter(Feedback.zoo_id.isnot(None))

        .group_by(Feedback.zoo_id)

        .all()

    )

    rating_by_zoo: dict[int, dict] = {

        int(r.zoo_id): {

            'avg': float(r.avg_rating) if r.avg_rating is not None else None,

            'count': int(r.rating_count or 0),

        }

        for r in rating_rows

        if r.zoo_id is not None

    }

    zoo_performance = []

    for zoo_id, zoo_name in zoo_rows:

        # Zoo's revenue contribution: monthly subscription rate or all-time if no active plan

        monthly_contrib = sub_monthly_by_zoo.get(int(zoo_id), 0.0)

        total_paid = all_time_by_zoo.get(int(zoo_id), 0.0)

        rev = monthly_contrib if monthly_contrib > 0 else total_paid

        rating_info = rating_by_zoo.get(int(zoo_id), {'avg': None, 'count': 0})

        zoo_performance.append(

            {

                'zoo_id': int(zoo_id),

                'zoo_name': zoo_name,

                'tier': tier_by_zoo.get(int(zoo_id), '—'),

                'avg_rating': rating_info.get('avg'),

                'rating_count': rating_info.get('count', 0),

                'revenue': rev,

                'total_paid': total_paid,

                'monthly_rate': monthly_contrib,

            }

        )

    zoo_performance.sort(key=lambda r: (r['revenue'], (r['avg_rating'] or 0.0)), reverse=True)

    zoo_performance = zoo_performance[:5]

    arpu = (monthly_revenue / active_subs) if active_subs else 0.0

    tier_breakdown = [

        {

            'name': name,

            'count': count,

            'revenue': tier_revenue.get(name, 0.0),

            'pct': int(round((tier_revenue.get(name, 0.0) / mrr_total) * 100)) if mrr_total else 0,

        }

        for name, count in sorted(tier_counts.items(), key=lambda x: tier_revenue.get(x[0], 0.0), reverse=True)

    ]

    stats = {

        'total_zoos': int(total_zoos),

        'zoos_new_this_month': int(zoos_new_this_month),

        'active_subscriptions': int(active_subs),

        'expired_subscriptions': int(expired_subs),

        'subs_health_pct': int(subs_health_pct),

        'monthly_revenue': float(monthly_revenue),

        'mrr': float(mrr_total),

        'arpu': float(arpu),

        'tier_breakdown': tier_breakdown,

    }

    return render_template(

        "zootique_admin/dashboard.html",

        stats=stats,

        reg_bars=reg_bars,

        zoo_performance=zoo_performance,

    )

@admin_bp.get('/registrations')

def registrations():

    status = (request.args.get('status') or 'pending').strip().lower()

    if status == 'legacy':

        return redirect(url_for('zootique_admin.registrations', status='approved'))

    allowed_statuses = {'pending', 'approved', 'rejected', 'all'}

    if status not in allowed_statuses:

        status = 'pending'

    query = EstablishmentRegistration.query

    if status == 'approved':
        assigned_ids = assigned_facility_ids()
        query = query.filter(
            or_(
                EstablishmentRegistration.status.in_(['approved', 'approved_legacy']),
                EstablishmentRegistration.is_legacy_migration.is_(True),
            ),
            EstablishmentRegistration.zoo_id.in_(assigned_ids)
            if assigned_ids
            else db.text('FALSE'),
        )

    elif status != 'all':

        query = query.filter_by(status=status, is_legacy_migration=False)

    registrations = query.order_by(
        case((EstablishmentRegistration.status == 'pending', 0), else_=1),
        EstablishmentRegistration.created_at.desc(),
    ).all()
    carousel_enabled_by_zoo = {
        int(setting.key.split(':', 1)[1]): setting.value != '0'
        for setting in SystemSetting.query.filter(SystemSetting.key.like('landing_carousel:%')).all()
        if setting.key.split(':', 1)[1].isdigit()
    }

    return render_template(
        'zootique_admin/registrations.html',
        registrations=registrations,
        selected_status=status,
        carousel_enabled_by_zoo=carousel_enabled_by_zoo,
    )

@admin_bp.get('/registrations/<int:registration_id>')

def registration_detail(registration_id: int):

    registration = db.session.get(EstablishmentRegistration, registration_id)

    if not registration:

        flash('Registration not found.', 'error')

        return redirect(url_for('zootique_admin.registrations'))

    email_attempts = (

        RegistrationEmailAttempt.query

        .filter_by(registration_id=registration.id)

        .order_by(RegistrationEmailAttempt.attempted_at.desc())

        .limit(30)

        .all()

    )

    reviews = registration.document_reviews or {}

    documents = [

        {"key": key, "label": label, "url": getattr(registration, field), "review": reviews.get(key, {})}

        for key, (label, field) in DOCUMENT_FIELDS.items()

    ]

    uploaded_count = sum(bool(item["url"]) for item in documents)

    verified_count = sum(bool(item["url"]) and item["review"].get("status") == "verified" for item in documents)

    attempts_by_type = {}

    for attempt in email_attempts:

        attempts_by_type.setdefault(attempt.notification_type, []).append(attempt)

    for attempts in attempts_by_type.values():

        attempts.sort(key=lambda item: item.attempted_at or datetime.min, reverse=True)

    existing_user = User.query.filter_by(email=registration.admin_email).first() if registration.admin_email else None

    existing_zoo = Zoo.query.filter(db.func.lower(Zoo.name) == (registration.establishment_name or "").lower()).first()

    all_documents_verified = registration.is_legacy_migration or all(

        item["url"] and item["review"].get("status") == "verified" for item in documents

    )

    return render_template(

        'zootique_admin/registration_detail.html',

        registration=registration,

        email_attempts=email_attempts,

        attempts_by_type=attempts_by_type,

        documents=documents,

        uploaded_count=uploaded_count,

        verified_count=verified_count,

        existing_user=existing_user,

        existing_zoo=existing_zoo,

        all_documents_verified=all_documents_verified,

    )

@admin_bp.post('/registrations/<int:registration_id>/delete')
def delete_registration(registration_id: int):
    registration = db.session.get(EstablishmentRegistration, registration_id)
    if not registration:
        flash('Registration not found.', 'error')
        return redirect(url_for('zootique_admin.registrations', status='all'))

    carousel_key = (
        f'landing_carousel:{registration.zoo_id}'
        if registration.zoo_id is not None
        else None
    )
    try:
        RegistrationEmailAttempt.query.filter_by(registration_id=registration.id).delete(
            synchronize_session=False
        )
        db.session.delete(registration)
        if carousel_key:
            SystemSetting.query.filter_by(key=carousel_key).delete(
                synchronize_session=False
            )
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.exception(
            'Failed to delete establishment registration %s', registration_id
        )
        flash('Registration could not be deleted. No data was changed.', 'error')
        return redirect(url_for('zootique_admin.registrations', status='all'))

    flash('Establishment registration deleted.', 'success')
    return redirect(url_for('zootique_admin.registrations', status='all'))

@admin_bp.post('/registrations/<int:registration_id>/documents')

def review_registration_documents(registration_id: int):

    registration = db.session.get(EstablishmentRegistration, registration_id)

    if not registration:

        abort(404)

    reviews = dict(registration.document_reviews or {})

    for key, (label, field) in DOCUMENT_FIELDS.items():

        if request.form.get(f"{key}_status") not in {"verified", "needs_resubmission"}:

            continue

        reviews[key] = {

            "status": request.form[f"{key}_status"],

            "note": (request.form.get(f"{key}_note") or "").strip()[:300],

            "updated_at": datetime.utcnow().isoformat(),

        }

    registration.document_reviews = reviews

    db.session.commit()

    flash("Document review statuses saved.", "success")

    return redirect(url_for("zootique_admin.registration_detail", registration_id=registration.id))

@admin_bp.post('/registrations/<int:registration_id>/toggle-carousel')
def toggle_registration_carousel(registration_id: int):
    registration = db.session.get(EstablishmentRegistration, registration_id)
    if not registration or not registration.zoo_id:
        flash('Only an approved establishment can be added to the landing carousel.', 'error')
        return redirect(url_for('zootique_admin.registrations', status='approved'))

    is_approved = registration.status in ('approved', 'approved_legacy') or registration.is_legacy_migration
    if not is_approved:
        flash('Only approved establishments can appear in the landing carousel.', 'error')
        return redirect(url_for('zootique_admin.registrations', status='approved'))

    key = f'landing_carousel:{registration.zoo_id}'
    setting = SystemSetting.query.filter_by(key=key).first()
    enabled = not setting or setting.value != '0'
    if not setting:
        setting = SystemSetting(key=key, value='0' if enabled else '1')
        db.session.add(setting)
    else:
        setting.value = '0' if enabled else '1'
    db.session.commit()
    flash(
        f'{registration.establishment_name} was {"removed from" if enabled else "added to"} the landing carousel.',
        'success',
    )
    return redirect(url_for('zootique_admin.registrations', status='approved'))

@admin_bp.get('/registrations/<int:registration_id>/documents/<document_key>')

def registration_document(registration_id: int, document_key: str):

    registration = db.session.get(EstablishmentRegistration, registration_id)

    item = DOCUMENT_FIELDS.get(document_key)

    if not registration or not item:

        abort(404)

    document_url = getattr(registration, item[1])

    if not document_url:

        abort(404)

    if document_url.startswith("/uploads/"):

        path = document_url.removeprefix("/uploads/")

        root = os.path.abspath(current_app.config["UPLOAD_FOLDER"])

        target = os.path.abspath(os.path.join(root, *path.split("/")))

        if not target.startswith(root + os.sep):

            abort(404)

        return send_file(target, as_attachment=request.args.get("download") == "1")

    try:

        with urlopen(document_url, timeout=10) as response:

            return send_file(

                BytesIO(response.read()),

                mimetype=response.headers.get_content_type(),

                as_attachment=request.args.get("download") == "1",

                download_name=os.path.basename(document_url.split("?", 1)[0]) or "registration-document",

            )

    except Exception:

        current_app.logger.exception("Unable to proxy registration document %s", registration.id)

        abort(404)

@admin_bp.post('/registrations/<int:registration_id>/resubmission')

def request_registration_resubmission(registration_id: int):

    registration = db.session.get(EstablishmentRegistration, registration_id)

    if not registration:

        abort(404)

    requested_keys = set(request.form.getlist("document_key"))

    missing = [

        label for key, (label, field) in DOCUMENT_FIELDS.items()

        if (requested_keys and key in requested_keys)

        or (not requested_keys and (not getattr(registration, field) or (registration.document_reviews or {}).get(key, {}).get("status") == "needs_resubmission"))

    ]

    if not missing:

        flash("All documents are uploaded and do not need resubmission.", "error")

    else:

        sent = send_registration_resubmission(registration, missing)

        db.session.commit()

        flash("Resubmission request sent successfully." if sent else "Resubmission request logged; email delivery failed.", "success" if sent else "warning")

    return redirect(url_for("zootique_admin.registration_detail", registration_id=registration.id))

@admin_bp.post('/registrations/<int:registration_id>/resend/<email_kind>')

def resend_registration_email(registration_id: int, email_kind: str):

    registration = db.session.get(EstablishmentRegistration, registration_id)

    if not registration or email_kind not in {"applicant", "establishment"}:

        abort(404)

    if email_kind == "establishment" and registration.status != "approved":

        flash("Establishment confirmation can only be resent after approval.", "error")

        return redirect(url_for("zootique_admin.registration_detail", registration_id=registration.id))

    target_email = (

        registration.establishment_contact_email

        if email_kind == "establishment"

        else (registration.admin_email or registration.establishment_contact_email)

    )

    if not target_email:

        flash("Cannot send email: no recipient email address was provided on this registration.", "error")

        return redirect(url_for("zootique_admin.registration_detail", registration_id=registration.id))

    if email_kind == "establishment":

        sent = send_establishment_confirmation(registration, approved=registration.status == "approved")

    elif registration.status == "rejected":

        sent = send_registration_rejected(registration)

    elif registration.email_verified_at:

        # Already verified — resend the approval notification

        sent = send_registration_approved(registration)

    else:

        # Not yet verified — generate a fresh token and resend the verification email

        token = secrets.token_urlsafe(32)

        registration.email_verification_token_hash = hashlib.sha256(token.encode()).hexdigest()

        registration.email_verification_expires_at = datetime.utcnow() + timedelta(days=2)

        db.session.commit()

        sent = send_registration_email_verification(registration, token)

        if not sent:

            base_url = current_app.config.get("PUBLIC_BASE_URL", "").rstrip("/") or "https://zootique.vercel.app"

            if not registration.admin_email or not registration.admin_password_hash:

                verify_link = f"{base_url}/auth/register-admin-step2?registration_id={registration.id}&token={token}"

            else:

                verify_link = f"{base_url}/auth/verify-registration-email?registration_id={registration.id}&token={token}"

            db.session.commit()

            flash(

                f"Could not send email automatically to {target_email}. Share this resume & verification link manually with the applicant: {verify_link}",

                "warning",

            )

            return redirect(url_for("zootique_admin.registration_detail", registration_id=registration.id))

    db.session.commit()

    flash(f"Email sent successfully to {target_email}." if sent else "Email delivery attempt failed. Check the email log.", "success" if sent else "error")

    return redirect(url_for("zootique_admin.registration_detail", registration_id=registration.id))

@admin_bp.post('/registrations/<int:registration_id>/manual-verify-email')

def manual_verify_email(registration_id: int):

    """Super Admin can manually mark a registration email as verified when SMTP is unavailable."""

    registration = db.session.get(EstablishmentRegistration, registration_id)

    if not registration:

        abort(404)

    if registration.email_verified_at:

        flash("Email is already verified.", "info")

        return redirect(url_for("zootique_admin.registration_detail", registration_id=registration.id))

    registration.email_verified_at = datetime.utcnow()

    registration.email_verification_token_hash = None

    registration.email_verification_expires_at = None

    if registration.status not in ("pending", "rejected", "approved"):

        registration.status = "pending"

    db.session.commit()

    flash("Email manually verified by Super Admin. The registration is now eligible for approval.", "success")

    return redirect(url_for("zootique_admin.registration_detail", registration_id=registration.id))

@admin_bp.get('/email-log')

def email_log():

    attempts = (

        RegistrationEmailAttempt.query

        .order_by(RegistrationEmailAttempt.attempted_at.desc())

        .limit(250)

        .all()

    )

    return render_template('zootique_admin/email_log.html', attempts=attempts)

@admin_bp.post('/registrations/<int:registration_id>/approve')

def approve_registration(registration_id: int):

    registration = db.session.get(EstablishmentRegistration, registration_id)

    if not registration:

        flash('Registration not found.', 'error')

        return redirect(url_for('zootique_admin.registrations'))

    if registration.status != 'pending':

        flash('This registration has already been decided.', 'error')

        return redirect(url_for('zootique_admin.registration_detail', registration_id=registration.id))

    if not registration.admin_email or not registration.admin_password_hash:

        flash('This registration is missing administrator account details.', 'error')

        return redirect(url_for('zootique_admin.registration_detail', registration_id=registration.id))

    reviews = registration.document_reviews or {}

    all_verified = all(

        getattr(registration, field) and reviews.get(key, {}).get("status") == "verified"

        for key, (_, field) in DOCUMENT_FIELDS.items()

    )

    if not all_verified and not (registration.is_legacy_migration and request.form.get("approve_without_documents") == "1"):

        flash("All required documents must be uploaded and marked Verified before approval.", "error")

        return redirect(url_for('zootique_admin.registration_detail', registration_id=registration.id))

    existing_user = User.query.filter_by(email=registration.admin_email).first()

    existing_zoo = Zoo.query.filter(db.func.lower(Zoo.name) == (registration.establishment_name or "").lower()).first()

    if existing_user or existing_zoo:

        flash('Account already exists for this email or establishment; no duplicate was created.', 'error')

        return redirect(url_for('zootique_admin.registration_detail', registration_id=registration.id))

    reviewer = _current_user()

    try:
        reg_contact_phone = (
            (registration.establishment_contact_phone or '').strip()
            or (registration.admin_phone or '').strip()
            or None
        )
        if reg_contact_phone == 'None':
            reg_contact_phone = None

        admin_phone = (registration.admin_phone or '').strip() or reg_contact_phone

        new_zoo = Zoo(
            name=registration.establishment_name,
            type=registration.establishment_type,
            location=registration.location,
            contact_phone=reg_contact_phone,
        )

        db.session.add(new_zoo)

        db.session.flush()

        new_user = User(
            email=registration.admin_email,
            full_name=registration.admin_full_name,
            phone=admin_phone,
            role='zoo_admin',
            zoo_id=new_zoo.id,
            password_hash=registration.admin_password_hash,
            status='active',
        )

        db.session.add(new_user)

        registration.zoo_id = new_zoo.id

        activation_token = secrets.token_urlsafe(32)

        registration.activation_token_hash = hashlib.sha256(activation_token.encode('utf-8')).hexdigest()

        registration.activation_expires_at = datetime.utcnow() + timedelta(days=2)

        registration.status = 'approved'

        registration.approved_by = reviewer.id if reviewer else None

        registration.approved_at = datetime.utcnow()

        db.session.commit()

    except Exception:

        db.session.rollback()

        current_app.logger.exception('Failed to approve registration %s', registration.id)

        flash('Approval failed. No account or establishment was created.', 'error')

        return redirect(url_for('zootique_admin.registration_detail', registration_id=registration.id))

    applicant_sent = send_registration_approved(registration, activation_token=activation_token)

    establishment_sent = send_establishment_confirmation(registration, approved=True)

    registration.acknowledgement_email_status = 'sent' if applicant_sent else 'failed'

    registration.confirmation_email_status = 'sent' if establishment_sent else 'failed'

    db.session.commit()

    if applicant_sent and establishment_sent:

        flash('Registration approved and both confirmation emails were sent.', 'success')

    else:

        flash('Registration approved, but one or more confirmation emails failed. Review the email attempts.', 'error')

    return redirect(url_for('zootique_admin.registration_detail', registration_id=registration.id))

@admin_bp.post('/registrations/<int:registration_id>/reject')

def reject_registration(registration_id: int):

    registration = db.session.get(EstablishmentRegistration, registration_id)

    if not registration:

        flash('Registration not found.', 'error')

        return redirect(url_for('zootique_admin.registrations'))

    if registration.status != 'pending':

        flash('This registration has already been decided.', 'error')

        return redirect(url_for('zootique_admin.registration_detail', registration_id=registration.id))

    reviewer = _current_user()

    reason = (request.form.get('rejection_reason') or '').strip()

    note = (request.form.get('rejection_note') or '').strip()

    if reason not in {"documents_incomplete", "documents_invalid", "duplicate", "other"}:

        flash("Select a rejection reason.", "error")

        return redirect(url_for('zootique_admin.registration_detail', registration_id=registration.id))

    registration.status = 'rejected'

    registration.rejected_by = reviewer.id if reviewer else None

    registration.rejected_at = datetime.utcnow()

    registration.rejection_note = f"{reason.replace('_', ' ').title()}: {note}" if note else reason.replace('_', ' ').title()

    # Generate a secure resubmission token valid for 7 days

    resub_token = secrets.token_urlsafe(32)

    registration.resubmission_token_hash = hashlib.sha256(resub_token.encode()).hexdigest()

    registration.resubmission_expires_at = datetime.utcnow() + timedelta(days=7)

    db.session.commit()

    applicant_sent = send_registration_rejected(registration, resubmission_token=resub_token)

    establishment_sent = send_establishment_confirmation(registration, approved=False)

    registration.acknowledgement_email_status = 'sent' if applicant_sent else 'failed'

    registration.confirmation_email_status = 'sent' if establishment_sent else 'failed'

    db.session.commit()

    if applicant_sent and establishment_sent:

        flash('Registration rejected and both notification emails were sent.', 'success')

    else:

        flash('Registration rejected, but one or more notification emails failed. Review the email attempts.', 'error')

    return redirect(url_for('zootique_admin.registration_detail', registration_id=registration.id))

@admin_bp.post('/registrations/<int:registration_id>/reopen')

def reopen_registration(registration_id: int):

    """Re-opens a rejected registration back to pending so it can be re-reviewed."""

    reviewer = _current_user()

    if not reviewer:

        return redirect(url_for('auth.login', module_name='zootique_admin'))

    registration = db.session.get(EstablishmentRegistration, registration_id)

    if not registration:

        flash('Registration not found.', 'error')

        return redirect(url_for('zootique_admin.registrations'))

    if registration.status != 'rejected':

        flash('Only rejected registrations can be reopened.', 'error')

        return redirect(url_for('zootique_admin.registration_detail', registration_id=registration.id))

    registration.status = 'pending'

    registration.rejected_by = None

    registration.rejected_at = None

    registration.rejection_note = None

    registration.resubmission_token_hash = None

    registration.resubmission_expires_at = None

    db.session.commit()

    flash('Registration reopened for review.', 'success')

    return redirect(url_for('zootique_admin.registration_detail', registration_id=registration.id))

@admin_bp.route('/layout-manager', methods=['GET', 'POST'])

def layout_manager():

    return redirect(url_for('zootique_admin.dashboard'))

def _get_monthly_subscription_income():
    month_income = (
        db.session.query(
            db.func.to_char(SubscriptionPayment.paid_at, 'YYYY-MM').label('month'),
            db.func.coalesce(db.func.sum(SubscriptionPayment.amount), 0.0).label('total'),
        )
        .filter(SubscriptionPayment.status == 'paid')
        .group_by('month')
        .order_by('month')
        .all()
    )
    return [{'month': m, 'total': float(t)} for m, t in month_income]


def _build_subscription_management_context(edit_plan_id: str | None = None):
    now = datetime.utcnow()
    edit_plan = db.session.get(SubscriptionPlan, int(edit_plan_id)) if (edit_plan_id and edit_plan_id.isdigit()) else None
    edit_plan_limits = {}
    if edit_plan and edit_plan.limits:
        try:
            parsed_limits = json.loads(edit_plan.limits)
            if isinstance(parsed_limits, dict):
                edit_plan_limits = {str(key): int(value) for key, value in parsed_limits.items()}
        except (TypeError, ValueError, json.JSONDecodeError):
            edit_plan_limits = {}

    subscriptions = (
        db.session.query(ZooSubscription)
        .join(Zoo)
        .join(SubscriptionPlan)
        .order_by(Zoo.name.asc())
        .all()
    )

    # Deduplicate by Zoo: group subscriptions by zoo_id and pick current primary membership entry per zoo
    subs_by_zoo: dict[int, list[ZooSubscription]] = {}
    for s in subscriptions:
        subs_by_zoo.setdefault(s.zoo_id, []).append(s)

    admin_emails_by_zoo: dict[int, str] = {}
    for admin_user in User.query.filter_by(role='zoo_admin').order_by(User.id.asc()).all():
        if admin_user.zoo_id and admin_user.zoo_id not in admin_emails_by_zoo:
            admin_emails_by_zoo[admin_user.zoo_id] = admin_user.email or ''

    all_zoos = Zoo.query.order_by(Zoo.name.asc()).all()
    current_memberships: list[tuple[Zoo, ZooSubscription | None]] = []
    for z in all_zoos:
        zoo_subs = subs_by_zoo.get(z.id, [])
        if zoo_subs:
            def _sub_priority(sub: ZooSubscription):
                is_active = (sub.status == 'active' or (sub.end_date and sub.end_date >= now)) and sub.status != 'expired'
                is_pending = sub.status == 'pending'
                end_val = sub.end_date or datetime.min
                return (1 if is_active else (0 if is_pending else -1), end_val)

            zoo_subs.sort(key=_sub_priority, reverse=True)
            current_memberships.append((z, zoo_subs[0]))
        else:
            current_memberships.append((z, None))

    def _format_remaining(end_dt: datetime | None, is_active_flag: bool) -> str:
        if not end_dt:
            return ''
        diff_days = int((end_dt.date() - now.date()).days)
        if is_active_flag:
            if diff_days <= 0:
                return 'Expires today'
            return f"{diff_days} day{'s' if diff_days != 1 else ''} left"
        if diff_days < 0:
            ago = abs(diff_days)
            return f"Expired {ago} day{'s' if ago != 1 else ''} ago"
        return ''

    sub_rows = []
    active_count = 0
    expired_count = 0
    pending_count = 0
    mrr_total = 0.0
    active_by_plan: dict[int, int] = {}
    for z, s in current_memberships:
        if s is None:
            sub_rows.append({
                'subscription_id': None,
                'zoo_id': z.id,
                'zoo_name': z.name,
                'admin_email': admin_emails_by_zoo.get(z.id, ''),
                'plan_id': None,
                'plan_name': 'No Active Plan',
                'tier_level': 0,
                'tier_label': 'No Plan',
                'is_free_tier': False,
                'status': 'Expired',
                'start_date': '—',
                'end_date': '—',
                'remaining_label': 'No subscription yet',
                'latest_payment_date': '—',
                'latest_payment_amount': 0.0,
            })
            expired_count += 1
            continue

        # Determine effective status
        if s.status == 'pending':
            status_label = 'Pending'
            pending_count += 1
            is_active = False
        else:
            is_active = s.end_date >= now and s.status != 'expired'
            status_label = 'Active' if is_active else 'Expired'
            if is_active:
                active_count += 1
            else:
                expired_count += 1

        latest_payment = (
            SubscriptionPayment.query
            .join(ZooSubscription, SubscriptionPayment.subscription_id == ZooSubscription.id)
            .filter(ZooSubscription.zoo_id == s.zoo_id)
            .filter(SubscriptionPayment.status == 'paid')
            .order_by(SubscriptionPayment.paid_at.desc())
            .first()
        )

        try:
            duration_months = int(getattr(s.plan, "duration_months", 1) or 1)
        except Exception:
            duration_months = 1
        duration_months = max(duration_months, 1)

        try:
            plan_price = float(getattr(s.plan, "price", 0) or 0)
        except Exception:
            plan_price = 0.0

        effective_amount = plan_price

        if is_active:
            mrr_total += effective_amount / duration_months
            if s.plan_id:
                active_by_plan[int(s.plan_id)] = active_by_plan.get(int(s.plan_id), 0) + 1

        row_tier_level = resolve_tier_level(s.plan.tier_level, default=1)
        sub_rows.append({
            'subscription_id': s.id,
            'zoo_id': s.zoo_id,
            'zoo_name': s.zoo.name,
            'admin_email': admin_emails_by_zoo.get(s.zoo_id, ''),
            'plan_id': s.plan.id,
            'plan_name': s.plan.name,
            'tier_level': row_tier_level,
            'tier_label': tier_label(row_tier_level),
            'is_free_tier': row_tier_level == 0,
            'status': status_label,
            'start_date': s.start_date.date().isoformat(),
            'end_date': s.end_date.date().isoformat(),
            'remaining_label': _format_remaining(s.end_date, is_active),
            'latest_payment_date': latest_payment.paid_at.date().isoformat() if latest_payment else '—',
            'latest_payment_amount': effective_amount,
        })

    plans = sort_plans(SubscriptionPlan.query.all())

    total_subs = len(current_memberships)
    churn_rate = (expired_count / total_subs) * 100 if total_subs else 0.0

    popular_plan_id = None
    if active_by_plan:
        popular_plan_id = max(active_by_plan.items(), key=lambda item: item[1])[0]

    plan_tiers = []
    for plan in plans:
        features = (plan.features or "").strip()
        short_desc = ""
        if features:
            short_desc = (features.splitlines()[0] or "").strip()
        if not short_desc:
            short_desc = "Subscription features"

        ctx = plan_context(plan)
        plan_tiers.append({
            **ctx,
            "description": short_desc or ctx["description"],
            "duration_label": ctx["duration_short"],
            "is_popular": bool(popular_plan_id and plan.id == popular_plan_id),
        })

    # Reuse Financial Reports monthly revenue query for the most recent month
    monthly_income_records = _get_monthly_subscription_income()
    if monthly_income_records:
        latest_record = monthly_income_records[-1]
        final_sub_mrr = float(latest_record['total'])
        try:
            mrr_month_label = datetime.strptime(latest_record['month'], '%Y-%m').strftime('%B %Y')
        except Exception:
            mrr_month_label = latest_record['month']
    else:
        final_sub_mrr = 0.0
        mrr_month_label = ''

    return {
        "subscriptions": sub_rows,
        "plans": plans,
        "sub_stats": {
            "active": int(active_count),
            "mrr": float(final_sub_mrr),
            "mrr_month": mrr_month_label,
            "pending_approvals": int(pending_count),
            "pending_renewals": 0,
            "churn_rate": float(churn_rate),
            "expired": int(expired_count),
            "total": int(total_subs),
        },
        "plan_tiers": plan_tiers,
        "tier_label": tier_label,
        "edit_plan": edit_plan,
        "edit_plan_limits": edit_plan_limits,
        "has_free_plan": any(resolve_tier_level(p.tier_level, default=1) == 0 for p in plans),
    }

def _render_subscription_view(full_template: str, partial_template: str, context: dict):

    if (request.args.get('partial') or '').strip().lower() in {'1', 'true', 'yes', 'on'}:

        return render_template(partial_template, **context)

    return render_template(full_template, **context)

@admin_bp.get("/subscriptions")

def manage_subscriptions():

    section = (request.args.get('section') or '').strip().lower()

    edit_plan_id = request.args.get('edit_plan')

    if section == 'global-pricing-tiers':

        return redirect(url_for('zootique_admin.subscription_pricing_tiers'))

    if section == 'plan-manager' or edit_plan_id:

        if edit_plan_id:

            return redirect(url_for('zootique_admin.subscription_plan_manager', edit_plan=edit_plan_id))

        return redirect(url_for('zootique_admin.subscription_plan_manager'))

    context = _build_subscription_management_context()

    return _render_subscription_view(

        "zootique_admin/subscriptions_directory.html",

        "zootique_admin/_subscriptions_directory.html",

        context,

    )

@admin_bp.get("/subscriptions/global-pricing-tiers")

@admin_bp.get("/subscriptions/subscription-plan")

def subscription_pricing_tiers():

    context = _build_subscription_management_context()

    return _render_subscription_view(

        "zootique_admin/subscriptions_pricing_tiers.html",

        "zootique_admin/_subscriptions_pricing_tiers.html",

        context,

    )

@admin_bp.get("/subscriptions/plan-manager")

def subscription_plan_manager():

    context = _build_subscription_management_context(request.args.get('edit_plan'))

    return _render_subscription_view(

        "zootique_admin/subscriptions_plan_manager.html",

        "zootique_admin/_subscriptions_plan_manager.html",

        context,

    )

@admin_bp.post('/subscriptions/<int:subscription_id>/renew')

def renew_subscription(subscription_id: int):

    subscription = db.session.get(ZooSubscription, subscription_id)

    if not subscription:

        flash('Subscription not found.', 'error')

        return redirect(url_for('zootique_admin.manage_subscriptions'))

    months_raw = (request.form.get('months') or '').strip()

    amount_raw = (request.form.get('amount') or '').strip()

    months = None

    if months_raw:

        if not months_raw.isdigit() or int(months_raw) < 1:

            flash('Months must be a positive number.', 'error')

            return redirect(url_for('zootique_admin.manage_subscriptions'))

        months = int(months_raw)

    amount = None

    if amount_raw:

        try:

            amount = float(amount_raw)

        except ValueError:

            flash('Amount must be numeric.', 'error')

            return redirect(url_for('zootique_admin.manage_subscriptions'))

    try:

        payment = renew_zoo_subscription(subscription=subscription, months=months, amount=amount)

    except SubscriptionValidationError as exc:

        flash(str(exc), 'error')

        return redirect(url_for('zootique_admin.manage_subscriptions'))

    flash(

        f"Subscription renewed for {subscription.zoo.name}. Payment ref: {payment.reference}",

        'success',

    )

    return redirect(url_for('zootique_admin.manage_subscriptions'))

@admin_bp.post('/subscriptions/<int:subscription_id>/cancel')

def cancel_subscription(subscription_id: int):

    subscription = db.session.get(ZooSubscription, subscription_id)

    if not subscription:

        flash('Subscription not found.', 'error')

        return redirect(url_for('zootique_admin.manage_subscriptions'))

    try:

        cancel_zoo_subscription(subscription=subscription)

    except SubscriptionValidationError as exc:

        flash(str(exc), 'error')

        return redirect(url_for('zootique_admin.manage_subscriptions'))

    flash(f"Subscription for {subscription.zoo.name} cancelled.", 'success')

    return redirect(url_for('zootique_admin.manage_subscriptions'))

@admin_bp.post('/subscriptions/<int:subscription_id>/change-plan')

def change_subscription_plan(subscription_id: int):

    subscription = db.session.get(ZooSubscription, subscription_id)

    if not subscription:

        flash('Subscription not found.', 'error')

        return redirect(url_for('zootique_admin.manage_subscriptions'))

    plan_id_raw = (request.form.get('plan_id') or '').strip()

    if not plan_id_raw.isdigit():

        flash('A valid plan must be selected.', 'error')

        return redirect(url_for('zootique_admin.manage_subscriptions'))

    plan = db.session.get(SubscriptionPlan, int(plan_id_raw))

    if not plan:

        flash('Selected plan not found.', 'error')

        return redirect(url_for('zootique_admin.manage_subscriptions'))

    bill_now = (request.form.get('bill_now') or '1').strip() != '0'

    try:

        _, payment = change_zoo_subscription_plan(

            subscription=subscription,

            new_plan=plan,

            bill_now=bill_now,

        )

    except SubscriptionValidationError as exc:

        flash(str(exc), 'error')

        return redirect(url_for('zootique_admin.manage_subscriptions'))

    if payment:

        flash(

            f"Plan changed for {subscription.zoo.name}. Payment ref: {payment.reference}",

            'success',

        )

    else:

        flash(f"Plan changed for {subscription.zoo.name}.", 'success')

    return redirect(url_for('zootique_admin.manage_subscriptions'))


@admin_bp.post('/subscriptions/zoo/<int:zoo_id>/free-tier-duration')
def update_zoo_free_tier_duration(zoo_id: int):
    zoo = db.session.get(Zoo, zoo_id)
    if not zoo:
        flash('Zoo establishment not found.', 'error')
        return redirect(url_for('zootique_admin.manage_subscriptions'))

    duration_value_raw = (request.form.get('duration_value') or '').strip()
    duration_unit = (request.form.get('duration_unit') or 'days').strip().lower()
    apply_from = (request.form.get('apply_from') or 'today').strip().lower()

    if not duration_value_raw.isdigit():
        flash('Free Tier duration must be a positive whole number.', 'error')
        return redirect(url_for('zootique_admin.manage_subscriptions'))

    try:
        updated_sub = set_zoo_free_tier_duration(
            zoo_id=zoo.id,
            duration_value=int(duration_value_raw),
            duration_unit=duration_unit,
            apply_from=apply_from,
        )
    except SubscriptionValidationError as exc:
        flash(str(exc), 'error')
        return redirect(url_for('zootique_admin.manage_subscriptions'))

    unit_label = duration_unit.rstrip('s') + ('s' if int(duration_value_raw) != 1 else '')
    flash(
        f"Free Tier duration for {zoo.name} set to {duration_value_raw} {unit_label} (ends {updated_sub.end_date.strftime('%b %d, %Y')}).",
        'success',
    )
    return redirect(url_for('zootique_admin.manage_subscriptions'))

@admin_bp.post('/subscriptions/plans/save')

def save_subscription_plan():

    plan_id = request.form.get('plan_id')

    name = (request.form.get('name') or '').strip()

    price = request.form.get('price')

    duration = (request.form.get('duration') or '').strip().lower()

    features = (request.form.get('features') or '').strip()

    tier_level_raw = (request.form.get('tier_level') or '').strip()

    limits_raw = (request.form.get('limits') or '').strip()

    if not limits_raw:

        limit_fields = ('staff_accounts', 'zones', 'animals', 'bookings_per_month', 'promo_bundles')

        submitted_limits = {}

        for key in limit_fields:

            raw_value = (request.form.get(f'limit_{key}') or '').strip()

            if request.form.get(f'limit_{key}_unlimited'):

                submitted_limits[key] = -1

            elif raw_value:

                submitted_limits[key] = raw_value

        if submitted_limits:

            limits_raw = json.dumps(submitted_limits)

    if not name:

        flash('Plan name is required.', 'error')

        return redirect(url_for('zootique_admin.subscription_pricing_tiers'))

    try:

        price_value = float(price)

    except (TypeError, ValueError):

        flash('Price must be a number.', 'error')

        return redirect(url_for('zootique_admin.subscription_pricing_tiers'))

    if price_value < 0:

        flash('Price cannot be negative.', 'error')

        return redirect(url_for('zootique_admin.subscription_pricing_tiers'))

    if duration not in ('monthly', 'yearly', 'days', 'weeks', 'months'):

        flash('Duration must be Monthly, Yearly, Days, Weeks, or Months.', 'error')

        return redirect(url_for('zootique_admin.subscription_pricing_tiers'))

    duration_value_raw = (request.form.get('duration_value') or '').strip()

    if duration in ('days', 'weeks', 'months'):

        if not duration_value_raw.isdigit() or int(duration_value_raw) < 1 or int(duration_value_raw) > 3650:

            flash('Duration length must be between 1 and 3,650.', 'error')

            return redirect(url_for('zootique_admin.subscription_pricing_tiers'))

        duration_value = int(duration_value_raw)

    elif duration == 'yearly':

        duration_value = 1

    else:

        duration_value = 1

    try:

        tier_level = infer_tier_level(name, int(tier_level_raw) if tier_level_raw else None)

    except ValueError:

        flash('Tier level must be a valid catalog tier.', 'error')

        return redirect(url_for('zootique_admin.subscription_pricing_tiers'))

    if limits_raw:

        try:

            limits = json.loads(limits_raw)

            if not isinstance(limits, dict):

                raise ValueError

            limits = {str(key): int(value) for key, value in limits.items()}

        except (TypeError, ValueError, json.JSONDecodeError):

            flash('Limits must be a valid JSON object of numeric values.', 'error')

            return redirect(url_for('zootique_admin.subscription_pricing_tiers'))

    else:

        limits = None

    if duration == 'yearly':
        duration_months = 12
    elif duration == 'months':
        duration_months = duration_value
    elif duration == 'weeks':
        duration_months = max(1, (duration_value * 7 + 29) // 30)
    elif duration == 'days':
        duration_months = max(1, (duration_value + 29) // 30)
    else:
        duration_months = 1

    is_new = False

    if plan_id and plan_id.isdigit():

        plan = db.session.get(SubscriptionPlan, int(plan_id))

        if not plan:

            flash('Plan not found.', 'error')

            return redirect(url_for('zootique_admin.subscription_pricing_tiers'))

    else:

        plan = SubscriptionPlan()

        is_new = True

    duplicate_query = SubscriptionPlan.query.filter(SubscriptionPlan.name.ilike(name))

    if not is_new:

        duplicate_query = duplicate_query.filter(SubscriptionPlan.id != plan.id)

    duplicate = duplicate_query.first()

    if duplicate:

        flash('A subscription plan with that name already exists.', 'error')

        return redirect(url_for('zootique_admin.subscription_pricing_tiers'))

    plan.name = name

    plan.price = price_value

    plan.duration = duration

    plan.duration_value = duration_value

    plan.duration_months = duration_months

    plan.features = features

    plan.tier_level = tier_level

    plan.is_active = True

    if limits is not None:

        plan.limits = json.dumps(limits, separators=(',', ':'))

    if is_new:

        db.session.add(plan)

    try:

        db.session.commit()

        flash('Subscription plan saved.', 'success')

    except Exception as e:

        db.session.rollback()

        flash(f'Failed to save plan: {e}', 'error')

    return redirect(url_for('zootique_admin.subscription_pricing_tiers'))

@admin_bp.post('/subscriptions/plans/<int:plan_id>/delete')

def delete_subscription_plan(plan_id: int):

    plan = db.session.get(SubscriptionPlan, plan_id)

    if not plan:

        flash('Subscription plan not found.', 'error')

        return redirect(url_for('zootique_admin.subscription_pricing_tiers'))

    active_usage = db.session.query(ZooSubscription).filter(ZooSubscription.plan_id == plan.id).first()

    if active_usage:

        plan.is_active = False

        db.session.commit()

        flash(f"Plan '{plan.name}' is assigned to existing subscriptions, so it was archived and deactivated instead.", 'info')

        return redirect(url_for('zootique_admin.subscription_pricing_tiers'))

    try:

        db.session.delete(plan)

        db.session.commit()

        flash(f"Subscription plan '{plan.name}' deleted.", 'success')

    except Exception as exc:

        db.session.rollback()

        flash(f"Failed to delete plan: {exc}", 'error')

    return redirect(url_for('zootique_admin.subscription_pricing_tiers'))

@admin_bp.post('/subscriptions/<int:subscription_id>/approve')

def approve_subscription(subscription_id: int):

    """Approve a pending self-subscription from a Zoo Admin."""

    subscription = db.session.get(ZooSubscription, subscription_id)

    if not subscription:

        flash('Subscription not found.', 'error')

        return redirect(url_for('zootique_admin.manage_subscriptions'))

    try:

        _, payment = approve_pending_subscription(subscription=subscription)

        flash(

            f"Subscription approved for {subscription.zoo.name}. "

            f"Payment ref: {payment.reference}",

            'success',

        )

    except SubscriptionValidationError as exc:

        flash(str(exc), 'error')

    return redirect(url_for('zootique_admin.manage_subscriptions'))

@admin_bp.get("/zoo-feedback")

def view_feedback():

    zoo_id = request.args.get('zoo_id')

    rating = request.args.get('rating')

    start_date = _parse_date_yyyy_mm_dd(request.args.get('start_date'))

    end_date = _parse_date_yyyy_mm_dd(request.args.get('end_date'))

    query = db.session.query(ZooAdminFeedback).join(Zoo)

    if zoo_id and zoo_id.isdigit():

        query = query.filter(ZooAdminFeedback.zoo_id == int(zoo_id))

    if rating and rating.isdigit():

        query = query.filter(ZooAdminFeedback.rating == int(rating))

    if start_date:

        query = query.filter(ZooAdminFeedback.created_at >= start_date)

    if end_date:

        query = query.filter(ZooAdminFeedback.created_at < (end_date + timedelta(days=1)))

    feedbacks = query.order_by(ZooAdminFeedback.created_at.desc()).all()

    zoos = Zoo.query.order_by(Zoo.name.asc()).all()

    # Preload the latest reply (if any)

    rows = []

    pending_replies = 0

    rating_sum = 0

    for f in feedbacks:

        latest_reply = None

        if f.replies:

            latest_reply = sorted(f.replies, key=lambda r: r.created_at)[-1]

        if latest_reply is None:

            pending_replies += 1

        try:

            rating_sum += int(f.rating or 0)

        except Exception:

            rating_sum += 0

        rows.append({

            'id': f.id,

            'zoo_name': f.zoo.name,

            'category': f.category,

            'rating': f.rating,

            'comment': f.comment,

            'created_at': f.created_at.strftime('%Y-%m-%d'),

            'latest_reply': latest_reply.reply_text if latest_reply else None,

            'latest_reply_date': latest_reply.created_at.strftime('%Y-%m-%d') if latest_reply else None,

        })

    total_feedback = len(rows)

    avg_rating = (rating_sum / total_feedback) if total_feedback else 0.0

    # Rating distribution (counts per star 1-5)
    rating_counts = {n: 0 for n in range(1, 6)}
    for row in rows:
        star = int(row.get('rating') or 0)
        if star in rating_counts:
            rating_counts[star] += 1
    max_rating_count = max(rating_counts.values()) if any(rating_counts.values()) else 1

    # Month-over-month growth: compare this month vs last month feedback count
    _now_fb = datetime.utcnow()
    _this_month_prefix = _now_fb.strftime('%Y-%m')
    _prev_month_dt = (_now_fb.replace(day=1) - timedelta(days=1))
    _prev_month_prefix = _prev_month_dt.strftime('%Y-%m')
    _this_count = sum(1 for row in rows if row['created_at'].startswith(_this_month_prefix))
    _prev_count = sum(1 for row in rows if row['created_at'].startswith(_prev_month_prefix))
    if _prev_count > 0:
        _growth_pct = round(((_this_count - _prev_count) / _prev_count) * 100, 1)
    elif _this_count > 0:
        _growth_pct = 100.0
    else:
        _growth_pct = None  # No data

    return render_template(

        "zootique_admin/feedback.html",

        feedbacks=rows,

        zoos=zoos,

        feedback_stats={

            'total': int(total_feedback),

            'avg_rating': float(avg_rating),

            'pending_replies': int(pending_replies),

            'rating_counts': rating_counts,

            'max_rating_count': int(max_rating_count),

            'growth_pct': _growth_pct,

        },

        filters={

            'zoo_id': zoo_id or '',

            'rating': rating or '',

            'start_date': request.args.get('start_date') or '',

            'end_date': request.args.get('end_date') or '',

        },

    )

@admin_bp.get('/feedback')

def legacy_feedback_redirect():

    return redirect(url_for('zootique_admin.view_feedback'), code=301)

@admin_bp.post('/zoo-feedback/<int:feedback_id>/reply')

def reply_feedback(feedback_id: int):

    reply_text = (request.form.get('reply_text') or '').strip()

    if not reply_text:

        flash('Reply text is required.', 'error')

        return redirect(url_for('zootique_admin.view_feedback'))

    feedback = db.session.get(ZooAdminFeedback, feedback_id)

    if not feedback:

        flash('Feedback not found.', 'error')

        return redirect(url_for('zootique_admin.view_feedback'))

    admin_user = _current_user()

    reply = ZooAdminFeedbackReply(

        feedback_id=feedback_id,

        admin_user_id=admin_user.id if admin_user else None,

        reply_text=reply_text,

    )

    db.session.add(reply)

    db.session.commit()

    try:

        notify_zoo_team(

            zoo_id=feedback.zoo_id,

            notification_type="feedback_reply",

            message=f"Super Admin replied to your feedback: '{reply_text[:60]}...'",

            dedupe_prefix=f"reply-{reply.id}",

            commit=True,

        )

    except Exception:

        pass

    flash('Reply sent.', 'success')

    return redirect(url_for('zootique_admin.view_feedback'))

@admin_bp.post('/zoo-feedback/<int:feedback_id>/delete')

def delete_feedback(feedback_id: int):

    feedback = db.session.get(ZooAdminFeedback, feedback_id)

    if not feedback:

        flash('Feedback not found.', 'error')

        return redirect(url_for('zootique_admin.view_feedback'))

    ZooAdminFeedbackReply.query.filter_by(feedback_id=feedback.id).delete(synchronize_session=False)

    db.session.delete(feedback)

    db.session.commit()

    flash('Feedback deleted.', 'success')

    return redirect(url_for('zootique_admin.view_feedback'))

@admin_bp.get("/reports")

def view_reports():

    now = datetime.utcnow()

    total_revenue = db.session.query(db.func.coalesce(db.func.sum(SubscriptionPayment.amount), 0.0)).scalar() or 0.0

    # Count active/expired per zoo (deduplicated — one record per zoo based on best subscription)
    _all_zoo_subs_r = (
        db.session.query(ZooSubscription)
        .order_by(ZooSubscription.zoo_id.asc(), ZooSubscription.end_date.desc())
        .all()
    )
    _subs_by_zoo_r: dict = {}
    for _s in _all_zoo_subs_r:
        if _s.zoo_id not in _subs_by_zoo_r:
            _subs_by_zoo_r[_s.zoo_id] = _s
        elif _s.status == 'active' and _s.end_date >= now:
            _subs_by_zoo_r[_s.zoo_id] = _s

    active_subs = sum(1 for _s in _subs_by_zoo_r.values() if _s.status == 'active' and _s.end_date >= now)
    expired_subs = sum(1 for _s in _subs_by_zoo_r.values() if not (_s.status == 'active' and _s.end_date >= now) and _s.status != 'pending')

    # Plan distribution: count only the best (active) subscription per zoo
    _plan_counts: dict = {}
    for _s in _subs_by_zoo_r.values():
        if _s.status == 'active' and _s.end_date >= now and _s.plan:
            _plan_counts[_s.plan.name] = _plan_counts.get(_s.plan.name, 0) + 1
    plan_distribution = sorted(
        [{'plan': n, 'count': c} for n, c in _plan_counts.items()],
        key=lambda x: x['count'],
        reverse=True,
    )

    # Zoo performance (bookings & visitors)
    # Use outerjoin so zoos with 0 bookings appear in the least-active list.
    _perf_q = (
        db.session.query(
            Zoo.name,
            db.func.count(Booking.id).label('bookings'),
            db.func.coalesce(db.func.sum(Booking.guests), 0).label('visitors'),
        )
        .outerjoin(Booking, Booking.zoo_id == Zoo.id)
        .group_by(Zoo.id, Zoo.name)
    )

    # Most active: highest bookings first
    most_active_rows = (
        _perf_q.order_by(db.desc('bookings'), db.desc('visitors')).limit(5).all()
    )
    most_active = [
        {'zoo': r[0], 'bookings': int(r[1] or 0), 'visitors': int(r[2] or 0)}
        for r in most_active_rows
        if int(r[1] or 0) > 0  # only include zoos that actually have bookings
    ]

    # Least active: lowest bookings first (includes 0-booking zoos)
    least_active_rows = (
        _perf_q.order_by(db.asc('bookings'), db.asc('visitors')).limit(5).all()
    )
    least_active = [
        {'zoo': r[0], 'bookings': int(r[1] or 0), 'visitors': int(r[2] or 0)}
        for r in least_active_rows
        # exclude zoos that already appear in most_active to avoid overlap
        if r[0] not in {row['zoo'] for row in most_active}
           or len(most_active_rows) <= 1
    ]

    # Financial (monthly income + recent payments)

    month_income = _get_monthly_subscription_income()[-12:]

    year_start = now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)

    year_end = year_start.replace(year=year_start.year + 1)

    yearly_income = (

        db.session.query(db.func.coalesce(db.func.sum(SubscriptionPayment.amount), 0.0))

        .filter(SubscriptionPayment.paid_at >= year_start)

        .filter(SubscriptionPayment.paid_at < year_end)

        .filter(SubscriptionPayment.status == 'paid')

        .scalar()

        or 0.0

    )

    recent_payments = (

        db.session.query(SubscriptionPayment)

        .join(ZooSubscription)

        .join(Zoo)

        .order_by(SubscriptionPayment.paid_at.desc())

        .limit(20)

        .all()

    )

    payment_rows = []

    for p in recent_payments:

        payment_rows.append({

            'paid_at': p.paid_at.strftime('%Y-%m-%d'),

            'zoo_name': p.subscription.zoo.name,

            'plan_name': p.subscription.plan.name,

            'amount': float(p.amount),

            'reference': p.reference or '—',

            'status': p.status,

        })

    return render_template(

        "zootique_admin/reports.html",

        subs_report={

            'total_revenue': float(total_revenue),

            'active': int(active_subs),

            'expired': int(expired_subs),

            'plan_distribution': plan_distribution,

        },

        perf_report={

            'most_active': most_active,

            'least_active': least_active,

        },

        financial_report={

            'month_income': month_income,

            'yearly_income': float(yearly_income),

            'year': int(year_start.year),

            'payments': payment_rows,

        },

    )

@admin_bp.get("/reports/export-csv")

def export_reports_csv():

    import csv

    import io

    from flask import Response

    now = datetime.utcnow()

    total_revenue = db.session.query(db.func.coalesce(db.func.sum(SubscriptionPayment.amount), 0.0)).scalar() or 0.0

    # Count active/expired per zoo (deduplicated — one record per zoo based on best subscription)
    _all_zoo_subs_csv = (
        db.session.query(ZooSubscription)
        .order_by(ZooSubscription.zoo_id.asc(), ZooSubscription.end_date.desc())
        .all()
    )
    _subs_by_zoo_csv: dict = {}
    for _s in _all_zoo_subs_csv:
        if _s.zoo_id not in _subs_by_zoo_csv:
            _subs_by_zoo_csv[_s.zoo_id] = _s
        elif _s.status == 'active' and _s.end_date >= now:
            _subs_by_zoo_csv[_s.zoo_id] = _s
    active_subs = sum(1 for _s in _subs_by_zoo_csv.values() if _s.status == 'active' and _s.end_date >= now)
    expired_subs = sum(1 for _s in _subs_by_zoo_csv.values() if not (_s.status == 'active' and _s.end_date >= now) and _s.status != 'pending')

    year_start = now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)

    year_end = year_start.replace(year=year_start.year + 1)

    yearly_income = (

        db.session.query(db.func.coalesce(db.func.sum(SubscriptionPayment.amount), 0.0))

        .filter(SubscriptionPayment.paid_at >= year_start)

        .filter(SubscriptionPayment.paid_at < year_end)

        .filter(SubscriptionPayment.status == 'paid')

        .scalar()

        or 0.0

    )

    zoo_perf = (

        db.session.query(

            Zoo.name,

            db.func.count(Booking.id).label('bookings'),

            db.func.coalesce(db.func.sum(Booking.guests), 0).label('visitors'),

        )

        .join(Booking, Booking.zoo_id == Zoo.id)

        .group_by(Zoo.name)

        .order_by(db.desc('bookings'))

        .all()

    )

    recent_payments = (

        db.session.query(SubscriptionPayment)

        .join(ZooSubscription)

        .join(Zoo)

        .order_by(SubscriptionPayment.paid_at.desc())

        .limit(100)

        .all()

    )

    output = io.StringIO()

    writer = csv.writer(output)

    writer.writerow(["ZOOTIQUE SUPER ADMIN - PLATFORM ANALYTICS REPORT"])

    writer.writerow(["Generated At", now.strftime("%Y-%m-%d %H:%M:%S UTC")])

    writer.writerow([])

    writer.writerow(["KEY PERFORMANCE INDICATORS"])

    writer.writerow(["Metric", "Value"])

    writer.writerow(["Fiscal Year Revenue (YTD)", f"PHP {yearly_income:,.2f}"])

    writer.writerow(["Total All-Time Revenue", f"PHP {total_revenue:,.2f}"])

    writer.writerow(["Active Subscriptions", active_subs])

    writer.writerow(["Expired Subscriptions", expired_subs])

    writer.writerow([])

    writer.writerow(["ZOO ENGAGEMENT & PERFORMANCE"])

    writer.writerow(["Establishment Name", "Total Bookings", "Total Visitors"])

    for zp in zoo_perf:

        writer.writerow([zp[0], int(zp[1] or 0), int(zp[2] or 0)])

    writer.writerow([])

    writer.writerow(["SUBSCRIPTION PAYMENTS & TRANSACTIONS"])

    writer.writerow(["Payment Date", "Establishment", "Plan", "Amount (PHP)", "Reference", "Status"])

    for p in recent_payments:

        writer.writerow([

            p.paid_at.strftime('%Y-%m-%d %H:%M') if p.paid_at else '—',

            p.subscription.zoo.name if p.subscription and p.subscription.zoo else '—',

            p.subscription.plan.name if p.subscription and p.subscription.plan else '—',

            f"{float(p.amount):,.2f}",

            p.reference or '—',

            p.status or 'Paid',

        ])

    csv_data = output.getvalue()

    filename = f"zootique_analytics_report_{now.strftime('%Y%m%d')}.csv"

    return Response(

        csv_data,

        mimetype="text/csv",

        headers={"Content-Disposition": f"attachment; filename={filename}"}

    )

@admin_bp.get("/reports/export-pdf")

def export_reports_pdf():

    now = datetime.utcnow()

    total_revenue = db.session.query(db.func.coalesce(db.func.sum(SubscriptionPayment.amount), 0.0)).scalar() or 0.0

    # Count active/expired per zoo (deduplicated — one record per zoo based on best subscription)
    _all_zoo_subs_csv = (
        db.session.query(ZooSubscription)
        .order_by(ZooSubscription.zoo_id.asc(), ZooSubscription.end_date.desc())
        .all()
    )
    _subs_by_zoo_csv: dict = {}
    for _s in _all_zoo_subs_csv:
        if _s.zoo_id not in _subs_by_zoo_csv:
            _subs_by_zoo_csv[_s.zoo_id] = _s
        elif _s.status == 'active' and _s.end_date >= now:
            _subs_by_zoo_csv[_s.zoo_id] = _s
    active_subs = sum(1 for _s in _subs_by_zoo_csv.values() if _s.status == 'active' and _s.end_date >= now)
    expired_subs = sum(1 for _s in _subs_by_zoo_csv.values() if not (_s.status == 'active' and _s.end_date >= now) and _s.status != 'pending')

    year_start = now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)

    year_end = year_start.replace(year=year_start.year + 1)

    yearly_income = (

        db.session.query(db.func.coalesce(db.func.sum(SubscriptionPayment.amount), 0.0))

        .filter(SubscriptionPayment.paid_at >= year_start)

        .filter(SubscriptionPayment.paid_at < year_end)

        .filter(SubscriptionPayment.status == 'paid')

        .scalar()

        or 0.0

    )

    zoo_perf = (

        db.session.query(

            Zoo.name,

            db.func.count(Booking.id).label('bookings'),

            db.func.coalesce(db.func.sum(Booking.guests), 0).label('visitors'),

        )

        .join(Booking, Booking.zoo_id == Zoo.id)

        .group_by(Zoo.name)

        .order_by(db.desc('bookings'))

        .all()

    )

    recent_payments = (

        db.session.query(SubscriptionPayment)

        .join(ZooSubscription)

        .join(Zoo)

        .order_by(SubscriptionPayment.paid_at.desc())

        .limit(15)

        .all()

    )

    try:

        from reportlab.lib.pagesizes import letter

        from reportlab.lib import colors

        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle

        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

        buffer = BytesIO()

        doc = SimpleDocTemplate(buffer, pagesize=letter, rightMargin=36, leftMargin=36, topMargin=36, bottomMargin=36)

        styles = getSampleStyleSheet()

        title_style = ParagraphStyle(

            'DocTitle',

            parent=styles['Heading1'],

            fontName='Helvetica-Bold',

            fontSize=18,

            leading=22,

            textColor=colors.HexColor('#1a4f32')

        )

        subtitle_style = ParagraphStyle(

            'DocSubtitle',

            parent=styles['Normal'],

            fontName='Helvetica',

            fontSize=9,

            leading=13,

            textColor=colors.HexColor('#64748b')

        )

        h2_style = ParagraphStyle(

            'SectionHeading',

            parent=styles['Heading2'],

            fontName='Helvetica-Bold',

            fontSize=12,

            leading=15,

            textColor=colors.HexColor('#0f172a'),

            spaceBefore=12,

            spaceAfter=5

        )

        cell_style = ParagraphStyle('Cell', parent=styles['Normal'], fontName='Helvetica', fontSize=8.5, leading=11)

        cell_bold = ParagraphStyle('CellBold', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=8.5, leading=11)

        elements = []

        elements.append(Paragraph("ZOOTIQUE — SUPER ADMIN PLATFORM REPORT", title_style))

        elements.append(Paragraph(f"Generated on {now.strftime('%B %d, %Y at %I:%M %p UTC')} | Confidential Analytics Summary", subtitle_style))

        elements.append(Spacer(1, 12))

        elements.append(Paragraph("Key Performance Metrics", h2_style))

        kpi_data = [

            [Paragraph("Metric", cell_bold), Paragraph("Value", cell_bold)],

            [Paragraph("Fiscal Year Revenue (YTD)", cell_style), Paragraph(f"PHP {yearly_income:,.2f}", cell_style)],

            [Paragraph("Total Lifetime Revenue", cell_style), Paragraph(f"PHP {total_revenue:,.2f}", cell_style)],

            [Paragraph("Active Partner Subscriptions", cell_style), Paragraph(str(active_subs), cell_style)],

            [Paragraph("Expired Subscriptions", cell_style), Paragraph(str(expired_subs), cell_style)],

        ]

        kpi_table = Table(kpi_data, colWidths=[330, 210])

        kpi_table.setStyle(TableStyle([

            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#f1f5f9')),

            ('TEXTCOLOR', (0, 0), (-1, 0), colors.HexColor('#0f172a')),

            ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#cbd5e1')),

            ('PADDING', (0, 0), (-1, -1), 5),

        ]))

        elements.append(kpi_table)

        elements.append(Spacer(1, 10))

        elements.append(Paragraph("Top Establishments Performance", h2_style))

        zoo_data = [[Paragraph("Establishment", cell_bold), Paragraph("Bookings", cell_bold), Paragraph("Visitors", cell_bold)]]

        for zp in zoo_perf[:8]:

            zoo_data.append([

                Paragraph(zp[0], cell_style),

                Paragraph(str(zp[1] or 0), cell_style),

                Paragraph(str(zp[2] or 0), cell_style),

            ])

        if len(zoo_data) == 1:

            zoo_data.append([Paragraph("No booking records available.", cell_style), Paragraph("—", cell_style), Paragraph("—", cell_style)])

        zoo_table = Table(zoo_data, colWidths=[300, 120, 120])

        zoo_table.setStyle(TableStyle([

            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#f1f5f9')),

            ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#cbd5e1')),

            ('PADDING', (0, 0), (-1, -1), 5),

        ]))

        elements.append(zoo_table)

        elements.append(Spacer(1, 10))

        elements.append(Paragraph("Recent Subscription Transactions", h2_style))

        tx_data = [[Paragraph("Date", cell_bold), Paragraph("Establishment", cell_bold), Paragraph("Plan", cell_bold), Paragraph("Amount", cell_bold), Paragraph("Status", cell_bold)]]

        for p in recent_payments[:12]:

            tx_data.append([

                Paragraph(p.paid_at.strftime('%Y-%m-%d') if p.paid_at else '—', cell_style),

                Paragraph(p.subscription.zoo.name if p.subscription and p.subscription.zoo else '—', cell_style),

                Paragraph(p.subscription.plan.name if p.subscription and p.subscription.plan else '—', cell_style),

                Paragraph(f"PHP {float(p.amount):,.2f}", cell_style),

                Paragraph(p.status or 'Paid', cell_style),

            ])

        if len(tx_data) == 1:

            tx_data.append([Paragraph("No transactions recorded.", cell_style), Paragraph("—", cell_style), Paragraph("—", cell_style), Paragraph("—", cell_style), Paragraph("—", cell_style)])

        tx_table = Table(tx_data, colWidths=[80, 190, 110, 100, 60])

        tx_table.setStyle(TableStyle([

            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#f1f5f9')),

            ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#cbd5e1')),

            ('PADDING', (0, 0), (-1, -1), 5),

        ]))

        elements.append(tx_table)

        doc.build(elements)

        buffer.seek(0)

        filename = f"zootique_analytics_report_{now.strftime('%Y%m%d')}.pdf"

        return send_file(buffer, as_attachment=True, download_name=filename, mimetype="application/pdf")

    except Exception as exc:

        current_app.logger.warning("ReportLab PDF generation fallback engaged: %s", exc)

        return render_template(

            "zootique_admin/reports_print.html",

            now=now,

            total_revenue=total_revenue,

            active_subs=active_subs,

            expired_subs=expired_subs,

            yearly_income=yearly_income,

            zoo_perf=zoo_perf,

            recent_payments=recent_payments,

        )

@admin_bp.get("/user-management")

def user_management():

    edit_user_id = request.args.get('edit_user')

    edit_user = db.session.get(User, int(edit_user_id)) if (edit_user_id and edit_user_id.isdigit()) else None

    if edit_user and edit_user.role != 'zoo_admin':

        flash('Only Zoo Admin users can be edited here.', 'error')

        edit_user = None

    users = (

        User.query

        .filter(User.role == 'zoo_admin')

        .order_by(User.full_name.asc(), User.email.asc())

        .all()

    )

    zoos = Zoo.query.order_by(Zoo.name.asc()).all()
    assigned_zoo_ids = {
        u.zoo_id
        for u in users
        if u.zoo_id is not None
    }

    user_rows = []

    for u in users:

        user_rows.append({

            'id': u.id,

            'full_name': u.full_name or '—',

            'email': u.email,

            'role': u.role,

            'assigned_zoo': u.zoo.name if u.zoo else '—',
            'zoo_id': u.zoo_id or '',
            'status': (u.status or 'active').title(),

        })

    return render_template(

        "zootique_admin/user_management.html",

        users=user_rows,
        zoos=zoos,
        assigned_facility_count=len(assigned_zoo_ids),
        edit_user=edit_user,
    )

@admin_bp.post('/user-management/users/save')

def save_user():

    user_id = request.form.get('user_id')

    full_name = (request.form.get('full_name') or '').strip()

    email = (request.form.get('email') or '').strip().lower()

    zoo_id = request.form.get('zoo_id')
    establishment_name = (request.form.get('establishment_name') or '').strip()

    status = (request.form.get('status') or 'active').strip().lower()

    password = request.form.get('password')

    def _back_to_form(edit_id: int | None = None):

        if edit_id is not None:

            return redirect(url_for('zootique_admin.user_management', edit_user=edit_id) + '#sa_user_form')

        return redirect(url_for('zootique_admin.user_management') + '#sa_user_form')

    if not email:

        flash('Email is required.', 'error')

        return _back_to_form(int(user_id) if (user_id and user_id.isdigit()) else None)

    if status not in ('active', 'suspended'):

        status = 'active'

    is_new_user = not (user_id and user_id.isdigit())

    if user_id and user_id.isdigit():

        user = db.session.get(User, int(user_id))

        if not user or user.role != 'zoo_admin':

            flash('User not found.', 'error')

            return redirect(url_for('zootique_admin.user_management'))

    else:

        # Do not add the new user to the session yet.

        # Adding first can trigger an autoflush during subsequent queries

        # (e.g., uniqueness checks), inserting an incomplete row.

        user = User(role='zoo_admin')

    # uniqueness check when changing/creating email

    existing_q = User.query.filter(User.email == email)

    if getattr(user, 'id', None) is not None:

        existing_q = existing_q.filter(User.id != user.id)

    existing = existing_q.first()

    if existing:

        flash('Email already exists.', 'error')

        return _back_to_form(user.id if getattr(user, 'id', None) else None)

    if not full_name:

        flash('Full name is required.', 'error')

        return _back_to_form(user.id if getattr(user, 'id', None) else None)

    generated_password = None

    if is_new_user and not password:

        generated_password = secrets.token_urlsafe(9)

        password = generated_password

    if password and len(password) < 8:

        flash('Password must be at least 8 characters.', 'error')

        return _back_to_form(user.id if getattr(user, 'id', None) else None)

    user.full_name = full_name
    user.email = email
    user.status = status
    user.role = 'zoo_admin'
    if is_new_user:
        matched_zoo = None
        if establishment_name:
            matched_zoo = Zoo.query.filter(db.func.lower(Zoo.name) == establishment_name.lower()).first()
            if not matched_zoo:
                matched_zoo = Zoo(name=establishment_name)
                db.session.add(matched_zoo)
                db.session.flush()
        if matched_zoo:
            user.zoo_id = matched_zoo.id
        elif zoo_id and zoo_id.isdigit():
            user.zoo_id = int(zoo_id)
        else:
            user.zoo_id = None
    elif zoo_id and zoo_id.isdigit():
        user.zoo_id = int(zoo_id)

    if password:

        user.set_password(password)

    if is_new_user:

        db.session.add(user)

    db.session.commit()

    if generated_password:

        flash(f'User saved. Temporary password for {user.email}: {generated_password}', 'success')

    else:

        flash('User saved.', 'success')

    return redirect(url_for('zootique_admin.user_management'))

@admin_bp.post('/user-management/users/<int:user_id>/toggle-status')

def toggle_user_status(user_id: int):

    user = db.session.get(User, user_id)

    if not user or user.role != 'zoo_admin':

        flash('User not found.', 'error')

        return redirect(url_for('zootique_admin.user_management'))

    current_status = (user.status or 'active').strip().lower()

    user.status = 'suspended' if current_status == 'active' else 'active'

    db.session.commit()

    flash('User status updated.', 'success')

    return redirect(url_for('zootique_admin.user_management'))

@admin_bp.post('/user-management/users/<int:user_id>/reset-password')

def reset_user_password(user_id: int):

    user = db.session.get(User, user_id)

    if not user or user.role != 'zoo_admin':

        flash('User not found.', 'error')

        return redirect(url_for('zootique_admin.user_management'))

    temp_password = secrets.token_urlsafe(9)

    user.set_password(temp_password)

    db.session.commit()

    flash(f"Temporary password for {user.email}: {temp_password}", 'success')

    return redirect(url_for('zootique_admin.user_management'))

@admin_bp.post('/user-management/users/<int:user_id>/delete')

def delete_user(user_id: int):

    user = db.session.get(User, user_id)

    if not user or user.role != 'zoo_admin':

        flash('User not found.', 'error')

        return redirect(url_for('zootique_admin.user_management'))

    assigned_zoo_id = user.zoo_id

    try:
        # A Zoo Admin owns the facility selected in the directory. Remove the
        # facility's dependent records before removing the account so the
        # dashboard, visitor directory, and approved queue cannot retain stale
        # references.
        if assigned_zoo_id is not None:
            related_registration_query = EstablishmentRegistration.query.filter(
                or_(
                    EstablishmentRegistration.zoo_id == assigned_zoo_id,
                    EstablishmentRegistration.admin_email == user.email,
                )
            )
            related_registration_rows = related_registration_query.with_entities(
                EstablishmentRegistration.id,
                EstablishmentRegistration.zoo_id,
            ).all()
            related_registration_ids = [registration_id for registration_id, _ in related_registration_rows]
            related_registration_zoo_ids = {
                zoo_id for _, zoo_id in related_registration_rows if zoo_id is not None
            }

            mapped_models = list(db.Model.registry.mappers)
            for mapper in mapped_models:
                model = mapper.class_
                table = model.__table__
                if model in (Zoo, User, EstablishmentRegistration) or 'zoo_id' not in table.c:
                    continue
                db.session.query(model).filter(table.c.zoo_id == assigned_zoo_id).delete(
                    synchronize_session=False
                )

            related_registration_zoo_ids.add(assigned_zoo_id)
            db.session.query(SystemSetting).filter(
                SystemSetting.key.in_(
                    f'landing_carousel:{zoo_id}' for zoo_id in related_registration_zoo_ids
                )
            ).delete(synchronize_session=False)
            db.session.query(RegistrationEmailAttempt).filter(
                RegistrationEmailAttempt.registration_id.in_(
                    related_registration_ids or [0]
                )
            ).delete(synchronize_session=False)
            db.session.query(EstablishmentRegistration).filter(
                EstablishmentRegistration.id.in_(related_registration_ids or [0])
            ).delete(synchronize_session=False)

            db.session.query(User).filter(User.zoo_id == assigned_zoo_id).delete(
                synchronize_session=False
            )
            db.session.query(Zoo).filter(Zoo.id == assigned_zoo_id).delete(
                synchronize_session=False
            )
        else:
            db.session.delete(user)

        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Failed to delete Zoo Admin %s and related facility data", user_id)
        flash('Administrator could not be deleted. No data was changed.', 'error')
        return redirect(url_for('zootique_admin.user_management'))

    flash('Administrator and all data belonging to the assigned facility were deleted.', 'success')

    return redirect(url_for('zootique_admin.user_management'))

@admin_bp.get("/users")

def user_management_legacy_redirect():

    return redirect(url_for('zootique_admin.user_management'), code=301)

@admin_bp.get('/settings')

def settings():

    user = _current_user()

    if not user:

        return redirect(url_for('auth.login', module_name='zootique_admin'))

    return render_template('zootique_admin/settings.html', user=user)

@admin_bp.get('/profile')

def profile():

    return redirect(url_for('zootique_admin.settings'))

@admin_bp.post('/settings/profile')

def update_profile():

    user = _current_user()

    if not user:

        return redirect(url_for('auth.login', module_name='zootique_admin'))

    full_name = (request.form.get('full_name') or '').strip()

    username = (request.form.get('username') or '').strip() or None

    email = (request.form.get('email') or '').strip().lower()

    if not full_name or not email:

        flash('Full name and email are required.', 'error')

        return redirect(url_for('zootique_admin.settings'))

    if email and email != user.email:

        if User.query.filter(User.email == email, User.id != user.id).first():

            flash('Email already exists.', 'error')

            return redirect(url_for('zootique_admin.settings'))

        user.email = email

    if username != user.username:

        if username:

            if User.query.filter(User.username == username, User.id != user.id).first():

                flash('Username already exists.', 'error')

                return redirect(url_for('zootique_admin.settings'))

        user.username = username

    user.full_name = full_name

    file = request.files.get('profile_picture')

    if file and file.filename:

        uploaded_url = _save_uploaded_image(file, 'profile_pictures')

        if uploaded_url:

            user.profile_image = uploaded_url

            session['profile_image'] = uploaded_url

    db.session.commit()

    session['full_name'] = user.full_name
    session['username'] = user.username

    if user.profile_image:

        session['profile_image'] = user.profile_image

    auth_by_role = session.get('auth_by_role')
    if isinstance(auth_by_role, dict) and 'zootique_admin' in auth_by_role:
        auth_by_role['zootique_admin']['full_name'] = user.full_name
        auth_by_role['zootique_admin']['profile_image'] = user.profile_image
        session['auth_by_role'] = auth_by_role

    session.modified = True

    flash('Profile updated successfully.', 'success')

    return redirect(url_for('zootique_admin.settings'))

@admin_bp.post('/settings/security')

def update_security():

    user = _current_user()

    if not user:

        return redirect(url_for('auth.login', module_name='zootique_admin'))

    current_password = request.form.get('current_password') or ''

    new_password = request.form.get('new_password') or ''

    confirm_password = request.form.get('confirm_password') or ''

    if not user.check_password(current_password):

        flash('Current password is incorrect.', 'error')

        return redirect(url_for('zootique_admin.settings'))

    if not new_password:

        flash('Please enter a new password.', 'error')

        return redirect(url_for('zootique_admin.settings'))

    if new_password != confirm_password:

        flash('New password and confirmation do not match.', 'error')

        return redirect(url_for('zootique_admin.settings'))

    if len(new_password) < 8:

        flash('New password must be at least 8 characters.', 'error')

        return redirect(url_for('zootique_admin.settings'))

    user.set_password(new_password)

    db.session.commit()

    flash('Security settings updated.', 'success')

    return redirect(url_for('zootique_admin.settings'))

# =========================================================================

# ESTABLISHMENT TYPES MANAGEMENT

# =========================================================================

@admin_bp.get('/establishment-types')

def establishment_types():

    user = _current_user()

    if not user:

        return redirect(url_for('auth.login', module_name='zootique_admin'))

    types = EstablishmentType.query.order_by(EstablishmentType.created_at.desc()).all()

    return render_template('zootique_admin/establishment_types.html', establishment_types=types, user=user)

@admin_bp.route('/establishment-types/save', methods=['GET', 'POST'])

def save_establishment_type():

    user = _current_user()

    if not user:

        return redirect(url_for('auth.login', module_name='zootique_admin'))

    if request.method == 'GET':

        return redirect(url_for('zootique_admin.establishment_types'))

    type_id = request.form.get('type_id')

    name = (request.form.get('name') or '').strip()

    description = (request.form.get('description') or '').strip() or None

    icon_class = (request.form.get('icon_class') or '').strip() or 'fa-solid fa-tree'

    is_active = request.form.get('is_active') == '1'

    if not name:

        flash('Establishment type name is required.', 'error')

        return redirect(url_for('zootique_admin.establishment_types'))

    if type_id and type_id.isdigit():

        et = db.session.get(EstablishmentType, int(type_id))

        if not et:

            flash('Establishment type not found.', 'error')

            return redirect(url_for('zootique_admin.establishment_types'))

        existing = EstablishmentType.query.filter(EstablishmentType.name == name, EstablishmentType.id != et.id).first()

        if existing:

            flash(f'An establishment type named "{name}" already exists.', 'error')

            return redirect(url_for('zootique_admin.establishment_types'))

        et.name = name

        et.description = description

        et.icon_class = icon_class

        et.is_active = is_active

        flash(f'Establishment type "{name}" updated successfully.', 'success')

    else:

        existing = EstablishmentType.query.filter_by(name=name).first()

        if existing:

            flash(f'An establishment type named "{name}" already exists.', 'error')

            return redirect(url_for('zootique_admin.establishment_types'))

        et = EstablishmentType(name=name, description=description, icon_class=icon_class, is_active=is_active)

        db.session.add(et)

        flash(f'Establishment type "{name}" created successfully.', 'success')

    db.session.commit()

    return redirect(url_for('zootique_admin.establishment_types'))

@admin_bp.route('/establishment-types/<int:type_id>/toggle-status', methods=['GET', 'POST'])

def toggle_establishment_type_status(type_id: int):

    user = _current_user()

    if not user:

        return redirect(url_for('auth.login', module_name='zootique_admin'))

    if request.method == 'GET':

        return redirect(url_for('zootique_admin.establishment_types'))

    et = db.session.get(EstablishmentType, type_id)

    if not et:

        flash('Establishment type not found.', 'error')

        return redirect(url_for('zootique_admin.establishment_types'))

    et.is_active = not et.is_active

    db.session.commit()

    status_label = "activated" if et.is_active else "deactivated"

    flash(f'Establishment type "{et.name}" {status_label}.', 'success')

    return redirect(url_for('zootique_admin.establishment_types'))

@admin_bp.route('/establishment-types/<int:type_id>/delete', methods=['GET', 'POST'])

def delete_establishment_type(type_id: int):

    user = _current_user()

    if not user:

        return redirect(url_for('auth.login', module_name='zootique_admin'))

    if request.method == 'GET':

        return redirect(url_for('zootique_admin.establishment_types'))

    et = db.session.get(EstablishmentType, type_id)

    if not et:

        flash('Establishment type not found.', 'error')

        return redirect(url_for('zootique_admin.establishment_types'))

    # Reassign any zoos or registrations using this type to 'Other' so deletion succeeds cleanly

    Zoo.query.filter(Zoo.type.ilike(et.name)).update({Zoo.type: 'Other'}, synchronize_session=False)

    EstablishmentRegistration.query.filter(EstablishmentRegistration.establishment_type.ilike(et.name)).update(

        {EstablishmentRegistration.establishment_type: 'Other'}, synchronize_session=False

    )

    db.session.delete(et)

    db.session.commit()

    flash(f'Establishment type "{et.name}" deleted successfully.', 'success')

    return redirect(url_for('zootique_admin.establishment_types'))
