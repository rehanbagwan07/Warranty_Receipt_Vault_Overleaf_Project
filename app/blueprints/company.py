from datetime import date
import os
import re
from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from .. import db
from ..models import (
    Claim,
    Company,
    CompanyMembership,
    CustomerProfile,
    Item,
    OPEN_CLAIM_STATUSES,
    ROLE_COMPANY_ADMIN,
    ROLE_CUSTOMER,
    ROLE_SERVICE_TECHNICIAN,
    ROLE_STORE_MANAGER,
    ROLE_SUPER_ADMIN,
    ROLE_SUPPORT_AGENT,
    RepairRecord,
    ServiceAppointment,
    ServiceCentre,
    Store,
    TechnicianProfile,
    User,
    WarrantyCoverage,
    WarrantyPolicy,
    utcnow,
)
from ..services.rbac import (
    COMPANY_ASSIGNABLE_ROLES,
    can_assign_role,
    get_effective_role,
    get_membership,
    permission_required,
    role_required,
    scope_to_company,
    tenant_required,
)
from ..services.security import audit
from ..services.uploads import resolve_private_path, save_private_file

bp = Blueprint("company", __name__, url_prefix="/company")


def _slugify(name):
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    return s or "company"


@bp.route("/onboarding", methods=["GET", "POST"])
@login_required
def onboarding():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        btype = request.form.get("business_type", "Retailer").strip()
        email = request.form.get("email", "").strip().lower()
        phone = request.form.get("phone", "").strip()
        city = request.form.get("city", "").strip()
        state = request.form.get("state", "").strip()
        address = request.form.get("address", "").strip()
        brand_color = request.form.get("brand_color", "#4f46e5").strip() or "#4f46e5"
        if not name:
            flash("Company name is required.", "danger")
            return redirect(url_for("company.onboarding"))

        base_slug = _slugify(name)
        slug = base_slug
        n = 1
        while Company.query.filter_by(slug=slug).first():
            n += 1
            slug = f"{base_slug}-{n}"

        comp = Company(
            name=name,
            slug=slug,
            business_type=btype,
            email=email or current_user.email,
            phone=phone,
            city=city,
            state=state,
            address=address,
            brand_color=brand_color,
            status="active",
            created_by_id=current_user.id,
        )
        db.session.add(comp)
        db.session.flush()

        mem = CompanyMembership(
            user_id=current_user.id,
            company_id=comp.id,
            role_name=ROLE_COMPANY_ADMIN,
            title="Founder / Company Admin",
            active=True,
            invited_by_id=current_user.id,
        )
        db.session.add(mem)
        current_user.active_company_id = comp.id
        db.session.commit()
        audit("company_created", comp.name, current_user.id, comp.id, "company", comp.id)
        flash(f"Company workspace '{comp.name}' created.", "success")
        return redirect(url_for("company.dashboard"))

    memberships = (
        CompanyMembership.query.filter_by(user_id=current_user.id, active=True)
        .join(Company)
        .all()
    )
    all_companies = Company.query.order_by(Company.name).all() if current_user.is_super_admin else []
    return render_template("company_onboarding.html", memberships=memberships, all_companies=all_companies)


@bp.post("/switch/<int:cid>")
@login_required
def switch_company(cid):
    comp = db.session.get(Company, cid)
    if not comp:
        abort(404)
    if not current_user.is_super_admin and not get_membership(current_user, comp.id):
        abort(403)
    if not comp.is_active and not current_user.is_super_admin:
        flash("This company workspace is currently suspended.", "danger")
        return redirect(request.referrer or url_for("company.onboarding"))
    current_user.active_company_id = comp.id
    db.session.commit()
    audit("company_switched", comp.name, current_user.id, comp.id, "company", comp.id)
    flash(f"Switched active workspace to {comp.name}.", "info")
    eff = get_effective_role(current_user, company_id=comp.id)
    if eff == ROLE_SERVICE_TECHNICIAN:
        return redirect(url_for("service_centre.technician_jobs"))
    if eff == ROLE_STORE_MANAGER:
        return redirect(url_for("company.store_dashboard"))
    if eff == ROLE_SUPPORT_AGENT:
        return redirect(url_for("company.support_dashboard"))
    return redirect(url_for("company.dashboard"))


