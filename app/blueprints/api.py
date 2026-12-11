"""Versioned Enterprise REST API (JWT + RBAC + Multi-Tenancy). Docs at /api/docs."""
from datetime import date, timedelta
from functools import wraps
import re
import jwt
from flask import Blueprint, current_app, g, jsonify, request
from .. import db, limiter
from ..models import (
    Claim,
    Company,
    CompanyMembership,
    DamageAssessment,
    Item,
    Notification,
    OwnershipTransfer,
    ROLE_COMPANY_ADMIN,
    ROLE_CUSTOMER,
    ROLE_SERVICE_TECHNICIAN,
    ROLE_STORE_MANAGER,
    ROLE_SUPPORT_AGENT,
    ServiceAppointment,
    ServiceCentre,
    ServiceHistory,
    TechnicianProfile,
    User,
    WarrantyCoverage,
    utcnow,
)
from ..services.claims import attach_claim_document, submit_claim, transition_claim
from ..services.damage_ai import assess_claim_image, submit_human_review
from ..services.notifications import mark_read
from ..services.openapi import SWAGGER_HTML, build_spec
from ..services.ownership import (
    accept_transfer,
    cancel_transfer,
    initiate_transfer,
    reject_transfer,
    verify_transfer,
)
from ..services.rbac import (
    can_assign_role,
    get_active_company,
    get_effective_role,
    get_membership,
    has_role,
    role_required,
)
from ..services.security import (
    audit,
    create_jwt,
    decode_jwt,
    generate_token,
    hash_secret,
    is_locked,
    login_failed,
    login_ok,
    revoke_jwt,
    verify_secret,
)
from ..services.service_centre import (
    add_technician,
    book_appointment,
    cancel_appointment,
    create_service_centre,
    get_available_slots,
    reschedule_appointment,
    update_repair_progress,
)
from ..services.uploads import ingest

bp = Blueprint("api", __name__, url_prefix="/api")
V = "/v1"


def err(msg, code=400):
    return jsonify(error=msg), code


def auth_required(f):
    @wraps(f)
    def w(*a, **k):
        h = request.headers.get("Authorization", "")
        if not h.startswith("Bearer "):
            return err("Missing bearer token", 401)
        try:
            data = decode_jwt(h[7:], expected_type="access")
        except jwt.PyJWTError:
            return err("Invalid or expired token", 401)
        u = db.session.get(User, int(data["sub"]))
        if not u or not u.active:
            return err("User not found or disabled", 401)
        g.user = u
        g.jwt_payload = data
        hdr_cid = request.headers.get("X-Company-ID", type=int)
        if hdr_cid:
            g.active_company_id = hdr_cid
        return f(*a, **k)
    return w


def _resolve_company_for_api(cid=None):
    target_cid = cid or request.headers.get("X-Company-ID", type=int) or request.args.get("company_id", type=int) or g.user.active_company_id
    if not target_cid:
        comp = get_active_company(g.user)
        return comp, None if comp else ("No active company workspace selected", 400)
    comp = db.session.get(Company, target_cid)
    if not comp:
        return None, ("Company not found", 404)
    if not g.user.is_super_admin and not get_membership(g.user, comp.id):
        return None, ("Access denied: not a member of this company", 403)
    if not comp.is_active and not g.user.is_super_admin:
        return None, ("Company workspace is suspended", 403)
    return comp, None


def _can_access_claim(claim):
    if g.user.is_super_admin:
        return True
    if claim.user_id == g.user.id or (claim.item and claim.item.user_id == g.user.id):
        return True
    if claim.company_id:
        m = get_membership(g.user, claim.company_id)
        if m and m.role_name in (ROLE_COMPANY_ADMIN, ROLE_STORE_MANAGER, ROLE_SUPPORT_AGENT):
            return True
        if m and m.role_name == ROLE_SERVICE_TECHNICIAN:
            tech = TechnicianProfile.query.filter_by(user_id=g.user.id, company_id=claim.company_id, active=True).first()
            return bool(tech and claim.assigned_technician_id == tech.id)
    return False


def mine(iid):
    it = db.session.get(Item, iid)
    if not it or it.soft_deleted:
        return None
    if it.user_id == g.user.id:
        return it
    if it.company_id and (g.user.is_super_admin or has_role(g.user, ROLE_COMPANY_ADMIN, ROLE_STORE_MANAGER, ROLE_SUPPORT_AGENT, company_id=it.company_id)):
        return it
    return None


def apply(it, d):
    try:
        if "purchase_date" in d:
            it.purchase_date = date.fromisoformat(d["purchase_date"]) if d["purchase_date"] else None
        if "amount" in d:
            it.amount = float(d["amount"]) if d["amount"] not in (None, "") else None
        if "warranty_months" in d:
            it.warranty_months = int(d["warranty_months"])
    except (ValueError, TypeError):
        return "Invalid purchase_date (YYYY-MM-DD), amount or warranty_months"
    if (it.warranty_months or 0) < 0 or (it.amount is not None and it.amount < 0):
        return "Negative values are not allowed"
    for k in ("product", "brand", "manufacturer", "model_number", "store", "invoice_number", "serial", "imei", "notes"):
        if k in d:
            setattr(it, k, str(d[k] or "").strip()[:200])
    if "category" in d:
        it.category = d["category"] if d["category"] in current_app.config["CATEGORIES"] else "Others"
    if "is_transferable" in d:
        it.is_transferable = bool(d["is_transferable"])
    if not (it.product or it.store):
        return "product or store is required"
    it.reminded = False
    return None


