"""Expiry reminders (FR14): daily scheduler job, `flask send-reminders`, in-app + optional email."""
import smtplib
from email.message import EmailMessage
from .. import db
from ..models import Notification, User


def send_email(app, to, subject, body):
    c = app.config
    if not c["MAIL_SERVER"] or not c["MAIL_USERNAME"]:
        return False
    try:
        m = EmailMessage()
        m["Subject"], m["From"], m["To"] = subject, c["MAIL_FROM"], to
        m.set_content(body)
        with smtplib.SMTP(c["MAIL_SERVER"], c["MAIL_PORT"], timeout=15) as s:
            s.starttls()
            s.login(c["MAIL_USERNAME"], c["MAIL_PASSWORD"])
            s.send_message(m)
        return True
    except Exception as e:
        app.logger.warning("Reminder email failed: %s", e)
        return False


def run_reminders(app):
    n = 0
    with app.app_context():
        for u in User.query.filter(User.active.is_(True), User.role.in_(["user", "CUSTOMER"])).all():
            due = [
                i
                for i in u.items
                if not i.soft_deleted
                and not i.reminded
                and i.days_left is not None
                and 0 <= i.days_left <= (u.remind_days or 30)
            ]
            if not due:
                continue
            if u.email_alerts:
                lines = "\n".join(
                    f"- {i.title}: expires {i.expiry_date} ({i.days_left} days left)" for i in due
                )
                send_email(
                    app,
                    u.email,
                    "Warranty expiring soon - Receipt Vault",
                    f"Hello {u.name},\n\nThese warranties are expiring soon:\n{lines}\n\nClaim or repair before they lapse.",
                )
            for i in due:
                db.session.add(
                    Notification(
                        user_id=u.id,
                        company_id=i.company_id,
                        event_type="warranty.expiring_soon",
                        title=f"Warranty expiring soon: {i.title}"[:160],
                        message=f"Expires on {i.expiry_date} ({i.days_left} days left).",
                        link_url=f"/items/{i.id}",
                        channel="in_app",
                        delivery_status="delivered",
                    )
                )
                i.reminded = True
                n += 1
        db.session.commit()
    return n