@bp.post("/personal")
@login_required
def switch_personal():
    current_user.active_company_id = None
    db.session.commit()
    flash("Switched to your personal product vault.", "info")
    return redirect(url_for("vault.dashboard"))


@bp.route("/dashboard")
@login_required
@tenant_required
@role_required(ROLE_SUPER_ADMIN, ROLE_COMPANY_ADMIN, ROLE_STORE_MANAGER, ROLE_SUPPORT_AGENT)
def dashboard():
    comp = g.company
    products = scope_to_company(Item.query.filter_by(soft_deleted=False), Item, comp.id).all()
    claims = scope_to_company(Claim.query, Claim, comp.id).order_by(Claim.created_at.desc()).all()
    customers = (
        CompanyMembership.query.filter_by(company_id=comp.id, role_name=ROLE_CUSTOMER, active=True).count()
    )
    customer_ids = {i.user_id for i in products}
    total_customers = max(customers, len(customer_ids))

    pending_review = sum(
        1 for c in claims if c.status in ("SUBMITTED", "UNDER_DOCUMENT_REVIEW", "UNDER_TECHNICAL_REVIEW")
    )
    approved_claims = sum(
        1 for c in claims if c.status in ("APPROVED", "SERVICE_ASSIGNED", "REPAIR_IN_PROGRESS", "REPAIR_COMPLETED", "RESOLVED")
    )
    service_requests = ServiceAppointment.query.filter_by(company_id=comp.id).count()

    completed_repairs = RepairRecord.query.filter(
        RepairRecord.company_id == comp.id,
        RepairRecord.status == "completed",
        RepairRecord.completed_at.isnot(None),
    ).all()
    if completed_repairs:
        avg_hours = round(
            sum((r.completed_at - r.started_at).total_seconds() / 3600.0 for r in completed_repairs)
            / len(completed_repairs),
            1,
        )
    else:
        avg_hours = 0.0

    techs = TechnicianProfile.query.filter_by(company_id=comp.id, active=True).all()
    tech_workload = []
    for t in techs:
        assigned_cnt = Claim.query.filter(
            Claim.company_id == comp.id,
            Claim.assigned_technician_id == t.id,
            Claim.status.in_(list(OPEN_CLAIM_STATUSES)),
        ).count()
        tech_workload.append({"name": t.user.name, "centre": t.service_centre.name, "open_jobs": assigned_cnt})

    active_warranties = sum(1 for p in products if p.status in ("Active", "Expiring Soon"))
    claim_by_status = {}
    for c in claims:
        claim_by_status[c.status] = claim_by_status.get(c.status, 0) + 1

    return render_template(
        "company_dashboard.html",
        company=comp,
        stats={
            "customers": total_customers,
            "products": len(products),
            "active_warranties": active_warranties,
            "pending_review": pending_review,
            "approved_claims": approved_claims,
            "service_requests": service_requests,
            "avg_resolution_hours": avg_hours,
            "stores": Store.query.filter_by(company_id=comp.id, active=True).count(),
            "service_centres": ServiceCentre.query.filter_by(company_id=comp.id).count(),
        },
        tech_workload=tech_workload,
        recent_claims=claims[:10],
        claim_by_status=claim_by_status,
    )


@bp.route("/store-dashboard")
@login_required
@tenant_required
@role_required(ROLE_SUPER_ADMIN, ROLE_COMPANY_ADMIN, ROLE_STORE_MANAGER)
def store_dashboard():
    comp = g.company
    mem = get_membership(current_user, comp.id)
    store = Store.query.filter_by(company_id=comp.id, manager_user_id=current_user.id).first()
    if not store and mem and mem.store_id:
        store = db.session.get(Store, mem.store_id)

    pq = Item.query.filter_by(company_id=comp.id, soft_deleted=False)
    cq = Claim.query.filter_by(company_id=comp.id)
    if store and get_effective_role(current_user, comp.id) == ROLE_STORE_MANAGER:
        pq = pq.filter_by(store_id=store.id)
        item_ids = [i.id for i in pq.all()]
        cq = cq.filter(Claim.item_id.in_(item_ids)) if item_ids else cq.filter(Claim.id == -1)

    products = pq.order_by(Item.created_at.desc()).all()
    claims = cq.order_by(Claim.created_at.desc()).all()
    stores = Store.query.filter_by(company_id=comp.id).all()
    return render_template(
        "store_dashboard.html",
        company=comp,
        assigned_store=store,
        stores=stores,
        products=products[:25],
        claims=claims[:20],
        stats={
            "products": len(products),
            "active_warranties": sum(1 for p in products if p.status in ("Active", "Expiring Soon")),
            "open_claims": sum(1 for c in claims if c.status in OPEN_CLAIM_STATUSES),
            "customers": len({p.user_id for p in products}),
        },
    )


