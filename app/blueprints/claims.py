import os
from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from .. import db
from ..models import (
    CLAIM_STATUSES,
    CLAIM_TRANSITIONS,
    Claim,
    ClaimDocument,
    DAMAGE_CATEGORIES,
    DamageAssessment,
    Item,
    ROLE_COMPANY_ADMIN,
    ROLE_CUSTOMER,
    ROLE_SERVICE_TECHNICIAN,
    ROLE_STORE_MANAGER,
    ROLE_SUPPORT_AGENT,
    ServiceCentre,
    TechnicianProfile,
)
from ..services.claims import attach_claim_document, escalate_claim, submit_claim, transition_claim
from ..services.damage_ai import assess_claim_image, submit_human_review
from ..services.rbac import get_active_company, get_effective_role, get_membership
from ..services.uploads import resolve_private_path

bp = Blueprint("claims", __name__, url_prefix="/claims")


def _can_access_claim(claim, user):
    if not claim or not user:
        return False
    if user.is_super_admin:
        return True
    if claim.user_id == user.id or (claim.item and claim.item.user_id == user.id):
        return True
    if claim.company_id:
        m = get_membership(user, claim.company_id)
        if m and m.role_name in (ROLE_COMPANY_ADMIN, ROLE_STORE_MANAGER, ROLE_SUPPORT_AGENT):
            return True
        if m and m.role_name == ROLE_SERVICE_TECHNICIAN:
            tech = TechnicianProfile.query.filter_by(user_id=user.id, company_id=claim.company_id, active=True).first()
            return bool(tech and claim.assigned_technician_id == tech.id)
    return False


def _get_authorized_claim(cid):
    c = db.session.get(Claim, cid)
    if not c:
        abort(404)
    if not _can_access_claim(c, current_user):
        abort(403)
    return c


@bp.route("/")
@login_required
def index():
    status_filter = request.args.get("status", "").strip()
    comp = get_active_company(current_user)
    eff = get_effective_role(current_user, company_id=comp.id if comp else None)

    if current_user.is_super_admin:
        q = Claim.query
    elif comp and eff in (ROLE_COMPANY_ADMIN, ROLE_STORE_MANAGER, ROLE_SUPPORT_AGENT):
        q = Claim.query.filter_by(company_id=comp.id)
    elif eff == ROLE_SERVICE_TECHNICIAN:
        tech = TechnicianProfile.query.filter_by(user_id=current_user.id, active=True).first()
        q = Claim.query.filter_by(assigned_technician_id=tech.id) if tech else Claim.query.filter(Claim.id == -1)
    else:
        q = Claim.query.join(Item).filter(db.or_(Claim.user_id == current_user.id, Item.user_id == current_user.id))

    if status_filter:
        q = q.filter(Claim.status == status_filter)
    claims = q.order_by(Claim.created_at.desc(), Claim.id.desc()).all()
    return render_template(
        "claims_list.html",
        claims=claims,
        statuses=CLAIM_STATUSES,
        status_filter=status_filter,
        eff_role=eff,
    )


@bp.route("/new", methods=["GET", "POST"])
@login_required
def new():
    items = Item.query.filter_by(user_id=current_user.id, soft_deleted=False).order_by(Item.created_at.desc()).all()
    selected_iid = request.args.get("item_id", type=int) or request.form.get("item_id", type=int)
    if request.method == "POST":
        it = db.session.get(Item, selected_iid) if selected_iid else None
        if not it or it.user_id != current_user.id or it.soft_deleted:
            flash("Please select one of your registered products.", "danger")
            return redirect(url_for("claims.new"))
        try:
            c = submit_claim(
                it,
                current_user,
                issue=request.form.get("issue", ""),
                issue_category=request.form.get("issue_category", "Hardware Defect"),
                priority=request.form.get("priority", "Normal"),
                coverage_id=request.form.get("coverage_id", type=int),
                save_as_draft=request.form.get("action") == "draft",
            )
        except ValueError as e:
            flash(str(e), "danger")
            return redirect(url_for("claims.new", item_id=it.id))

        # Handle uploaded damage photographs and invoice documents
        for f in request.files.getlist("damage_photos"):
            if f and f.filename:
                try:
                    doc = attach_claim_document(c, current_user, f, doc_type="damage_photo")
                    assess_claim_image(c, doc.file_name, actor_id=current_user.id, claim_document_id=doc.id)
                except ValueError as e:
                    flash(f"Damage photo ({f.filename}): {e}", "warning")
        inv = request.files.get("invoice_doc")
        if inv and inv.filename:
            try:
                attach_claim_document(c, current_user, inv, doc_type="invoice")
            except ValueError as e:
                flash(f"Invoice attachment: {e}", "warning")

        flash(f"Claim {c.ref} created ({c.status}).", "success")
        return redirect(url_for("claims.detail", cid=c.id))

    return render_template(
        "claim_new.html",
        items=items,
        selected_iid=selected_iid,
        issue_categories=current_app.config["ISSUE_CATEGORIES"],
    )