# ---------- Auth ----------
@bp.post(V + "/auth/register")
@limiter.limit("10/minute")
def register():
    d = request.get_json(silent=True) or {}
    n, e, p = str(d.get("name", "")).strip(), str(d.get("email", "")).strip().lower(), str(d.get("password", ""))
    if not n or not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", e):
        return err("Valid name and email required", 422)
    if len(p) < 6:
        return err("Password must be at least 6 characters", 422)
    if User.query.filter_by(email=e).first():
        return err("Email already registered", 409)
    u = User(name=n, email=e, phone=str(d.get("phone", "")).strip(), role=ROLE_CUSTOMER)
    u.set_password(p)
    db.session.add(u)
    db.session.commit()
    audit("register", e, u.id)
    return jsonify(id=u.id, email=u.email), 201


@bp.post(V + "/auth/login")
@limiter.limit("10/minute")
def login():
    d = request.get_json(silent=True) or {}
    u = User.query.filter_by(email=str(d.get("email", "")).strip().lower()).first()
    if u and is_locked(u):
        return err("Account temporarily locked. Try again later.", 423)
    if not u or not u.check_password(str(d.get("password", ""))):
        if u:
            login_failed(u)
        audit("login_failed", str(d.get("email", ""))[:100], u.id if u else None)
        return err("Invalid credentials", 401)
    if not u.active:
        return err("Account disabled", 403)
    login_ok(u)
    audit("login_api", u.email, u.id, u.active_company_id)
    return jsonify(
        access_token=create_jwt(u, "access"),
        refresh_token=create_jwt(u, "refresh"),
        token_type="Bearer",
        expires_in=current_app.config["JWT_EXPIRY_MIN"] * 60,
    )


@bp.post(V + "/auth/refresh")
@limiter.limit("20/minute")
def refresh_token():
    d = request.get_json(silent=True) or {}
    raw = str(d.get("refresh_token", "")).strip()
    if not raw:
        return err("refresh_token is required", 422)
    try:
        data = decode_jwt(raw, expected_type="refresh")
    except jwt.PyJWTError:
        return err("Invalid or expired refresh token", 401)
    u = db.session.get(User, int(data["sub"]))
    if not u or not u.active:
        return err("User not found or disabled", 401)
    return jsonify(
        access_token=create_jwt(u, "access"),
        token_type="Bearer",
        expires_in=current_app.config["JWT_EXPIRY_MIN"] * 60,
    )


@bp.post(V + "/auth/logout")
@auth_required
def logout_api():
    revoke_jwt(g.jwt_payload)
    d = request.get_json(silent=True) or {}
    if d.get("refresh_token"):
        try:
            rdata = decode_jwt(d["refresh_token"], expected_type="refresh")
            revoke_jwt(rdata)
        except jwt.PyJWTError:
            pass
    audit("logout_api", g.user.email, g.user.id)
    return jsonify(ok=True)


@bp.post(V + "/auth/password-reset/request")
@limiter.limit("10/minute")
def password_reset_request():
    d = request.get_json(silent=True) or {}
    email = str(d.get("email", "")).strip().lower()
    u = User.query.filter_by(email=email, active=True).first()
    if u:
        raw = generate_token(24)
        u.password_reset_token_hash = hash_secret(raw)
        u.password_reset_expires_at = utcnow() + timedelta(minutes=30)
        db.session.commit()
        audit("password_reset_requested", email, u.id)
    return jsonify(ok=True, message="If the email exists, a reset token has been generated.")


@bp.post(V + "/auth/password-reset/confirm")
@limiter.limit("10/minute")
def password_reset_confirm():
    d = request.get_json(silent=True) or {}
    email = str(d.get("email", "")).strip().lower()
    token = str(d.get("token", "")).strip()
    new_pw = str(d.get("password", ""))
    u = User.query.filter_by(email=email, active=True).first()
    if (
        not u
        or not u.password_reset_expires_at
        or u.password_reset_expires_at < utcnow()
        or not verify_secret(token, u.password_reset_token_hash)
    ):
        return err("Invalid or expired reset token", 400)
    if len(new_pw) < 6:
        return err("Password must be at least 6 characters", 422)
    u.set_password(new_pw)
    u.password_reset_token_hash = None
    u.password_reset_expires_at = None
    db.session.commit()
    audit("password_reset_completed", email, u.id)
    return jsonify(ok=True)


@bp.get(V + "/me")
@auth_required
def me():
    u = g.user
    memberships = [
        {"company_id": m.company_id, "company_name": m.company.name, "role": m.role_name, "active": m.active}
        for m in u.memberships
        if m.active
    ]
    return jsonify(
        id=u.id,
        name=u.name,
        email=u.email,
        role=u.role,
        normalized_role=u.normalized_role,
        effective_role=get_effective_role(u),
        active_company_id=u.active_company_id,
        memberships=memberships,
        remind_days=u.remind_days,
    )


# ---------- Companies ----------
@bp.get(V + "/companies")
@auth_required
def list_companies():
    if g.user.is_super_admin:
        rows = Company.query.order_by(Company.name).all()
    else:
        cids = [m.company_id for m in CompanyMembership.query.filter_by(user_id=g.user.id, active=True).all()]
        rows = Company.query.filter(Company.id.in_(cids)).all() if cids else []
    return jsonify(companies=[c.to_dict() for c in rows])


@bp.post(V + "/companies")
@auth_required
def create_company_api():
    d = request.get_json(silent=True) or {}
    name = str(d.get("name", "")).strip()
    if not name:
        return err("Company name is required", 422)
    base_slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "company"
    slug = base_slug
    n = 1
    while Company.query.filter_by(slug=slug).first():
        n += 1
        slug = f"{base_slug}-{n}"
    comp = Company(
        name=name,
        slug=slug,
        business_type=str(d.get("business_type", "Retailer")),
        email=str(d.get("email", g.user.email)).strip().lower(),
        phone=str(d.get("phone", "")).strip(),
        city=str(d.get("city", "")).strip(),
        state=str(d.get("state", "")).strip(),
        brand_color=str(d.get("brand_color", "#4f46e5")),
        status="active",
        created_by_id=g.user.id,
    )
    db.session.add(comp)
    db.session.flush()
    db.session.add(
        CompanyMembership(
            user_id=g.user.id,
            company_id=comp.id,
            role_name=ROLE_COMPANY_ADMIN,
            title="Company Admin",
            invited_by_id=g.user.id,
        )
    )
    g.user.active_company_id = comp.id
    db.session.commit()
    audit("company_created", comp.name, g.user.id, comp.id, "company", comp.id)
    return jsonify(comp.to_dict()), 201