@bp.route("/support-dashboard")
@login_required
@tenant_required
@role_required(ROLE_SUPER_ADMIN, ROLE_COMPANY_ADMIN, ROLE_SUPPORT_AGENT)
def support_dashboard():
    comp = g.company
    claims = Claim.query.filter_by(company_id=comp.id).order_by(Claim.created_at.desc()).all()
    queue = [c for c in claims if c.status in ("SUBMITTED", "UNDER_DOCUMENT_REVIEW", "UNDER_TECHNICAL_REVIEW")]
    escalated = [c for c in claims if c.escalated and c.status not in ("RESOLVED", "REJECTED", "CANCELLED")]
    return render_template(
        "support_dashboard.html",
        company=comp,
        queue=queue,
        escalated=escalated,
        all_claims=claims[:30],
    )


@bp.route("/settings", methods=["GET", "POST"])
@login_required
@tenant_required
@permission_required("company.manage")
def settings():
    comp = g.company
    if request.method == "POST":
        comp.name = request.form.get("name", comp.name).strip() or comp.name
        comp.business_type = request.form.get("business_type", comp.business_type).strip()
        comp.registration_number = request.form.get("registration_number", "").strip()
        comp.email = request.form.get("email", "").strip().lower()
        comp.phone = request.form.get("phone", "").strip()
        comp.address = request.form.get("address", "").strip()
        comp.city = request.form.get("city", "").strip()
        comp.state = request.form.get("state", "").strip()
        comp.brand_color = request.form.get("brand_color", "#4f46e5").strip() or "#4f46e5"

        logo = request.files.get("logo")
        if logo and logo.filename:
            try:
                rel_name, _, _, _, _ = save_private_file(logo, subfolder="logos", allowed_ext={"jpg", "jpeg", "png"})
                comp.logo_file = rel_name
            except ValueError as e:
                flash(str(e), "danger")
                return redirect(url_for("company.settings"))

        comp.updated_at = utcnow()
        db.session.commit()
        audit("company_updated", comp.name, current_user.id, comp.id, "company", comp.id)
        flash("Company profile & branding updated.", "success")
        return redirect(url_for("company.settings"))
    return render_template("company_settings.html", company=comp)


@bp.route("/logo/<int:cid>")
@login_required
def logo(cid):
    comp = db.session.get(Company, cid)
    if not comp or not comp.logo_file:
        abort(404)
    if not current_user.is_super_admin and not get_membership(current_user, comp.id):
        abort(403)
    path = resolve_private_path(comp.logo_file)
    if not path or not os.path.exists(path):
        abort(404)
    return send_file(path)


@bp.route("/employees", methods=["GET", "POST"])
@login_required
@tenant_required
@permission_required("employee.manage")
def employees():
    comp = g.company
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        name = request.form.get("name", "").strip()
        role_name = request.form.get("role_name", ROLE_SUPPORT_AGENT).strip().upper()
        title = request.form.get("title", "").strip()
        store_id = request.form.get("store_id", type=int)
        temp_password = request.form.get("password", "").strip() or "Welcome@123"

        if not can_assign_role(current_user, role_name, comp.id):
            flash("Unauthorized role assignment.", "danger")
            return redirect(url_for("company.employees"))

        user = User.query.filter_by(email=email).first()
        if not user:
            if not name or not email:
                flash("Name and email are required to invite a new user.", "danger")
                return redirect(url_for("company.employees"))
            user = User(name=name, email=email, role=role_name, active_company_id=comp.id)
            user.set_password(temp_password)
            db.session.add(user)
            db.session.flush()
        else:
            if not user.active_company_id:
                user.active_company_id = comp.id

        mem = CompanyMembership.query.filter_by(user_id=user.id, company_id=comp.id).first()
        if mem:
            mem.role_name = role_name
            mem.store_id = store_id
            mem.title = title
            mem.active = True
        else:
            db.session.add(
                CompanyMembership(
                    user_id=user.id,
                    company_id=comp.id,
                    store_id=store_id,
                    role_name=role_name,
                    title=title,
                    invited_by_id=current_user.id,
                )
            )
        db.session.commit()
        audit("employee_invited", f"{email} as {role_name}", current_user.id, comp.id, "company_membership", user.id)
        flash(f"Added/updated {email} as {role_name}.", "success")
        return redirect(url_for("company.employees"))

    members = (
        CompanyMembership.query.filter_by(company_id=comp.id)
        .join(User, CompanyMembership.user_id == User.id)
        .order_by(CompanyMembership.joined_at.desc())
        .all()
    )
    stores = Store.query.filter_by(company_id=comp.id, active=True).all()
    return render_template(
        "company_employees.html",
        company=comp,
        members=members,
        stores=stores,
        assignable_roles=COMPANY_ASSIGNABLE_ROLES,
    )


