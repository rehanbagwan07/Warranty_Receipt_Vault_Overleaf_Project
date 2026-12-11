from functools import wraps
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from .. import db
from ..models import (
    AuditLog,
    Claim,
    Company,
    Item,
    ServiceAppointment,
    ServiceCentre,
    User,
    utcnow,
)
from ..services.security import audit
from ..services.uploads import remove_private_file

bp = Blueprint("admin", __name__, url_prefix="/admin")


def admin_required(f):
    @wraps(f)
    @login_required
    def w(*a, **k):
        if not current_user.is_super_admin:
            abort(403)
        return f(*a, **k)
    return w


def _get(model, pk):
    obj = db.session.get(model, pk)
    if obj is None:
        abort(404)
    return obj


@bp.route("/")
@admin_required
def panel():
    q = request.args.get("q", "").strip()
    uq = User.query.filter(~User.role.in_(["admin", "SUPER_ADMIN"]))
    if q:
        uq = uq.filter(db.or_(User.name.ilike(f"%{q}%"), User.email.ilike(f"%{q}%")))

    companies = Company.query.order_by(Company.created_at.desc()).all()
    items = Item.query.filter_by(soft_deleted=False).order_by(Item.created_at.desc()).limit(50).all()
    all_items = Item.query.filter_by(soft_deleted=False).all()
    stats = {
        "companies": len(companies),
        "active_tenants": sum(1 for c in companies if c.status == "active"),
        "suspended_tenants": sum(1 for c in companies if c.status == "suspended"),
        "users": User.query.count(),
        "items": len(all_items),
        "claims": Claim.query.count(),
        "service_centres": ServiceCentre.query.count(),
        "appointments": ServiceAppointment.query.count(),
        "expired": sum(1 for i in all_items if i.status == "Expired"),
    }
    try:
        db.session.execute(db.text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False
    logs = AuditLog.query.order_by(AuditLog.id.desc()).limit(25).all()
    return render_template(
        "admin.html",
        users=uq.order_by(User.id.desc()).limit(100).all(),
        companies=companies,
        items=items,
        stats=stats,
        q=q,
        logs=logs,
        db_ok=db_ok,
    )


@bp.route("/companies/<int:cid>/toggle-status", methods=["POST"])
@admin_required
def toggle_company(cid):
    comp = _get(Company, cid)
    comp.status = "suspended" if comp.status == "active" else "active"
    comp.updated_at = utcnow()
    db.session.commit()
    audit(f"company_{comp.status}", comp.name, current_user.id, comp.id, "company", comp.id)
    flash(f"Company '{comp.name}' is now {comp.status}.", "info")
    return redirect(url_for("admin.panel"))


@bp.route("/users/<int:uid>/toggle", methods=["POST"])
@admin_required
def toggle(uid):
    u = _get(User, uid)
    if u.is_super_admin:
        abort(403)
    u.active = not u.active
    db.session.commit()
    audit("user_enabled" if u.active else "user_disabled", u.email, current_user.id, None, "user", u.id)
    flash(f"{u.email} {'enabled' if u.active else 'disabled'}.", "info")
    return redirect(url_for("admin.panel"))


@bp.route("/users/<int:uid>/delete", methods=["POST"])
@admin_required
def delete_user(uid):
    u = _get(User, uid)
    if u.is_super_admin:
        abort(403)
    audit("user_deleted", u.email, current_user.id, None, "user", u.id)
    for i in u.items:
        _rm(i)
    db.session.delete(u)
    db.session.commit()
    flash("User and their records deleted.", "info")
    return redirect(url_for("admin.panel"))


@bp.route("/items/<int:iid>/delete", methods=["POST"])
@admin_required
def delete_item(iid):
    i = _get(Item, iid)
    audit("admin_item_removed", i.title, current_user.id, i.company_id, "item", i.id)
    _rm(i)
    db.session.delete(i)
    db.session.commit()
    flash("Record removed.", "info")
    return redirect(url_for("admin.panel"))


def _rm(item):
    if item.file:
        remove_private_file(item.file)
