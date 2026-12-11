from datetime import date
import os
from flask import Blueprint, abort, current_app, flash, g, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from .. import db
from ..models import (
    Claim,
    CompanyMembership,
    Item,
    ROLE_COMPANY_ADMIN,
    ROLE_SERVICE_TECHNICIAN,
    ROLE_STORE_MANAGER,
    ROLE_SUPER_ADMIN,
    ROLE_SUPPORT_AGENT,
    RepairRecord,
    ServiceAppointment,
    ServiceCentre,
    ServiceHistory,
    TechnicianProfile,
    User,
)
from ..services.rbac import get_effective_role, get_membership, permission_required, role_required, tenant_required
from ..services.service_centre import (
    add_technician,
    book_appointment,
    cancel_appointment,
    create_service_centre,
    get_available_slots,
    reschedule_appointment,
    submit_feedback,
    update_repair_progress,
)
from ..services.uploads import resolve_private_path, save_private_file

bp = Blueprint("service_centre", __name__, url_prefix="/service-centres")


@bp.route("/")
@login_required
@tenant_required
@role_required(ROLE_SUPER_ADMIN, ROLE_COMPANY_ADMIN, ROLE_STORE_MANAGER, ROLE_SUPPORT_AGENT)
def index():
    comp = g.company
    centres = ServiceCentre.query.filter_by(company_id=comp.id).order_by(ServiceCentre.name).all()
    appts = ServiceAppointment.query.filter_by(company_id=comp.id).order_by(ServiceAppointment.appointment_date.desc()).all()
    repairs = RepairRecord.query.filter_by(company_id=comp.id).all()
    completed = [r for r in repairs if r.status == "completed" and r.completed_at]
    avg_hrs = (
        round(sum((r.completed_at - r.started_at).total_seconds() / 3600.0 for r in completed) / len(completed), 1)
        if completed
        else 0.0
    )
    overdue = sum(
        1
        for a in appts
        if a.appointment_date < date.today() and a.status in ("scheduled", "confirmed", "rescheduled")
    )
    stats = {
        "total_requests": len(appts),
        "pending_assignments": Claim.query.filter_by(company_id=comp.id, status="APPROVED").count(),
        "active_repairs": sum(1 for r in repairs if r.status in ("in_progress", "waiting_for_parts")),
        "completed_repairs": len(completed),
        "overdue_repairs": overdue,
        "avg_resolution_hours": avg_hrs,
    }
    techs = TechnicianProfile.query.filter_by(company_id=comp.id, active=True).all()
    tech_stats = []
    for t in techs:
        t_repairs = [r for r in repairs if r.technician_id == t.id]
        tech_stats.append(
            {
                "tech": t,
                "active": sum(1 for r in t_repairs if r.status != "completed"),
                "completed": sum(1 for r in t_repairs if r.status == "completed"),
            }
        )
    return render_template(
        "service_centres.html",
        company=comp,
        centres=centres,
        stats=stats,
        tech_stats=tech_stats,
        appts=appts[:20],
    )


@bp.route("/new", methods=["GET", "POST"])
@login_required
@tenant_required
@permission_required("service_centre.manage")
def create():
    comp = g.company
    if request.method == "POST":
        brands = [b.strip() for b in request.form.get("brands", "").split(",") if b.strip()]
        try:
            sc = create_service_centre(comp.id, request.form, brands=brands)
            flash(f"Service centre '{sc.name}' registered.", "success")
            return redirect(url_for("service_centre.detail", sc_id=sc.id))
        except ValueError as e:
            flash(str(e), "danger")
    return render_template("service_centre_form.html", company=comp, cats=current_app.config["CATEGORIES"])


