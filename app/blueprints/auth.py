from datetime import timedelta
import re
from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required, login_user, logout_user
from .. import db, limiter
from ..models import ROLE_COMPANY_ADMIN, ROLE_SERVICE_TECHNICIAN, ROLE_STORE_MANAGER, ROLE_SUPPORT_AGENT, User, utcnow
from ..services.rbac import get_effective_role
from ..services.security import audit, generate_token, hash_secret, is_locked, login_failed, login_ok, verify_secret

bp = Blueprint("auth", __name__)


def _home_endpoint_for(user):
    if user.is_super_admin:
        return "admin.panel"
    eff = get_effective_role(user)
    if eff == ROLE_SERVICE_TECHNICIAN:
        return "service_centre.technician_jobs"
    if eff == ROLE_STORE_MANAGER:
        return "company.store_dashboard"
    if eff == ROLE_SUPPORT_AGENT:
        return "company.support_dashboard"
    if eff == ROLE_COMPANY_ADMIN:
        return "company.dashboard"
    return "vault.dashboard"


@bp.route("/register", methods=["GET", "POST"])
@limiter.limit("10/minute", methods=["POST"])
def register():
    if request.method == "POST":
        n, e, p = (request.form.get(k, "").strip() for k in ("name", "email", "password"))
        phone = request.form.get("phone", "").strip()
        e = e.lower()
        if not n or not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", e):
            flash("Enter your name and a valid email address.", "danger")
        elif len(p) < 6 or p != request.form.get("confirm", ""):
            flash("Password must be 6+ characters and match the confirmation.", "danger")
        elif User.query.filter_by(email=e).first():
            flash("That email is already registered.", "danger")
        else:
            u = User(name=n, email=e, phone=phone, role="CUSTOMER")
            u.set_password(p)
            db.session.add(u)
            db.session.commit()
            audit("register", e, u.id)
            flash("Account created. Please log in.", "success")
            return redirect(url_for("auth.login"))
    return render_template("register.html")


@bp.route("/login", methods=["GET", "POST"])
@limiter.limit("10/minute", methods=["POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for(_home_endpoint_for(current_user)))
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        u = User.query.filter_by(email=email).first()
        if u and is_locked(u):
            flash("Too many failed attempts. This account is locked for 15 minutes.", "danger")
        elif u and u.check_password(request.form.get("password", "")):
            if not u.active:
                flash("This account has been disabled by the administrator.", "danger")
            else:
                login_ok(u)
                login_user(u)
                audit("login", email, u.id, u.active_company_id)
                return redirect(url_for(_home_endpoint_for(u)))
        else:
            if u:
                login_failed(u)
            audit("login_failed", email[:100], u.id if u else None)
            flash("Invalid email or password.", "danger")
    return render_template("login.html")


@bp.route("/logout", methods=["POST"])
@login_required
def logout():
    audit("logout", current_user.email, current_user.id, current_user.active_company_id)
    logout_user()
    return redirect(url_for("auth.login"))


@bp.route("/forgot-password", methods=["GET", "POST"])
@limiter.limit("10/minute", methods=["POST"])
def forgot_password():
    reset_link = None
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        u = User.query.filter_by(email=email, active=True).first()
        if u:
            raw = generate_token(24)
            u.password_reset_token_hash = hash_secret(raw)
            u.password_reset_expires_at = utcnow() + timedelta(minutes=30)
            db.session.commit()
            audit("password_reset_requested", email, u.id)
            reset_link = url_for("auth.reset_password", token=raw, email=email)
        flash("If that email is registered, password reset instructions have been generated.", "info")
    return render_template("forgot_password.html", reset_link=reset_link)


@bp.route("/reset-password/<token>", methods=["GET", "POST"])
@limiter.limit("10/minute", methods=["POST"])
def reset_password(token):
    email = request.args.get("email", "").strip().lower() or request.form.get("email", "").strip().lower()
    if request.method == "POST":
        p = request.form.get("password", "")
        confirm = request.form.get("confirm", "")
        u = User.query.filter_by(email=email, active=True).first()
        if (
            not u
            or not u.password_reset_expires_at
            or u.password_reset_expires_at < utcnow()
            or not verify_secret(token, u.password_reset_token_hash)
        ):
            flash("Invalid or expired password reset link.", "danger")
            return redirect(url_for("auth.login"))
        if len(p) < 6 or p != confirm:
            flash("Password must be 6+ characters and match confirmation.", "danger")
        else:
            u.set_password(p)
            u.password_reset_token_hash = None
            u.password_reset_expires_at = None
            db.session.commit()
            audit("password_reset_completed", u.email, u.id)
            flash("Password updated. Please log in.", "success")
            return redirect(url_for("auth.login"))
    return render_template("reset_password.html", token=token, email=email)