@bp.get(V + "/companies/<int:cid>")
@auth_required
def get_company_api(cid):
    comp, e = _resolve_company_for_api(cid)
    if e:
        return err(*e)
    return jsonify(comp.to_dict())


@bp.put(V + "/companies/<int:cid>")
@auth_required
def update_company_api(cid):
    comp, e = _resolve_company_for_api(cid)
    if e:
        return err(*e)
    if not g.user.is_super_admin and get_effective_role(g.user, comp.id) != ROLE_COMPANY_ADMIN:
        return err("Only Company Admin can update company profile", 403)
    d = request.get_json(silent=True) or {}
    for k in ("name", "business_type", "email", "phone", "address", "city", "state", "brand_color"):
        if k in d and d[k] is not None:
            setattr(comp, k, str(d[k]).strip())
    db.session.commit()
    return jsonify(comp.to_dict())


@bp.post(V + "/companies/<int:cid>/switch")
@auth_required
def switch_company_api(cid):
    comp, e = _resolve_company_for_api(cid)
    if e:
        return err(*e)
    g.user.active_company_id = comp.id
    db.session.commit()
    return jsonify(active_company_id=comp.id, company=comp.to_dict())


@bp.get(V + "/companies/<int:cid>/employees")
@auth_required
def list_employees_api(cid):
    comp, e = _resolve_company_for_api(cid)
    if e:
        return err(*e)
    if not g.user.is_super_admin and not has_role(g.user, ROLE_COMPANY_ADMIN, ROLE_STORE_MANAGER, company_id=comp.id):
        return err("Forbidden", 403)
    rows = CompanyMembership.query.filter_by(company_id=comp.id).all()
    return jsonify(
        employees=[
            {
                "id": m.id,
                "user_id": m.user_id,
                "name": m.user.name,
                "email": m.user.email,
                "role": m.role_name,
                "active": m.active,
            }
            for m in rows
        ]
    )


@bp.post(V + "/companies/<int:cid>/employees")
@auth_required
def invite_employee_api(cid):
    comp, e = _resolve_company_for_api(cid)
    if e:
        return err(*e)
    if not g.user.is_super_admin and get_effective_role(g.user, comp.id) != ROLE_COMPANY_ADMIN:
        return err("Only Company Admin can manage employees", 403)
    d = request.get_json(silent=True) or {}
    email = str(d.get("email", "")).strip().lower()
    name = str(d.get("name", "")).strip()
    role_name = str(d.get("role", ROLE_SUPPORT_AGENT)).strip().upper()
    if not can_assign_role(g.user, role_name, comp.id):
        return err("Unauthorized role assignment", 403)
    u = User.query.filter_by(email=email).first()
    if not u:
        if not name or not email:
            return err("name and email required for new employee", 422)
        u = User(name=name, email=email, role=role_name, active_company_id=comp.id)
        u.set_password(str(d.get("password") or "Welcome@123"))
        db.session.add(u)
        db.session.flush()
    mem = CompanyMembership.query.filter_by(user_id=u.id, company_id=comp.id).first()
    if mem:
        mem.role_name = role_name
        mem.active = True
    else:
        mem = CompanyMembership(user_id=u.id, company_id=comp.id, role_name=role_name, invited_by_id=g.user.id)
        db.session.add(mem)
    db.session.commit()
    return jsonify(id=mem.id, user_id=u.id, email=u.email, role=mem.role_name), 201


@bp.get(V + "/companies/<int:cid>/dashboard")
@auth_required
def company_dashboard_api(cid):
    comp, e = _resolve_company_for_api(cid)
    if e:
        return err(*e)
    if not g.user.is_super_admin and not has_role(g.user, ROLE_COMPANY_ADMIN, ROLE_STORE_MANAGER, ROLE_SUPPORT_AGENT, company_id=comp.id):
        return err("Forbidden", 403)
    products = Item.query.filter_by(company_id=comp.id, soft_deleted=False).all()
    claims = Claim.query.filter_by(company_id=comp.id).all()
    return jsonify(
        company=comp.to_dict(),
        products=len(products),
        active_warranties=sum(1 for p in products if p.status in ("Active", "Expiring Soon")),
        claims_total=len(claims),
        claims_pending=sum(1 for c in claims if c.status in ("SUBMITTED", "UNDER_DOCUMENT_REVIEW", "UNDER_TECHNICAL_REVIEW")),
        service_centres=ServiceCentre.query.filter_by(company_id=comp.id).count(),
        appointments=ServiceAppointment.query.filter_by(company_id=comp.id).count(),
    )