@bp.post("/employees/<int:mid>/toggle")
@login_required
@tenant_required
@permission_required("employee.manage")
def toggle_employee(mid):
    comp = g.company
    mem = db.session.get(CompanyMembership, mid)
    if not mem or mem.company_id != comp.id:
        abort(404)
    if mem.user_id == current_user.id:
        flash("You cannot disable your own active company membership.", "warning")
        return redirect(url_for("company.employees"))
    mem.active = not mem.active
    db.session.commit()
    audit("employee_toggled", f"Membership #{mem.id} active={mem.active}", current_user.id, comp.id)
    return redirect(url_for("company.employees"))


@bp.route("/stores", methods=["GET", "POST"])
@login_required
@tenant_required
@role_required(ROLE_SUPER_ADMIN, ROLE_COMPANY_ADMIN, ROLE_STORE_MANAGER)
def stores():
    comp = g.company
    if request.method == "POST":
        if get_effective_role(current_user, comp.id) not in (ROLE_SUPER_ADMIN, ROLE_COMPANY_ADMIN):
            abort(403)
        name = request.form.get("name", "").strip()
        code = request.form.get("code", "").strip().upper()
        if not name or not code:
            flash("Store name and code are required.", "danger")
            return redirect(url_for("company.stores"))
        if Store.query.filter_by(company_id=comp.id, code=code).first():
            flash("A store with that code already exists in your company.", "danger")
            return redirect(url_for("company.stores"))
        st = Store(
            company_id=comp.id,
            name=name,
            code=code,
            city=request.form.get("city", "").strip(),
            state=request.form.get("state", "").strip(),
            address=request.form.get("address", "").strip(),
            phone=request.form.get("phone", "").strip(),
            email=request.form.get("email", "").strip().lower(),
            manager_user_id=request.form.get("manager_user_id", type=int),
        )
        db.session.add(st)
        db.session.commit()
        audit("store_created", f"{st.name} ({st.code})", current_user.id, comp.id, "store", st.id)
        flash(f"Store '{st.name}' created.", "success")
        return redirect(url_for("company.stores"))

    rows = Store.query.filter_by(company_id=comp.id).order_by(Store.name).all()
    managers = (
        CompanyMembership.query.filter_by(company_id=comp.id, active=True)
        .filter(CompanyMembership.role_name.in_([ROLE_COMPANY_ADMIN, ROLE_STORE_MANAGER]))
        .all()
    )
    return render_template("company_stores.html", company=comp, stores=rows, managers=managers)


@bp.route("/policies", methods=["GET", "POST"])
@login_required
@tenant_required
@permission_required("policy.manage")
def policies():
    comp = g.company
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        if not name:
            flash("Policy name is required.", "danger")
            return redirect(url_for("company.policies"))
        pol = WarrantyPolicy(
            company_id=comp.id,
            name=name,
            category=request.form.get("category", "Electronics"),
            coverage_type=request.form.get("coverage_type", "manufacturer"),
            duration_months=max(1, request.form.get("duration_months", 12, type=int)),
            is_transferable=request.form.get("is_transferable") == "1",
            max_transfers=max(0, request.form.get("max_transfers", 2, type=int)),
            exclusions=request.form.get("exclusions", "").strip(),
            terms_text=request.form.get("terms_text", "").strip(),
        )
        db.session.add(pol)
        db.session.commit()
        audit("policy_created", pol.name, current_user.id, comp.id, "warranty_policy", pol.id)
        flash("Warranty policy created.", "success")
        return redirect(url_for("company.policies"))

    rows = WarrantyPolicy.query.filter_by(company_id=comp.id).order_by(WarrantyPolicy.created_at.desc()).all()
    return render_template(
        "company_policies.html",
        company=comp,
        policies=rows,
        cats=current_app.config["CATEGORIES"],
    )


