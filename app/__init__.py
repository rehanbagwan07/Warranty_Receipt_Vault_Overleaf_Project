import os
from flask import Flask, jsonify, render_template, request
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_login import LoginManager
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from flask_wtf import CSRFProtect
from config import Config

db = SQLAlchemy()
login = LoginManager()
csrf = CSRFProtect()
migrate = Migrate()
limiter = Limiter(key_func=get_remote_address)
login.login_view = "auth.login"
login.login_message_category = "warning"

ERRORS = {
    403: "You do not have permission to view this page.",
    404: "The page or record was not found.",
    405: "Method not allowed.",
    413: "File too large. Maximum size is 5 MB.",
    429: "Too many requests. Please slow down and try again shortly.",
    500: "Something went wrong on our side.",
}


def seed_admin(app):
    from .models import ROLE_SUPER_ADMIN, User

    if not User.query.filter(User.role.in_(["admin", ROLE_SUPER_ADMIN])).first():
        a = User(name="Super Administrator", email=app.config["ADMIN_EMAIL"], role=ROLE_SUPER_ADMIN)
        a.set_password(app.config["ADMIN_PASSWORD"])
        db.session.add(a)
        db.session.commit()
        return True
    return False


def create_app(config=Config):
    app = Flask(__name__)
    app.config.from_object(config)
    if os.environ.get("FLASK_ENV") == "production" and app.config["SECRET_KEY"].startswith("dev-"):
        raise RuntimeError("Set a strong SECRET_KEY in production.")
    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)

    db.init_app(app)
    migrate.init_app(app, db)
    login.init_app(app)
    csrf.init_app(app)
    limiter.init_app(app)

    from .blueprints import admin, api, auth, claims, company, ownership, service_centre, vault

    for b in (auth.bp, vault.bp, admin.bp, api.bp, company.bp, claims.bp, service_centre.bp, ownership.bp):
        app.register_blueprint(b)
    csrf.exempt(api.bp)  # API uses bearer tokens, not cookies

    from .models import CompanyMembership, Notification, User
    from .services import observability
    from .services.rbac import get_active_company, get_effective_role, seed_rbac
    from .services.tasks import init_celery

    observability.init(app)
    init_celery(app)

    @login.user_loader
    def load_user(uid):
        return db.session.get(User, int(uid))

    app.jinja_env.filters["badge"] = lambda s: {
        "Active": "success",
        "Expiring Soon": "warning",
        "Expired": "danger",
        "DRAFT": "secondary",
        "SUBMITTED": "info",
        "UNDER_DOCUMENT_REVIEW": "primary",
        "UNDER_TECHNICAL_REVIEW": "primary",
        "APPROVED": "success",
        "REJECTED": "danger",
        "SERVICE_ASSIGNED": "info",
        "REPAIR_IN_PROGRESS": "warning",
        "WAITING_FOR_PARTS": "warning",
        "REPAIR_COMPLETED": "success",
        "RESOLVED": "success",
        "CANCELLED": "secondary",
        "active": "success",
        "suspended": "danger",
        "scheduled": "info",
        "confirmed": "primary",
        "rescheduled": "warning",
        "in_progress": "warning",
        "completed": "success",
        "cancelled": "secondary",
        "pending": "warning",
        "verified": "info",
        "accepted": "success",
        "rejected": "danger",
        "expired": "secondary",
    }.get(s, "secondary")

    def handle(e):
        code = getattr(e, "code", 500) or 500
        msg = ERRORS.get(code, "Unexpected error.")
        if request.path.startswith("/api/"):
            return jsonify(error=msg), code
        return render_template("error.html", code=code, msg=msg), code

    for code in ERRORS:
        app.register_error_handler(code, handle)

    @app.context_processor
    def nav_notifications():
        from flask_login import current_user

        if not current_user.is_authenticated:
            return {}
        active_comp = get_active_company(current_user)
        eff_role = get_effective_role(current_user, company_id=active_comp.id if active_comp else None)
        memberships = (
            CompanyMembership.query.filter_by(user_id=current_user.id, active=True).all()
            if not current_user.is_super_admin
            else []
        )
        notifs = (
            Notification.query.filter_by(user_id=current_user.id)
            .order_by(Notification.created_at.desc())
            .limit(8)
            .all()
        )
        unread_cnt = Notification.query.filter_by(user_id=current_user.id, is_read=False).count()

        if current_user.is_super_admin:
            return {
                "nav_active_company": active_comp,
                "nav_effective_role": eff_role,
                "nav_memberships": memberships,
                "nav_notifications": notifs,
                "nav_unread_count": unread_cnt,
            }

        rows = sorted(
            (
                i
                for i in current_user.items
                if not i.soft_deleted and i.days_left is not None and 0 <= i.days_left <= (current_user.remind_days or 30)
            ),
            key=lambda i: i.days_left,
        )
        return {
            "nav_alerts": rows[:6],
            "nav_alert_count": len(rows),
            "nav_active_company": active_comp,
            "nav_effective_role": eff_role,
            "nav_memberships": memberships,
            "nav_notifications": notifs,
            "nav_unread_count": unread_cnt,
        }

    @app.get("/health")
    def health():
        try:
            db.session.execute(db.text("SELECT 1"))
            ok = True
        except Exception:
            ok = False
        return jsonify(status="ok" if ok else "degraded", database=ok), (200 if ok else 503)

    if app.config["AUTO_CREATE_DB"]:
        with app.app_context():
            db.create_all()
            seed_rbac()
            seed_admin(app)
            if os.environ.get("SEED_DEMO") == "1":
                from .services.demo import seed_demo

                seed_demo()

    from .services.notifications import retry_failed_notifications
    from .services.reminders import run_reminders

    @app.cli.command("send-reminders")
    def send_reminders_cmd():
        """Send expiry reminders now."""
        print(f"{run_reminders(app)} reminder(s) processed")

    @app.cli.command("retry-notifications")
    def retry_notifications_cmd():
        """Retry failed email notifications."""
        print(f"{retry_failed_notifications(app)} notification(s) retried")

    @app.cli.command("seed-demo")
    def seed_demo_cmd():
        """Create realistic enterprise demo data (development-only)."""
        from .services.demo import seed_demo

        print("demo data created" if seed_demo() else "demo data already exists")

    @app.cli.command("seed-admin")
    def seed_admin_cmd():
        """Create the super admin account if missing."""
        seed_rbac()
        print("admin created" if seed_admin(app) else "admin already exists")

    if app.config["SCHEDULER"] and (not app.debug or os.environ.get("WERKZEUG_RUN_MAIN") == "true"):
        from apscheduler.schedulers.background import BackgroundScheduler

        s = BackgroundScheduler()
        s.add_job(lambda: run_reminders(app), "cron", hour=9)
        s.add_job(lambda: retry_failed_notifications(app), "interval", minutes=30)
        s.start()
    return app