# ---------- Items / Products (existing + enterprise multi-tenant) ----------
@bp.get(V + "/items")
@bp.get(V + "/products")
@auth_required
def items():
    a = request.args
    cid = a.get("company_id", type=int) or request.headers.get("X-Company-ID", type=int)
    if cid:
        comp, e = _resolve_company_for_api(cid)
        if e:
            return err(*e)
        eff = get_effective_role(g.user, comp.id)
        if g.user.is_super_admin or eff in (ROLE_COMPANY_ADMIN, ROLE_STORE_MANAGER, ROLE_SUPPORT_AGENT):
            q = Item.query.filter_by(company_id=comp.id, soft_deleted=False)
        else:
            q = Item.query.filter_by(company_id=comp.id, user_id=g.user.id, soft_deleted=False)
    else:
        q = Item.query.filter_by(user_id=g.user.id, soft_deleted=False)

    if a.get("q"):
        like = f"%{a['q']}%"
        q = q.filter(
            db.or_(
                Item.product.ilike(like),
                Item.brand.ilike(like),
                Item.store.ilike(like),
                Item.serial.ilike(like),
                Item.model_number.ilike(like),
            )
        )
    if a.get("category"):
        q = q.filter_by(category=a["category"])
    rows = [i for i in q.all() if not a.get("status") or i.status == a["status"]]
    keys = {
        "expiry": lambda i: (i.days_left is None, i.days_left or 0),
        "date": lambda i: i.purchase_date or date.min,
        "amount": lambda i: i.amount or 0,
    }
    s = a.get("sort", "expiry")
    rows.sort(key=keys.get(s, keys["expiry"]), reverse=s in ("date", "amount"))
    per = min(max(a.get("per_page", 10, type=int), 1), 100)
    page = max(a.get("page", 1, type=int), 1)
    return jsonify(
        items=[i.to_dict() for i in rows[(page - 1) * per: page * per]],
        total=len(rows),
        page=page,
        pages=max((len(rows) + per - 1) // per, 1),
    )


@bp.post(V + "/items")
@bp.post(V + "/products")
@auth_required
def create():
    d = request.get_json(silent=True) or {}
    cid = d.get("company_id") or request.headers.get("X-Company-ID", type=int)
    if cid:
        comp = db.session.get(Company, int(cid))
        if not comp or not comp.is_active:
            return err("Company not found or suspended", 404)
    it = Item(user_id=g.user.id, company_id=int(cid) if cid else None, registration_date=date.today())
    e = apply(it, d)
    if e:
        return err(e, 422)
    db.session.add(it)
    db.session.flush()
    if it.purchase_date and (it.warranty_months or 0) > 0:
        db.session.add(
            WarrantyCoverage(
                item_id=it.id,
                coverage_type="manufacturer",
                title="Standard Product Warranty",
                start_date=it.purchase_date,
                duration_months=it.warranty_months,
                is_transferable=it.is_transferable,
            )
        )
    db.session.commit()
    audit("item_create", it.title, g.user.id, it.company_id, "item", it.id)
    return jsonify(it.to_dict()), 201


@bp.post(V + "/items/upload")
@auth_required
@limiter.limit("30/minute")
def upload():
    try:
        cid = request.headers.get("X-Company-ID", type=int)
        it, read = ingest(request.files.get("file"), g.user.id, company_id=cid)
    except ValueError as e:
        return err(str(e), 422)
    audit("item_upload", it.title, g.user.id, cid, "item", it.id)
    return jsonify(item=it.to_dict(), text_extracted=read), 201


@bp.get(V + "/items/<int:iid>")
@bp.get(V + "/products/<int:iid>")
@auth_required
def one(iid):
    it = mine(iid)
    return jsonify(it.to_dict()) if it else err("Not found", 404)


@bp.put(V + "/items/<int:iid>")
@bp.put(V + "/products/<int:iid>")
@auth_required
def update(iid):
    it = mine(iid)
    if not it:
        return err("Not found", 404)
    e = apply(it, request.get_json(silent=True) or {})
    if e:
        db.session.rollback()
        return err(e, 422)
    db.session.commit()
    return jsonify(it.to_dict())


@bp.delete(V + "/items/<int:iid>")
@auth_required
def remove(iid):
    from ..models import DamageAssessment, RepairRecord
    from ..services.uploads import remove_private_file
    it = mine(iid)
    if not it:
        return err("Not found", 404)
    if (
        it.user_id != g.user.id
        and not g.user.is_super_admin
        and get_effective_role(g.user, it.company_id) != ROLE_COMPANY_ADMIN
    ):
        return err("Forbidden", 403)
    has_history = bool(
        it.claims
        or it.service_history
        or it.ownership_history
        or ServiceAppointment.query.filter_by(item_id=it.id).first()
        or RepairRecord.query.filter_by(item_id=it.id).first()
        or DamageAssessment.query.filter_by(item_id=it.id).first()
        or OwnershipTransfer.query.filter_by(item_id=it.id).first()
    )
    audit("item_delete", it.title, g.user.id, it.company_id, "item", it.id)
    if has_history:
        it.soft_deleted = True
    else:
        if it.file:
            remove_private_file(it.file)
        db.session.delete(it)
    db.session.commit()
    return "", 204


@bp.route(V + "/products/<int:iid>/coverages", methods=["GET", "POST"])
@auth_required
def product_coverages(iid):
    it = mine(iid)
    if not it:
        return err("Not found", 404)
    if request.method == "GET":
        return jsonify(coverages=[c.to_dict() for c in it.coverages])
    d = request.get_json(silent=True) or {}
    title = str(d.get("title", "")).strip()
    if not title:
        return err("title is required", 422)
    try:
        start_dt = date.fromisoformat(d["start_date"]) if d.get("start_date") else (it.purchase_date or date.today())
        months = int(d.get("duration_months", 12))
    except (ValueError, TypeError):
        return err("Invalid start_date or duration_months", 422)
    cov = WarrantyCoverage(
        item_id=it.id,
        coverage_type=d.get("coverage_type", "extended"),
        title=title,
        component_name=str(d.get("component_name", "")),
        start_date=start_dt,
        duration_months=months,
        is_transferable=bool(d.get("is_transferable", True)),
        exclusions=str(d.get("exclusions", "")),
    )
    db.session.add(cov)
    db.session.commit()
    return jsonify(cov.to_dict()), 201


@bp.get(V + "/products/<int:iid>/service-history")
@auth_required
def product_service_history(iid):
    it = mine(iid)
    if not it:
        return err("Not found", 404)
    rows = ServiceHistory.query.filter_by(item_id=it.id).order_by(ServiceHistory.service_date.desc()).all()
    return jsonify(
        service_history=[
            {
                "id": sh.id,
                "service_date": sh.service_date.isoformat() if sh.service_date else None,
                "reported_issue": sh.reported_issue,
                "diagnosis": sh.diagnosis,
                "repair_performed": sh.repair_performed,
                "parts_replaced": sh.parts_replaced,
                "repair_cost": sh.repair_cost,
                "completion_date": sh.completion_date.isoformat() if sh.completion_date else None,
                "customer_rating": sh.customer_rating,
                "customer_feedback": sh.customer_feedback,
            }
            for sh in rows
        ]
    )


# ---------- Claims ----------
@bp.post(V + "/items/<int:iid>/claims")
@auth_required
def claim(iid):
    it = db.session.get(Item, iid)
    if not it or it.soft_deleted or it.user_id != g.user.id:
        return err("Not found", 404)
    d = request.get_json(silent=True) or {}
    try:
        c = submit_claim(
            it,
            g.user,
            issue=str(d.get("issue", "")),
            issue_category=str(d.get("issue_category", "Hardware Defect")),
            priority=str(d.get("priority", "Normal")),
            coverage_id=d.get("coverage_id"),
            save_as_draft=bool(d.get("draft", False)),
        )
    except ValueError as e:
        return err(str(e), 422)
    return jsonify(c.to_dict()), 201


@bp.get(V + "/claims")
@auth_required
def list_claims_api():
    cid = request.args.get("company_id", type=int) or request.headers.get("X-Company-ID", type=int)
    if cid:
        comp, e = _resolve_company_for_api(cid)
        if e:
            return err(*e)
        eff = get_effective_role(g.user, comp.id)
        if g.user.is_super_admin or eff in (ROLE_COMPANY_ADMIN, ROLE_STORE_MANAGER, ROLE_SUPPORT_AGENT):
            q = Claim.query.filter_by(company_id=comp.id)
        elif eff == ROLE_SERVICE_TECHNICIAN:
            tech = TechnicianProfile.query.filter_by(user_id=g.user.id, company_id=comp.id, active=True).first()
            q = Claim.query.filter_by(assigned_technician_id=tech.id) if tech else Claim.query.filter(Claim.id == -1)
        else:
            q = Claim.query.filter_by(company_id=comp.id, user_id=g.user.id)
    elif g.user.is_super_admin:
        q = Claim.query
    else:
        q = Claim.query.join(Item).filter(db.or_(Claim.user_id == g.user.id, Item.user_id == g.user.id))
    if request.args.get("status"):
        q = q.filter(Claim.status == request.args["status"])
    rows = q.order_by(Claim.created_at.desc()).all()
    return jsonify(claims=[c.to_dict() for c in rows])


@bp.post(V + "/claims")
@auth_required
def create_claim_api():
    d = request.get_json(silent=True) or {}
    try:
        iid = int(d.get("item_id"))
    except (ValueError, TypeError):
        return err("Valid item_id is required", 422)
    it = db.session.get(Item, iid)
    if not it or it.soft_deleted or it.user_id != g.user.id:
        return err("Product not found", 404)
    try:
        c = submit_claim(
            it,
            g.user,
            issue=str(d.get("issue", "")),
            issue_category=str(d.get("issue_category", "Hardware Defect")),
            priority=str(d.get("priority", "Normal")),
            coverage_id=d.get("coverage_id"),
            save_as_draft=bool(d.get("draft", False)),
        )
    except ValueError as e:
        return err(str(e), 422)
    return jsonify(c.to_dict()), 201


@bp.get(V + "/claims/<int:cid>")
@auth_required
def get_claim_api(cid):
    c = db.session.get(Claim, cid)
    if not c:
        return err("Not found", 404)
    if not _can_access_claim(c):
        return err("Forbidden", 403)
    data = c.to_dict()
    data["history"] = [
        {"from": h.from_status, "to": h.to_status, "action": h.action, "remarks": h.remarks, "at": h.created_at.isoformat()}
        for h in c.history
    ]
    data["damage_assessments"] = [a.to_dict() for a in c.damage_assessments]
    return jsonify(data)


@bp.post(V + "/claims/<int:cid>/verify-documents")
@auth_required
def verify_claim_docs_api(cid):
    c = db.session.get(Claim, cid)
    if not c:
        return err("Not found", 404)
    if not _can_access_claim(c):
        return err("Forbidden", 403)
    d = request.get_json(silent=True) or {}
    target = "UNDER_TECHNICAL_REVIEW" if c.status == "UNDER_DOCUMENT_REVIEW" else "UNDER_DOCUMENT_REVIEW"
    if d.get("to_status"):
        target = d["to_status"]
    try:
        transition_claim(c, g.user, target, remarks=str(d.get("remarks", "Documents verified")))
        return jsonify(c.to_dict())
    except PermissionError as e:
        return err(str(e), 403)
    except ValueError as e:
        return err(str(e), 422)


@bp.post(V + "/claims/<int:cid>/approve")
@auth_required
def approve_claim_api(cid):
    c = db.session.get(Claim, cid)
    if not c:
        return err("Not found", 404)
    if not _can_access_claim(c):
        return err("Forbidden", 403)
    d = request.get_json(silent=True) or {}
    try:
        transition_claim(c, g.user, "APPROVED", remarks=str(d.get("remarks", "Approved")))
        return jsonify(c.to_dict())
    except PermissionError as e:
        return err(str(e), 403)
    except ValueError as e:
        return err(str(e), 422)


@bp.post(V + "/claims/<int:cid>/reject")
@auth_required
def reject_claim_api(cid):
    c = db.session.get(Claim, cid)
    if not c:
        return err("Not found", 404)
    if not _can_access_claim(c):
        return err("Forbidden", 403)
    d = request.get_json(silent=True) or {}
    try:
        transition_claim(c, g.user, "REJECTED", rejection_reason=str(d.get("rejection_reason", "")))
        return jsonify(c.to_dict())
    except PermissionError as e:
        return err(str(e), 403)
    except ValueError as e:
        return err(str(e), 422)


@bp.post(V + "/claims/<int:cid>/assign")
@auth_required
def assign_claim_api(cid):
    c = db.session.get(Claim, cid)
    if not c:
        return err("Not found", 404)
    if not _can_access_claim(c):
        return err("Forbidden", 403)
    d = request.get_json(silent=True) or {}
    try:
        transition_claim(
            c,
            g.user,
            "SERVICE_ASSIGNED",
            remarks=str(d.get("remarks", "")),
            service_centre_id=d.get("service_centre_id"),
            technician_id=d.get("technician_id"),
        )
        return jsonify(c.to_dict())
    except PermissionError as e:
        return err(str(e), 403)
    except ValueError as e:
        return err(str(e), 422)


@bp.post(V + "/claims/<int:cid>/status")
@auth_required
def status_claim_api(cid):
    c = db.session.get(Claim, cid)
    if not c:
        return err("Not found", 404)
    if not _can_access_claim(c):
        return err("Forbidden", 403)
    d = request.get_json(silent=True) or {}
    try:
        transition_claim(
            c,
            g.user,
            str(d.get("status", "")),
            remarks=str(d.get("remarks", "")),
            rejection_reason=str(d.get("rejection_reason", "")),
            service_centre_id=d.get("service_centre_id"),
            technician_id=d.get("technician_id"),
        )
        return jsonify(c.to_dict())
    except PermissionError as e:
        return err(str(e), 403)
    except ValueError as e:
        return err(str(e), 422)


@bp.get(V + "/claims/<int:cid>/history")
@auth_required
def claim_history_api(cid):
    c = db.session.get(Claim, cid)
    if not c:
        return err("Not found", 404)
    if not _can_access_claim(c):
        return err("Forbidden", 403)
    return jsonify(
        history=[
            {
                "id": h.id,
                "from_status": h.from_status,
                "to_status": h.to_status,
                "action": h.action,
                "remarks": h.remarks,
                "actor_id": h.actor_id,
                "created_at": h.created_at.isoformat(),
            }
            for h in c.history
        ]
    )


@bp.post(V + "/claims/<int:cid>/documents")
@auth_required
def upload_claim_doc_api(cid):
    c = db.session.get(Claim, cid)
    if not c:
        return err("Not found", 404)
    if not _can_access_claim(c):
        return err("Forbidden", 403)
    try:
        doc = attach_claim_document(c, g.user, request.files.get("file"), doc_type=request.form.get("doc_type", "damage_photo"))
    except ValueError as e:
        return err(str(e), 422)
    return jsonify(id=doc.id, doc_type=doc.doc_type, original_filename=doc.original_filename), 201


# ---------- AI Damage Assessment ----------
@bp.post(V + "/claims/<int:cid>/damage-assessment")
@auth_required
def run_damage_assessment_api(cid):
    c = db.session.get(Claim, cid)
    if not c:
        return err("Not found", 404)
    if not _can_access_claim(c):
        return err("Forbidden", 403)
    f = request.files.get("file")
    if f and f.filename:
        try:
            doc = attach_claim_document(c, g.user, f, doc_type="damage_photo")
        except ValueError as e:
            return err(str(e), 422)
        assessment = assess_claim_image(c, doc.file_name, actor_id=g.user.id, claim_document_id=doc.id)
    else:
        doc_id = (request.get_json(silent=True) or {}).get("document_id")
        doc = next((d for d in c.documents if d.id == doc_id), None) if doc_id else next(
            (d for d in c.documents if d.doc_type == "damage_photo"), None
        )
        if not doc:
            return err("Upload a damage image file or provide a valid document_id", 422)
        assessment = assess_claim_image(c, doc.file_name, actor_id=g.user.id, claim_document_id=doc.id)
    return jsonify(assessment.to_dict()), (201 if assessment.status != "failed" else 422)


@bp.get(V + "/damage-assessments/<int:aid>")
@auth_required
def get_damage_assessment_api(aid):
    a = db.session.get(DamageAssessment, aid)
    if not a:
        return err("Not found", 404)
    if not _can_access_claim(a.claim):
        return err("Forbidden", 403)
    return jsonify(a.to_dict())


@bp.post(V + "/damage-assessments/<int:aid>/review")
@auth_required
def review_damage_assessment_api(aid):
    a = db.session.get(DamageAssessment, aid)
    if not a:
        return err("Not found", 404)
    if not _can_access_claim(a.claim):
        return err("Forbidden", 403)
    if not g.user.is_super_admin and get_effective_role(g.user, a.company_id) not in (
        ROLE_COMPANY_ADMIN,
        ROLE_STORE_MANAGER,
        ROLE_SUPPORT_AGENT,
        ROLE_SERVICE_TECHNICIAN,
    ):
        return err("Only authorized staff reviewers can submit assessment decisions", 403)
    d = request.get_json(silent=True) or {}
    try:
        submit_human_review(a, g.user, str(d.get("reviewer_category", "")), notes=str(d.get("reviewer_notes", "")))
        return jsonify(a.to_dict())
    except ValueError as e:
        return err(str(e), 422)


# ---------- Service Centres, Technicians & Appointments ----------
@bp.get(V + "/service-centres")
@auth_required
def list_service_centres_api():
    cid = request.args.get("company_id", type=int) or request.headers.get("X-Company-ID", type=int)
    if cid:
        comp, e = _resolve_company_for_api(cid)
        if e:
            return err(*e)
        rows = ServiceCentre.query.filter_by(company_id=comp.id).all()
    else:
        rows = ServiceCentre.query.filter_by(status="active").all()
    return jsonify(service_centres=[s.to_dict() for s in rows])


@bp.post(V + "/service-centres")
@auth_required
def create_service_centre_api():
    d = request.get_json(silent=True) or {}
    comp, e = _resolve_company_for_api(d.get("company_id"))
    if e:
        return err(*e)
    if not g.user.is_super_admin and get_effective_role(g.user, comp.id) != ROLE_COMPANY_ADMIN:
        return err("Only Company Admin can register service centres", 403)
    try:
        sc = create_service_centre(comp.id, d, brands=d.get("brands") or [])
        return jsonify(sc.to_dict()), 201
    except ValueError as ex:
        return err(str(ex), 422)


@bp.route(V + "/service-centres/<int:sc_id>/technicians", methods=["GET", "POST"])
@auth_required
def service_centre_technicians_api(sc_id):
    sc = db.session.get(ServiceCentre, sc_id)
    if not sc:
        return err("Service centre not found", 404)
    if not g.user.is_super_admin and not get_membership(g.user, sc.company_id):
        return err("Forbidden", 403)
    if request.method == "GET":
        return jsonify(
            technicians=[
                {
                    "id": t.id,
                    "user_id": t.user_id,
                    "name": t.user.name,
                    "email": t.user.email,
                    "specialization": t.specialization,
                    "available": t.available,
                }
                for t in sc.technicians
            ]
        )
    if not g.user.is_super_admin and get_effective_role(g.user, sc.company_id) != ROLE_COMPANY_ADMIN:
        return err("Forbidden", 403)
    d = request.get_json(silent=True) or {}
    email = str(d.get("email", "")).strip().lower()
    u = User.query.filter_by(email=email).first()
    if not u:
        if not d.get("name") or not email:
            return err("name and email required", 422)
        u = User(name=d["name"], email=email, role=ROLE_SERVICE_TECHNICIAN, active_company_id=sc.company_id)
        u.set_password(d.get("password") or "Tech@123")
        db.session.add(u)
        db.session.flush()
    if not get_membership(u, sc.company_id):
        db.session.add(CompanyMembership(user_id=u.id, company_id=sc.company_id, role_name=ROLE_SERVICE_TECHNICIAN))
    tp = add_technician(sc, u, specialization=d.get("specialization", "General Hardware"), skills=d.get("skills") or [])
    return jsonify(id=tp.id, user_id=u.id, name=u.name, service_centre_id=sc.id), 201


@bp.get(V + "/service-centres/<int:sc_id>/slots")
@auth_required
def service_centre_slots_api(sc_id):
    sc = db.session.get(ServiceCentre, sc_id)
    if not sc:
        return err("Service centre not found", 404)
    try:
        dt = date.fromisoformat(request.args.get("date", date.today().isoformat()))
    except ValueError:
        return err("Invalid date", 422)
    return jsonify(slots=get_available_slots(sc.id, dt, technician_id=request.args.get("technician_id", type=int)))


@bp.get(V + "/appointments")
@auth_required
def list_appointments_api():
    cid = request.args.get("company_id", type=int) or request.headers.get("X-Company-ID", type=int)
    if cid:
        comp, e = _resolve_company_for_api(cid)
        if e:
            return err(*e)
        rows = ServiceAppointment.query.filter_by(company_id=comp.id).all()
    else:
        rows = ServiceAppointment.query.filter_by(customer_id=g.user.id).all()
    return jsonify(appointments=[a.to_dict() for a in rows])


@bp.post(V + "/appointments")
@auth_required
def book_appointment_api():
    d = request.get_json(silent=True) or {}
    try:
        sc_id = int(d.get("service_centre_id"))
        iid = int(d.get("item_id"))
    except (ValueError, TypeError):
        return err("Valid service_centre_id and item_id required", 422)
    sc = db.session.get(ServiceCentre, sc_id)
    it = db.session.get(Item, iid)
    if not sc or not it or it.soft_deleted or it.user_id != g.user.id:
        return err("Valid service_centre_id and owned item_id required", 404)
    try:
        appt_date = date.fromisoformat(str(d.get("appointment_date", "")))
        appt = book_appointment(
            sc,
            it,
            g.user,
            appointment_date=appt_date,
            slot_start=str(d.get("slot_start", "10:00")),
            service_type=str(d.get("service_type", "In-Centre Diagnostics & Repair")),
            problem_description=str(d.get("problem_description", "")),
            technician_id=d.get("technician_id"),
        )
        return jsonify(appt.to_dict()), 201
    except ValueError as e:
        return err(str(e), 409 if "already booked" in str(e).lower() else 422)


@bp.post(V + "/appointments/<int:aid>/reschedule")
@auth_required
def reschedule_appointment_api(aid):
    appt = db.session.get(ServiceAppointment, aid)
    if not appt:
        return err("Not found", 404)
    if appt.customer_id != g.user.id and not g.user.is_super_admin and not get_membership(g.user, appt.company_id):
        return err("Forbidden", 403)
    d = request.get_json(silent=True) or {}
    try:
        dt = date.fromisoformat(str(d.get("appointment_date", "")))
        reschedule_appointment(appt, g.user, dt, str(d.get("slot_start", "10:00")))
        return jsonify(appt.to_dict())
    except ValueError as e:
        return err(str(e), 409 if "already booked" in str(e).lower() else 422)


@bp.post(V + "/appointments/<int:aid>/cancel")
@auth_required
def cancel_appointment_api(aid):
    appt = db.session.get(ServiceAppointment, aid)
    if not appt:
        return err("Not found", 404)
    if appt.customer_id != g.user.id and not g.user.is_super_admin and not get_membership(g.user, appt.company_id):
        return err("Forbidden", 403)
    try:
        cancel_appointment(appt, g.user)
        return jsonify(appt.to_dict())
    except ValueError as e:
        return err(str(e), 422)


@bp.post(V + "/repairs")
@auth_required
def update_repair_api():
    d = request.get_json(silent=True) or {}
    claim = db.session.get(Claim, int(d["claim_id"])) if d.get("claim_id") else None
    appt = db.session.get(ServiceAppointment, int(d["appointment_id"])) if d.get("appointment_id") else None
    if not claim and not appt:
        return err("claim_id or appointment_id is required", 422)
    tech = TechnicianProfile.query.filter_by(user_id=g.user.id, active=True).first()
    if not g.user.is_super_admin:
        if not tech:
            return err("Only assigned technicians can update repairs", 403)
        if claim and claim.assigned_technician_id != tech.id:
            return err("Forbidden: job not assigned to you", 403)
    else:
        tid = (claim.assigned_technician_id if claim else None) or (appt.technician_id if appt else None)
        tech = db.session.get(TechnicianProfile, tid) if tid else tech
    if not tech:
        return err("No technician profile resolved", 422)
    item = claim.item if claim else appt.item
    try:
        rec = update_repair_progress(
            tech,
            g.user,
            item,
            status=str(d.get("status", "in_progress")),
            diagnosis=str(d.get("diagnosis", "")),
            repair_performed=str(d.get("repair_performed", "")),
            parts_replaced=str(d.get("parts_replaced", "")),
            repair_cost=d.get("repair_cost", 0.0),
            remarks=str(d.get("remarks", "")),
            claim=claim,
            appointment=appt,
        )
        return jsonify(id=rec.id, status=rec.status, item_id=rec.item_id)
    except ValueError as e:
        return err(str(e), 422)


# ---------- Ownership Transfers ----------
@bp.get(V + "/transfers")
@auth_required
def list_transfers_api():
    rows = (
        OwnershipTransfer.query.filter(
            db.or_(OwnershipTransfer.from_user_id == g.user.id, OwnershipTransfer.to_user_id == g.user.id)
        )
        .order_by(OwnershipTransfer.created_at.desc())
        .all()
    )
    return jsonify(transfers=[t.to_dict() for t in rows])


@bp.post(V + "/transfers")
@auth_required
def initiate_transfer_api():
    d = request.get_json(silent=True) or {}
    try:
        iid = int(d.get("item_id"))
    except (ValueError, TypeError):
        return err("Valid item_id is required", 422)
    it = db.session.get(Item, iid)
    if not it or it.soft_deleted:
        return err("Product not found", 404)
    try:
        tr, _, _ = initiate_transfer(it, g.user, str(d.get("to_email", "")), notes=str(d.get("notes", "")))
        return jsonify(tr.to_dict()), 201
    except PermissionError as e:
        return err(str(e), 403)
    except ValueError as e:
        return err(str(e), 422)


@bp.post(V + "/transfers/<int:tid>/verify")
@auth_required
def verify_transfer_api(tid):
    tr = db.session.get(OwnershipTransfer, tid)
    if not tr:
        return err("Transfer not found", 404)
    d = request.get_json(silent=True) or {}
    try:
        verify_transfer(tr, g.user, otp=d.get("otp"), token=d.get("token"))
        return jsonify(tr.to_dict())
    except PermissionError as e:
        return err(str(e), 403)
    except ValueError as e:
        return err(str(e), 422)


@bp.post(V + "/transfers/<int:tid>/accept")
@auth_required
def accept_transfer_api(tid):
    tr = db.session.get(OwnershipTransfer, tid)
    if not tr:
        return err("Transfer not found", 404)
    try:
        accept_transfer(tr, g.user)
        return jsonify(tr.to_dict())
    except PermissionError as e:
        return err(str(e), 403)
    except ValueError as e:
        return err(str(e), 422)


@bp.post(V + "/transfers/<int:tid>/reject")
@auth_required
def reject_transfer_api(tid):
    tr = db.session.get(OwnershipTransfer, tid)
    if not tr:
        return err("Transfer not found", 404)
    d = request.get_json(silent=True) or {}
    try:
        reject_transfer(tr, g.user, reason=str(d.get("reason", "")))
        return jsonify(tr.to_dict())
    except PermissionError as e:
        return err(str(e), 403)
    except ValueError as e:
        return err(str(e), 422)


@bp.post(V + "/transfers/<int:tid>/cancel")
@auth_required
def cancel_transfer_api(tid):
    tr = db.session.get(OwnershipTransfer, tid)
    if not tr:
        return err("Transfer not found", 404)
    try:
        cancel_transfer(tr, g.user)
        return jsonify(tr.to_dict())
    except PermissionError as e:
        return err(str(e), 403)
    except ValueError as e:
        return err(str(e), 422)


# ---------- Notifications & Stats ----------
@bp.get(V + "/notifications")
@auth_required
def list_notifications_api():
    rows = Notification.query.filter_by(user_id=g.user.id).order_by(Notification.created_at.desc()).limit(50).all()
    return jsonify(notifications=[n.to_dict() for n in rows])


@bp.post(V + "/notifications/<int:nid>/read")
@auth_required
def read_notification_api(nid):
    if not mark_read(nid, g.user.id):
        return err("Not found", 404)
    return jsonify(ok=True)


@bp.get(V + "/stats")
@auth_required
def stats():
    rows = Item.query.filter_by(user_id=g.user.id, soft_deleted=False).all()
    spend = {}
    for i in rows:
        spend[i.category] = round(spend.get(i.category, 0) + (i.amount or 0), 2)
    return jsonify(
        total=len(rows),
        total_value=round(sum(i.amount or 0 for i in rows), 2),
        spend_by_category=spend,
        by_status={s: sum(1 for i in rows if i.status == s) for s in ("Active", "Expiring Soon", "Expired", "Unknown")},
        expiring_soon=[{"id": i.id, "title": i.title, "days_left": i.days_left} for i in rows if i.status == "Expiring Soon"],
    )


# ---------- Admin API ----------
@bp.post(V + "/admin/companies/<int:cid>/status")
@auth_required
@role_required("SUPER_ADMIN")
def admin_company_status_api(cid):
    comp = db.session.get(Company, cid)
    if not comp:
        return err("Not found", 404)
    d = request.get_json(silent=True) or {}
    st = d.get("status")
    if st not in ("active", "suspended"):
        return err("status must be 'active' or 'suspended'", 422)
    comp.status = st
    db.session.commit()
    return jsonify(comp.to_dict())


# ---------- Docs ----------
@bp.get("/openapi.json")
def spec():
    return jsonify(build_spec())


@bp.get("/docs")
def docs():
    return SWAGGER_HTML