@bp.route("/<int:sc_id>", methods=["GET", "POST"])
@login_required
@tenant_required
@role_required(ROLE_SUPER_ADMIN, ROLE_COMPANY_ADMIN, ROLE_STORE_MANAGER, ROLE_SUPPORT_AGENT)
def detail(sc_id):
    comp = g.company
    sc = db.session.get(ServiceCentre, sc_id)
    if not sc or sc.company_id != comp.id:
        abort(404)

    if request.method == "POST":
        if get_effective_role(current_user, comp.id) not in (ROLE_SUPER_ADMIN, ROLE_COMPANY_ADMIN):
            abort(403)
        email = request.form.get("email", "").strip().lower()
        name = request.form.get("name", "").strip()
        user = User.query.filter_by(email=email).first()
        if not user:
            if not name or not email:
                flash("Technician name and email are required.", "danger")
                return redirect(url_for("service_centre.detail", sc_id=sc.id))
            user = User(name=name, email=email, role=ROLE_SERVICE_TECHNICIAN, active_company_id=comp.id)
            user.set_password(request.form.get("password", "").strip() or "Tech@123")
            db.session.add(user)
            db.session.flush()
        mem = CompanyMembership.query.filter_by(user_id=user.id, company_id=comp.id).first()
        if not mem:
            db.session.add(
                CompanyMembership(
                    user_id=user.id,
                    company_id=comp.id,
                    role_name=ROLE_SERVICE_TECHNICIAN,
                    title="Service Technician",
                    invited_by_id=current_user.id,
                )
            )
        skills = [s.strip() for s in request.form.get("skills", "").split(",") if s.strip()]
        add_technician(
            sc,
            user,
            specialization=request.form.get("specialization", "General Hardware").strip(),
            supported_brands=request.form.get("supported_brands", "").strip(),
            employee_code=request.form.get("employee_code", "").strip(),
            skills=skills,
        )
        flash(f"Technician {user.name} added to {sc.name}.", "success")
        return redirect(url_for("service_centre.detail", sc_id=sc.id))

    from ..services.service_centre import DEFAULT_SLOTS
    appts = ServiceAppointment.query.filter_by(service_centre_id=sc.id).order_by(ServiceAppointment.appointment_date.desc()).all()
    eff_role = get_effective_role(current_user, comp.id)
    return render_template(
        "service_centre_detail.html",
        company=comp,
        sc=sc,
        appts=appts,
        can_manage_techs=current_user.is_super_admin or eff_role == ROLE_COMPANY_ADMIN,
        slots=DEFAULT_SLOTS,
    )


@bp.get("/<int:sc_id>/slots")
@login_required
def slots_api(sc_id):
    sc = db.session.get(ServiceCentre, sc_id)
    if not sc:
        return jsonify(error="Service centre not found"), 404
    try:
        dt = date.fromisoformat(request.args.get("date", date.today().isoformat()))
    except ValueError:
        return jsonify(error="Invalid date"), 400
    tech_id = request.args.get("technician_id", type=int)
    return jsonify(slots=get_available_slots(sc.id, dt, technician_id=tech_id))


@bp.route("/appointments")
@login_required
def appointments():
    from ..services.service_centre import DEFAULT_SLOTS
    appts = (
        ServiceAppointment.query.filter_by(customer_id=current_user.id)
        .order_by(ServiceAppointment.appointment_date.desc(), ServiceAppointment.id.desc())
        .all()
    )
    return render_template("appointments.html", appointments=appts, today=date.today().isoformat(), slots=DEFAULT_SLOTS)


