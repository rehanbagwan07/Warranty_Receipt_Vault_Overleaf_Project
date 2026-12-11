"""Centralized Role-Based Access Control (RBAC) & Multi-Tenant Isolation."""
from functools import wraps
from flask import abort, flash, g, jsonify, redirect, request, url_for
from flask_login import current_user
from .. import db
from ..models import (
    Company,
    CompanyMembership,
    Permission,
    ROLE_COMPANY_ADMIN,
    ROLE_CUSTOMER,
    ROLE_SERVICE_TECHNICIAN,
    ROLE_STORE_MANAGER,
    ROLE_SUPER_ADMIN,
    ROLE_SUPPORT_AGENT,
    Role,
    RolePermission,
)

ROLE_PERMISSIONS = {
    ROLE_SUPER_ADMIN: {
        "platform.manage",
        "company.create",
        "company.manage",
        "company.suspend",
        "user.manage",
        "audit.view_all",
        "product.view",
        "product.manage",
        "claim.view",
        "claim.review",
        "claim.approve",
        "claim.assign",
        "service_centre.manage",
        "technician.manage",
        "repair.manage",
        "appointment.manage",
        "ai.review",
        "reports.view",
    },
    ROLE_COMPANY_ADMIN: {
        "company.manage",
        "employee.manage",
        "store.manage",
        "policy.manage",
        "customer.manage",
        "product.view",
        "product.manage",
        "claim.view",
        "claim.review",
        "claim.approve",
        "claim.assign",
        "service_centre.manage",
        "technician.manage",
        "appointment.manage",
        "repair.view",
        "ai.review",
        "reports.view",
        "audit.view_company",
    },
    ROLE_STORE_MANAGER: {
        "store.view",
        "customer.manage",
        "product.view",
        "product.manage",
        "claim.view",
        "claim.review",
        "claim.approve",
        "reports.view",
    },
    ROLE_SUPPORT_AGENT: {
        "product.view",
        "claim.view",
        "claim.review",
        "claim.verify_documents",
        "claim.assign",
        "appointment.manage",
        "ai.review",
        "customer.communicate",
    },
    ROLE_SERVICE_TECHNICIAN: {
        "repair.view_assigned",
        "repair.update",
        "repair.complete",
        "appointment.view_assigned",
        "ai.view",
        "ai.review",
    },
    ROLE_CUSTOMER: {
        "vault.own",
        "product.register_own",
        "claim.submit_own",
        "appointment.book_own",
        "transfer.initiate_own",
        "feedback.submit_own",
    },
}

COMPANY_ASSIGNABLE_ROLES = [
    ROLE_COMPANY_ADMIN,
    ROLE_STORE_MANAGER,
    ROLE_SUPPORT_AGENT,
    ROLE_SERVICE_TECHNICIAN,
    ROLE_CUSTOMER,
]


def seed_rbac():
    """Idempotently seed system roles and permissions."""
    all_codes = sorted({code for perms in ROLE_PERMISSIONS.values() for code in perms})
    perm_map = {p.code: p for p in Permission.query.all()}
    for code in all_codes:
        if code not in perm_map:
            p = Permission(code=code, module=code.split(".")[0], description=code.replace(".", " ").title())
            db.session.add(p)
            db.session.flush()
            perm_map[code] = p

    role_map = {r.name: r for r in Role.query.all()}
    for rname, perms in ROLE_PERMISSIONS.items():
        role_obj = role_map.get(rname)
        if not role_obj:
            role_obj = Role(name=rname, description=rname.replace("_", " ").title(), is_system=True)
            db.session.add(role_obj)
            db.session.flush()
            role_map[rname] = role_obj
        existing_pids = {rp.permission_id for rp in RolePermission.query.filter_by(role_id=role_obj.id).all()}
        for code in perms:
            pid = perm_map[code].id
            if pid not in existing_pids:
                db.session.add(RolePermission(role_id=role_obj.id, permission_id=pid))
    db.session.commit()


def get_actor():
    """Return authenticated user from either API bearer token (g.user) or session (current_user)."""
    u = getattr(g, "user", None)
    if u is not None:
        return u
    if current_user and current_user.is_authenticated:
        return current_user
    return None


def _is_api_request():
    return request.path.startswith("/api/")


def _deny(message, code=403):
    if _is_api_request():
        return jsonify(error=message), code
    abort(code)


def _unauthenticated():
    if _is_api_request():
        return jsonify(error="Authentication required"), 401
    return redirect(url_for("auth.login"))