@bp.route("/<int:cid>")
@login_required
def detail(cid):
    from ..services.claims import _check_transition_role
    c = _get_authorized_claim(cid)
    eff = get_effective_role(current_user, company_id=c.company_id)
    allowed_next = [
        s for s in sorted(CLAIM_TRANSITIONS.get(c.status, set())) if _check_transition_role(c, current_user, s)
    ]
    centres = (
        ServiceCentre.query.filter_by(company_id=c.company_id, status="active").all()
        if c.company_id
        else []
    )
    techs = (
        TechnicianProfile.query.filter_by(company_id=c.company_id, active=True).all()
        if c.company_id
        else []
    )
    return render_template(
        "claim_detail.html",
        claim=c,
        eff_role=eff,
        allowed_next=allowed_next,
        centres=centres,
        techs=techs,
        damage_categories=DAMAGE_CATEGORIES,
    )


@bp.post("/<int:cid>/transition")
@login_required
def transition(cid):
    c = _get_authorized_claim(cid)
    to_status = request.form.get("to_status", "").strip()
    remarks = request.form.get("remarks", "").strip()
    rejection_reason = request.form.get("rejection_reason", "").strip()
    sc_id = request.form.get("service_centre_id", type=int)
    tech_id = request.form.get("technician_id", type=int)
    try:
        transition_claim(
            c,
            current_user,
            to_status,
            remarks=remarks,
            rejection_reason=rejection_reason,
            service_centre_id=sc_id,
            technician_id=tech_id,
        )
        flash(f"Claim {c.ref} moved to {c.status}.", "success")
    except PermissionError as e:
        flash(str(e), "danger")
        abort(403)
    except ValueError as e:
        flash(str(e), "danger")
    return redirect(url_for("claims.detail", cid=cid))


@bp.post("/<int:cid>/escalate")
@login_required
def escalate(cid):
    c = _get_authorized_claim(cid)
    eff = get_effective_role(current_user, company_id=c.company_id)
    if eff == ROLE_CUSTOMER and c.user_id != current_user.id:
        abort(403)
    try:
        escalate_claim(c, current_user, request.form.get("reason", ""))
        flash("Claim escalated to Urgent priority.", "warning")
    except ValueError as e:
        flash(str(e), "danger")
    return redirect(url_for("claims.detail", cid=cid))


@bp.post("/<int:cid>/upload-document")
@login_required
def upload_document(cid):
    c = _get_authorized_claim(cid)
    f = request.files.get("file")
    doc_type = request.form.get("doc_type", "damage_photo")
    run_ai = request.form.get("run_ai", "1") == "1"
    try:
        doc = attach_claim_document(c, current_user, f, doc_type=doc_type)
        if doc_type == "damage_photo" and run_ai:
            assess_claim_image(c, doc.file_name, actor_id=current_user.id, claim_document_id=doc.id)
        flash("Document attached to claim.", "success")
    except ValueError as e:
        flash(str(e), "danger")
    return redirect(url_for("claims.detail", cid=cid))


@bp.get("/documents/<int:doc_id>")
@login_required
def view_document(doc_id):
    doc = db.session.get(ClaimDocument, doc_id)
    if not doc:
        abort(404)
    _get_authorized_claim(doc.claim_id)
    path = resolve_private_path(doc.file_name)
    if not path or not os.path.exists(path):
        abort(404)
    return send_file(path, as_attachment=request.args.get("dl") == "1")


@bp.post("/assessments/<int:aid>/review")
@login_required
def review_assessment(aid):
    a = db.session.get(DamageAssessment, aid)
    if not a:
        abort(404)
    claim = _get_authorized_claim(a.claim_id)
    eff = get_effective_role(current_user, company_id=claim.company_id)
    if not current_user.is_super_admin and eff not in (
        ROLE_COMPANY_ADMIN,
        ROLE_STORE_MANAGER,
        ROLE_SUPPORT_AGENT,
        ROLE_SERVICE_TECHNICIAN,
    ):
        abort(403)
    try:
        submit_human_review(
            a,
            current_user,
            request.form.get("reviewer_category", ""),
            notes=request.form.get("reviewer_notes", ""),
        )
        flash("Human review recorded for AI damage assessment.", "success")
    except ValueError as e:
        flash(str(e), "danger")
    return redirect(url_for("claims.detail", cid=a.claim_id))