@bp.route("/appointments/book", methods=["GET", "POST"])
@login_required
def book():
    items = Item.query.filter_by(user_id=current_user.id, soft_deleted=False).all()
    selected_item_id = request.args.get("item_id", type=int) or request.form.get("item_id", type=int)
    selected_claim_id = request.args.get("claim_id", type=int) or request.form.get("claim_id", type=int)

    selected_item = db.session.get(Item, selected_item_id) if selected_item_id else (items[0] if items else None)
    if selected_item and selected_item.user_id != current_user.id:
        abort(403)

    cq = ServiceCentre.query.filter_by(status="active")
    if selected_item and selected_item.company_id:
        cq = cq.filter_by(company_id=selected_item.company_id)
    centres = cq.order_by(ServiceCentre.name).all()

    if request.method == "POST":
        if not selected_item:
            flash("Please register a product first before booking an appointment.", "danger")
            return redirect(url_for("service_centre.book"))
        sc = db.session.get(ServiceCentre, request.form.get("service_centre_id", type=int))
        if not sc:
            flash("Please select a valid service centre.", "danger")
            return redirect(url_for("service_centre.book", item_id=selected_item.id))
        try:
            appt_date = date.fromisoformat(request.form.get("appointment_date", ""))
        except ValueError:
            flash("Please select a valid appointment date.", "danger")
            return redirect(url_for("service_centre.book", item_id=selected_item.id))

        photo_rel = ""
        photo = request.files.get("supporting_photo")
        if photo and photo.filename:
            try:
                photo_rel, _, _, _, _ = save_private_file(photo, subfolder="appointments", allowed_ext={"jpg", "jpeg", "png"})
            except ValueError as e:
                flash(str(e), "danger")
                return redirect(url_for("service_centre.book", item_id=selected_item.id))

        claim = db.session.get(Claim, selected_claim_id) if selected_claim_id else None
        if claim and claim.item_id != selected_item.id:
            claim = None

        try:
            appt = book_appointment(
                sc,
                selected_item,
                current_user,
                appointment_date=appt_date,
                slot_start=request.form.get("slot_start", "10:00"),
                service_type=request.form.get("service_type", "In-Centre Diagnostics & Repair"),
                problem_description=request.form.get("problem_description", ""),
                claim=claim,
                technician_id=request.form.get("technician_id", type=int),
                supporting_photo=photo_rel,
            )
            flash(f"Appointment {appt.appointment_ref} booked successfully.", "success")
            return redirect(url_for("service_centre.appointments"))
        except ValueError as e:
            flash(str(e), "danger")

    from ..services.service_centre import DEFAULT_SLOTS
    return render_template(
        "appointment_book.html",
        items=items,
        selected_item=selected_item,
        selected_claim_id=selected_claim_id,
        centres=centres,
        service_types=current_app.config["SERVICE_TYPES"],
        today=date.today().isoformat(),
        slots=DEFAULT_SLOTS,
    )


@bp.post("/appointments/<int:aid>/reschedule")
@login_required
def reschedule(aid):
    appt = db.session.get(ServiceAppointment, aid)
    if not appt:
        abort(404)
    if appt.customer_id != current_user.id and not current_user.is_super_admin and not get_membership(current_user, appt.company_id):
        abort(403)
    try:
        new_dt = date.fromisoformat(request.form.get("appointment_date", ""))
        reschedule_appointment(appt, current_user, new_dt, request.form.get("slot_start", "10:00"))
        flash("Appointment rescheduled.", "success")
    except ValueError as e:
        flash(str(e), "danger")
    return redirect(request.referrer or url_for("service_centre.appointments"))


@bp.post("/appointments/<int:aid>/cancel")
@login_required
def cancel(aid):
    appt = db.session.get(ServiceAppointment, aid)
    if not appt:
        abort(404)
    if appt.customer_id != current_user.id and not current_user.is_super_admin and not get_membership(current_user, appt.company_id):
        abort(403)
    try:
        cancel_appointment(appt, current_user)
        flash("Appointment cancelled.", "info")
    except ValueError as e:
        flash(str(e), "danger")
    return redirect(request.referrer or url_for("service_centre.appointments"))


# ---------------- Technician Workspace ----------------
@bp.route("/technician/jobs")
@login_required
@role_required(ROLE_SUPER_ADMIN, ROLE_COMPANY_ADMIN, ROLE_SERVICE_TECHNICIAN)
def technician_jobs():
    if current_user.is_super_admin:
        tech_profiles = TechnicianProfile.query.filter_by(active=True).all()
    else:
        tech_profiles = TechnicianProfile.query.filter_by(user_id=current_user.id, active=True).all()
    tech_ids = [t.id for t in tech_profiles]

    if tech_ids:
        assigned_claims = (
            Claim.query.filter(Claim.assigned_technician_id.in_(tech_ids))
            .order_by(Claim.updated_at.desc())
            .all()
        )
        appts = (
            ServiceAppointment.query.filter(ServiceAppointment.technician_id.in_(tech_ids))
            .order_by(ServiceAppointment.appointment_date.asc())
            .all()
        )
        repairs = (
            RepairRecord.query.filter(RepairRecord.technician_id.in_(tech_ids))
            .order_by(RepairRecord.started_at.desc())
            .all()
        )
    else:
        assigned_claims, appts, repairs = [], [], []

    todays = [a for a in appts if a.appointment_date == date.today() and a.status != "cancelled"]
    return render_template(
        "technician_dashboard.html",
        tech_profiles=tech_profiles,
        assigned_claims=assigned_claims,
        appointments=appts,
        todays_appointments=todays,
        repairs=repairs,
        stats={
            "assigned": len(assigned_claims),
            "today": len(todays),
            "pending": sum(1 for c in assigned_claims if c.status == "SERVICE_ASSIGNED"),
            "active": sum(1 for r in repairs if r.status in ("in_progress", "waiting_for_parts")),
            "completed": sum(1 for r in repairs if r.status == "completed"),
        },
    )