@bp.route("/products", methods=["GET", "POST"])
@login_required
@tenant_required
@role_required(ROLE_SUPER_ADMIN, ROLE_COMPANY_ADMIN, ROLE_STORE_MANAGER, ROLE_SUPPORT_AGENT)
def products():
    comp = g.company
    if request.method == "POST":
        cust_email = request.form.get("customer_email", "").strip().lower()
        cust = User.query.filter_by(email=cust_email).first()
        if not cust:
            flash("Customer email must belong to an existing user.", "danger")
            return redirect(url_for("company.products"))
        try:
            pdate = date.fromisoformat(request.form["purchase_date"]) if request.form.get("purchase_date") else date.today()
            amount = float(request.form["amount"]) if request.form.get("amount") else None
            months = int(request.form.get("warranty_months") or 12)
        except ValueError:
            flash("Invalid date, amount, or warranty months.", "danger")
            return redirect(url_for("company.products"))
        it = Item(
            user_id=cust.id,
            company_id=comp.id,
            store_id=request.form.get("store_id", type=int),
            warranty_policy_id=request.form.get("warranty_policy_id", type=int),
            product=request.form.get("product", "").strip(),
            brand=request.form.get("brand", "").strip(),
            manufacturer=request.form.get("brand", "").strip(),
            model_number=request.form.get("model_number", "").strip(),
            store=request.form.get("store_name", "").strip() or comp.name,
            invoice_number=request.form.get("invoice_number", "").strip(),
            serial=request.form.get("serial", "").strip(),
            imei=request.form.get("imei", "").strip(),
            category=request.form.get("category", "Electronics"),
            purchase_date=pdate,
            registration_date=date.today(),
            amount=amount,
            warranty_months=months,
        )
        db.session.add(it)
        db.session.flush()
        db.session.add(
            WarrantyCoverage(
                item_id=it.id,
                policy_id=it.warranty_policy_id,
                coverage_type="manufacturer",
                title="Company Registered Warranty",
                start_date=pdate,
                duration_months=months,
                is_transferable=True,
            )
        )
        if not CompanyMembership.query.filter_by(user_id=cust.id, company_id=comp.id).first():
            db.session.add(CompanyMembership(user_id=cust.id, company_id=comp.id, role_name=ROLE_CUSTOMER))
        if not CustomerProfile.query.filter_by(user_id=cust.id, company_id=comp.id).first():
            db.session.add(CustomerProfile(user_id=cust.id, company_id=comp.id))
        db.session.commit()
        audit("company_product_registered", it.title, current_user.id, comp.id, "item", it.id)
        flash("Product registered for customer.", "success")
        return redirect(url_for("company.products"))

    rows = (
        Item.query.filter_by(company_id=comp.id, soft_deleted=False)
        .order_by(Item.created_at.desc())
        .all()
    )
    stores = Store.query.filter_by(company_id=comp.id, active=True).all()
    policies = WarrantyPolicy.query.filter_by(company_id=comp.id, active=True).all()
    return render_template(
        "company_products.html",
        company=comp,
        products=rows,
        stores=stores,
        policies=policies,
        cats=current_app.config["CATEGORIES"],
    )


@bp.route("/customers")
@login_required
@tenant_required
@role_required(ROLE_SUPER_ADMIN, ROLE_COMPANY_ADMIN, ROLE_STORE_MANAGER, ROLE_SUPPORT_AGENT)
def customers():
    comp = g.company
    cust_ids = {
        m.user_id
        for m in CompanyMembership.query.filter_by(company_id=comp.id, role_name=ROLE_CUSTOMER, active=True).all()
    }
    cust_ids.update(
        i.user_id for i in Item.query.filter_by(company_id=comp.id, soft_deleted=False).all()
    )
    users = User.query.filter(User.id.in_(cust_ids)).all() if cust_ids else []
    product_counts = {
        u.id: Item.query.filter_by(company_id=comp.id, user_id=u.id, soft_deleted=False).count() for u in users
    }
    return render_template("company_customers.html", company=comp, customers=users, product_counts=product_counts)