def get_membership(user, company_id):
    if not user or not company_id:
        return None
    return CompanyMembership.query.filter_by(user_id=user.id, company_id=company_id, active=True).first()


def get_active_company(user):
    """Resolve user's verified active company context."""
    if not user:
        return None
    cid = getattr(g, "active_company_id", None) or user.active_company_id
    if not cid:
        # Auto-pick first active membership if the user has exactly one company role
        m = CompanyMembership.query.filter_by(user_id=user.id, active=True).first()
        if m:
            cid = m.company_id
    if not cid:
        return None
    comp = db.session.get(Company, cid)
    if not comp:
        return None
    if user.is_super_admin:
        return comp
    m = get_membership(user, comp.id)
    if not m:
        return None
    return comp


def get_effective_role(user, company_id=None):
    """Determine effective role for user (company membership strictly scoped when company_id is specified)."""
    if not user:
        return None
    if user.is_super_admin:
        return ROLE_SUPER_ADMIN
    if company_id is not None:
        m = get_membership(user, company_id)
        return m.role_name if m else None
    cid = getattr(g, "active_company_id", None) or user.active_company_id
    if cid:
        m = get_membership(user, cid)
        if m:
            return m.role_name
        return None
    # Check any active staff membership if user hasn't explicitly set active_company_id
    staff_m = (
        CompanyMembership.query.filter_by(user_id=user.id, active=True)
        .filter(CompanyMembership.role_name != ROLE_CUSTOMER)
        .first()
    )
    if staff_m:
        return staff_m.role_name
    return user.normalized_role


def has_role(user, *roles, company_id=None):
    if not user:
        return False
    if user.is_super_admin and ROLE_SUPER_ADMIN in roles:
        return True
    eff = get_effective_role(user, company_id=company_id)
    return eff in roles


def has_permission(user, perm_code, company_id=None):
    if not user:
        return False
    eff = get_effective_role(user, company_id=company_id)
    return perm_code in ROLE_PERMISSIONS.get(eff, set())


def can_assign_role(actor, target_role, company_id=None):
    """Prevent privilege escalation when assigning or inviting roles."""
    if not actor:
        return False
    if actor.is_super_admin:
        return target_role in ROLE_PERMISSIONS
    eff = get_effective_role(actor, company_id=company_id)
    if eff == ROLE_COMPANY_ADMIN:
        return target_role in COMPANY_ASSIGNABLE_ROLES
    return False


def role_required(*roles):
    """Decorator enforcing that actor holds one of the specified roles."""
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user = get_actor()
            if not user:
                return _unauthenticated()
            cid = kwargs.get("company_id") or getattr(g, "active_company_id", None) or user.active_company_id
            if not has_role(user, *roles, company_id=cid):
                return _deny("Insufficient role privileges.", 403)
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def permission_required(*perms):
    """Decorator enforcing that actor holds all specified permission codes."""
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user = get_actor()
            if not user:
                return _unauthenticated()
            cid = kwargs.get("company_id") or getattr(g, "active_company_id", None) or user.active_company_id
            if not all(has_permission(user, p, company_id=cid) for p in perms):
                return _deny("You do not have permission to perform this action.", 403)
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def tenant_required(fn):
    """Decorator ensuring verified active company context and active (non-suspended) tenant."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = get_actor()
        if not user:
            return _unauthenticated()
        req_cid = kwargs.get("company_id") or request.headers.get("X-Company-ID", type=int) or user.active_company_id
        if req_cid:
            comp = db.session.get(Company, req_cid)
            if not comp:
                return _deny("Company not found.", 404)
            if not user.is_super_admin and not get_membership(user, comp.id):
                return _deny("Access denied: you are not a member of this company.", 403)
        else:
            comp = get_active_company(user)
        if not comp:
            if _is_api_request():
                return jsonify(error="No active company workspace selected."), 400
            flash("Please select or create a company workspace first.", "warning")
            return redirect(url_for("company.onboarding"))
        if not comp.is_active and not user.is_super_admin:
            return _deny("This company workspace is currently suspended.", 403)
        g.company = comp
        g.active_company_id = comp.id
        return fn(*args, **kwargs)
    return wrapper


def scope_to_company(query, model, company_id):
    """Centralized tenant scoping for SQLAlchemy queries."""
    return query.filter(model.company_id == company_id)


def authorize_company_record(record, company_id):
    """Verify record belongs to the expected tenant."""
    if not record or getattr(record, "company_id", None) != company_id:
        return False
    return True