@bp.post("/technician/repairs/update")
@login_required
@role_required(ROLE_SUPER_ADMIN, ROLE_COMPANY_ADMIN, ROLE_SERVICE_TECHNICIAN)
def technician_update_repair():
    claim_id = request.form.get("claim_id", type=int)
    appt_id = request.form.get("appointment_id", type=int)
    claim = db.session.get(Claim, claim_id) if claim_id else None
    appt = db.session.get(ServiceAppointment, appt_id) if appt_id else None
    if not claim and not appt:
        abort(400)

    item = claim.item if claim else appt.item
    tech = None
    if not current_user.is_super_admin:
        tech = TechnicianProfile.query.filter_by(user_id=current_user.id, active=True).first()
        if not tech:
            abort(403)
        if claim and claim.assigned_technician_id != tech.id:
            abort(403)
        if appt and appt.technician_id != tech.id:
            abort(403)
    else:
        tid = (claim.assigned_technician_id if claim else None) or (appt.technician_id if appt else None)
        tech = db.session.get(TechnicianProfile, tid) if tid else TechnicianProfile.query.first()
        if not tech:
            flash("No technician profile available.", "danger")
            return redirect(url_for("service_centre.technician_jobs"))

    photo_paths = []
    for f in request.files.getlist("repair_photos"):
        if f and f.filename:
            try:
                rel, _, _, _, _ = save_private_file(f, subfolder="repairs", allowed_ext={"jpg", "jpeg", "png"})
                photo_paths.append(rel)
            except ValueError as e:
                flash(str(e), "warning")

    try:
        cost = float(request.form.get("repair_cost") or 0)
    except ValueError:
        cost = 0.0

    try:
        update_repair_progress(
            tech,
            current_user,
            item,
            status=request.form.get("status", "in_progress"),
            diagnosis=request.form.get("diagnosis", ""),
            repair_performed=request.form.get("repair_performed", ""),
            parts_replaced=request.form.get("parts_replaced", ""),
            repair_cost=cost,
            remarks=request.form.get("remarks", ""),
            photo_paths=photo_paths,
            claim=claim,
            appointment=appt,
        )
        flash("Repair progress updated.", "success")
    except ValueError as e:
        flash(str(e), "danger")
    return redirect(request.referrer or url_for("service_centre.technician_jobs"))


@bp.get("/repairs/<int:rec_id>/photo/<int:idx>")
@login_required
def repair_photo(rec_id, idx):
    rec = db.session.get(RepairRecord, rec_id)
    if not rec:
        abort(404)
    item = db.session.get(Item, rec.item_id)
    allowed = (
        current_user.is_super_admin
        or (item and item.user_id == current_user.id)
        or bool(get_membership(current_user, rec.company_id))
    )
    if not allowed:
        abort(403)
    photos = rec.photos
    if idx < 0 or idx >= len(photos):
        abort(404)
    path = resolve_private_path(photos[idx])
    if not path or not os.path.exists(path):
        abort(404)
    return send_file(path)


@bp.post("/history/<int:sh_id>/feedback")
@login_required
def service_feedback(sh_id):
    sh = db.session.get(ServiceHistory, sh_id)
    if not sh:
        abort(404)
    try:
        submit_feedback(sh, current_user, request.form.get("rating", 5), request.form.get("customer_feedback", ""))
        flash("Thank you for your service feedback!", "success")
    except PermissionError:
        abort(403)
    except ValueError as e:
        flash(str(e), "danger")
    return redirect(url_for("vault.detail", iid=sh.item_id))
