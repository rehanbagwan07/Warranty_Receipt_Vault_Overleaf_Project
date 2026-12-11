"""Centralized notification service with templates, delivery history & retry support."""
from flask import current_app
from .. import db
from ..models import Notification, User, utcnow
from .reminders import send_email

TEMPLATES = {
    "claim.submitted": (
        "Claim {claim_number} submitted",
        "Your warranty claim {claim_number} for {product} has been submitted and queued for review.",
    ),
    "claim.status_changed": (
        "Claim {claim_number} updated to {status}",
        "Your claim {claim_number} ({product}) status changed from {old_status} to {status}. {remarks}",
    ),
    "claim.approved": (
        "Claim {claim_number} approved",
        "Great news! Your warranty claim {claim_number} for {product} has been approved. {remarks}",
    ),
    "claim.rejected": (
        "Claim {claim_number} rejected",
        "Your warranty claim {claim_number} for {product} was rejected. Reason: {reason}",
    ),
    "service.assigned": (
        "Service centre / technician assigned ({claim_number})",
        "Claim {claim_number} for {product} has been assigned to {service_centre}.",
    ),
    "repair.updated": (
        "Repair update for {product}",
        "Repair status for claim {claim_number} is now {status}. {remarks}",
    ),
    "repair.completed": (
        "Repair completed for {product}",
        "Your repair for {product} (claim {claim_number}) is complete. Please review and submit feedback.",
    ),
    "appointment.booked": (
        "Appointment {appointment_ref} confirmed",
        "Service appointment {appointment_ref} at {service_centre} on {date} ({slot}) is scheduled.",
    ),
    "appointment.rescheduled": (
        "Appointment {appointment_ref} rescheduled",
        "Your appointment {appointment_ref} has been rescheduled to {date} ({slot}).",
    ),
    "appointment.cancelled": (
        "Appointment {appointment_ref} cancelled",
        "Your appointment {appointment_ref} has been cancelled.",
    ),
    "transfer.initiated": (
        "Ownership transfer requested for {product}",
        "A product ownership transfer ({transfer_ref}) for {product} has been initiated to {to_email}.",
    ),
    "transfer.completed": (
        "Ownership transfer completed for {product}",
        "Ownership transfer {transfer_ref} for {product} has completed. Warranty history has been preserved.",
    ),
    "transfer.rejected": (
        "Ownership transfer rejected ({transfer_ref})",
        "Ownership transfer {transfer_ref} for {product} was rejected. {reason}",
    ),
    "warranty.expiring_soon": (
        "Warranty expiring soon: {product}",
        "Your warranty for {product} expires on {expiry_date} ({days_left} days left).",
    ),
}


def render_template_text(event_type, context):
    tpl = TEMPLATES.get(event_type)
    if not tpl:
        return context.get("title", "Notification"), context.get("message", "")
    title_tpl, msg_tpl = tpl
    safe_ctx = {k: ("" if v is None else v) for k, v in context.items()}
    try:
        return title_tpl.format(**safe_ctx)[:160], msg_tpl.format(**safe_ctx).strip()
    except KeyError:
        return title_tpl[:160], msg_tpl


def notify_user(user_id, event_type, title=None, message=None, context=None, company_id=None,
                link_url="", send_mail=True, commit=True):
    """Create an in-app notification and optionally dispatch an email with delivery tracking."""
    user = db.session.get(User, user_id)
    if not user:
        return None
    ctx = context or {}
    if title is None or message is None:
        rt, rm = render_template_text(event_type, ctx)
        title = title or rt
        message = message or rm

    channel = "in_app"
    delivery_status = "delivered"
    err_msg = ""

    if send_mail and user.email_alerts and current_app.config.get("MAIL_SERVER") and current_app.config.get("MAIL_USERNAME"):
        channel = "both"
        ok = send_email(current_app._get_current_object(), user.email, title, message)
        if not ok:
            delivery_status = "failed"
            err_msg = "SMTP delivery failed"

    n = Notification(
        user_id=user.id,
        company_id=company_id,
        event_type=event_type,
        title=title[:160],
        message=message,
        link_url=link_url[:250],
        channel=channel,
        delivery_status=delivery_status,
        error_message=err_msg,
    )
    db.session.add(n)
    if commit:
        db.session.commit()
    return n


def mark_read(notification_id, user_id):
    n = db.session.get(Notification, notification_id)
    if not n or n.user_id != user_id:
        return False
    n.is_read = True
    n.read_at = utcnow()
    db.session.commit()
    return True


def mark_all_read(user_id):
    Notification.query.filter_by(user_id=user_id, is_read=False).update(
        {"is_read": True, "read_at": utcnow()}
    )
    db.session.commit()


def retry_failed_notifications(app, max_retries=3):
    """Retry failed email notifications."""
    retried = 0
    with app.app_context():
        failed = Notification.query.filter(
            Notification.delivery_status == "failed",
            Notification.retry_count < max_retries,
        ).all()
        for n in failed:
            u = db.session.get(User, n.user_id)
            n.retry_count += 1
            if u and send_email(app, u.email, n.title, n.message):
                n.delivery_status = "delivered"
                n.error_message = ""
                retried += 1
        db.session.commit()
    return retried
