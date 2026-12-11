from collections import Counter
import csv
from datetime import date
from functools import wraps
import io
import os
from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from flask_login import current_user, login_required
from .. import db
from ..models import (
    CLAIM_STATUSES,
    Company,
    Notification,
    OPEN_CLAIM_STATUSES,
    ServiceAppointment,
    Store,
    WarrantyCoverage,
    WarrantyPolicy,
    Item,
)
from ..services.claims import submit_claim, transition_claim
from ..services.notifications import mark_all_read, mark_read
from ..services.ocr import engine_name
from ..services.ownership import is_transfer_eligible
from ..services.security import audit
from ..services.uploads import ingest, remove_private_file, resolve_private_path

bp = Blueprint("vault", __name__)


def user_only(f):
    """Non-super-admin users (super admins manage the platform, they do not own personal receipts)."""
    @wraps(f)
    @login_required
    def w(*a, **k):
        if current_user.is_super_admin:
            return redirect(url_for("admin.panel"))
        return f(*a, **k)
    return w


def get_item(iid):
    it = db.session.get(Item, iid)
    if not it or it.soft_deleted or it.user_id != current_user.id:
        abort(404)
    return it


def read_form(it):
    """Copy form values onto the item. Returns an error string or None."""
    F = request.form
    try:
        it.purchase_date = date.fromisoformat(F["purchase_date"]) if F.get("purchase_date") else None
        it.amount = float(F["amount"]) if F.get("amount") else None
        it.warranty_months = int(F.get("warranty_months") or 0)
    except ValueError:
        return "Please check the date, amount and warranty period."
    if it.warranty_months < 0 or (it.amount is not None and it.amount < 0):
        return "Amount and warranty period cannot be negative."
    if not (F.get("product", "").strip() or F.get("store", "").strip()):
        return "Enter at least a product name or a store."
    it.product = F.get("product", "").strip()
    it.brand = F.get("brand", "").strip()
    it.manufacturer = F.get("manufacturer", "").strip() or it.brand
    it.model_number = F.get("model_number", "").strip()
    it.store = F.get("store", "").strip()
    it.invoice_number = F.get("invoice_number", "").strip()
    it.serial = F.get("serial", "").strip()
    it.imei = F.get("imei", "").strip()
    it.notes = F.get("notes", "").strip()
    it.category = F.get("category") if F.get("category") in current_app.config["CATEGORIES"] else "Others"
    it.is_transferable = F.get("is_transferable", "1") != "0"

    cid = F.get("company_id", type=int)
    if cid:
        comp = db.session.get(Company, cid)
        if comp and comp.is_active:
            it.company_id = comp.id
    sid = F.get("store_id", type=int)
    if sid:
        st = db.session.get(Store, sid)
        if st and (not it.company_id or st.company_id == it.company_id):
            it.store_id = st.id
    pid = F.get("warranty_policy_id", type=int)
    if pid:
        pol = db.session.get(WarrantyPolicy, pid)
        if pol and (not it.company_id or pol.company_id == it.company_id):
            it.warranty_policy_id = pol.id
    it.reminded = False
    return None


@bp.route("/")
def home():
    if current_user.is_authenticated:
        from .auth import _home_endpoint_for
        return redirect(url_for(_home_endpoint_for(current_user)))
    return render_template("landing.html")


# ---------------- dashboard: display, search, filter, sort ----------------
@bp.route("/dashboard")
@user_only
def dashboard():
    q, cat, status = (request.args.get(k, "").strip() for k in ("q", "category", "status"))
    sort = request.args.get("sort", "expiry")
    page = max(request.args.get("page", 1, type=int), 1)
    query = Item.query.filter_by(user_id=current_user.id, soft_deleted=False)
    if q:
        like = f"%{q}%"
        query = query.filter(
            db.or_(
                Item.product.ilike(like),
                Item.brand.ilike(like),
                Item.store.ilike(like),
                Item.serial.ilike(like),
                Item.model_number.ilike(like),
                Item.imei.ilike(like),
                Item.ocr_text.ilike(like),
            )
        )
    if cat:
        query = query.filter_by(category=cat)
    allitems = query.all()
    if status:
        allitems = [i for i in allitems if i.status == status]
    keys = {
        "expiry": lambda i: (i.days_left is None, i.days_left or 0),
        "date": lambda i: i.purchase_date or date.min,
        "amount": lambda i: i.amount or 0,
    }
    allitems.sort(key=keys.get(sort, keys["expiry"]), reverse=sort in ("date", "amount"))
    per = current_app.config["PER_PAGE"]
    pages = max((len(allitems) + per - 1) // per, 1)

    mine = Item.query.filter_by(user_id=current_user.id, soft_deleted=False).all()
    counts = {s: sum(1 for i in mine if i.status == s) for s in ("Active", "Expiring Soon", "Expired")}
    spend = {}
    for i in mine:
        spend[i.category] = round(spend.get(i.category, 0) + (i.amount or 0), 2)
    alerts = [i for i in mine if i.days_left is not None and 0 <= i.days_left <= (current_user.remind_days or 30)]
    open_claims = sum(1 for i in mine for c in i.claims if c.status in OPEN_CLAIM_STATUSES)
    upcoming_appts = (
        ServiceAppointment.query.filter(
            ServiceAppointment.customer_id == current_user.id,
            ServiceAppointment.appointment_date >= date.today(),
            ServiceAppointment.status != "cancelled",
        )
        .order_by(ServiceAppointment.appointment_date.asc())
        .limit(5)
        .all()
    )
    recent_service = [sh for i in mine for sh in i.service_history][:5]
    return render_template(
        "dashboard.html",
        items=allitems[(page - 1) * per: page * per],
        total=len(allitems),
        page=page,
        pages=pages,
        counts=counts,
        spend=spend,
        alerts=alerts,
        open_claims=open_claims,
        upcoming_appts=upcoming_appts,
        recent_service=recent_service,
        q=q,
        cat=cat,
        status=status,
        sort=sort,
        cats=current_app.config["CATEGORIES"],
        total_value=sum(i.amount or 0 for i in mine),
        n_items=len(mine),
        upcoming=sorted(
            (i for i in mine if i.days_left is not None and i.days_left >= 0),
            key=lambda i: i.days_left,
        )[:5],
    )


# ---------------- upload + validation + OCR ----------------
@bp.route("/upload", methods=["GET", "POST"])
@user_only
def upload():
    if request.method == "POST":
        saved = []
        cid = request.form.get("company_id", type=int) or current_user.active_company_id
        for f in (x for x in request.files.getlist("file") if x and x.filename):
            try:
                it, read = ingest(f, current_user.id, company_id=cid)
            except ValueError as e:
                flash(f"{f.filename}: {e}", "danger")
                continue
            audit("item_upload", it.title, current_user.id, cid, "item", it.id)
            saved.append(it)
            if read:
                flash(
                    f"Saved automatically as “{it.title}” · {it.store or 'store not found'} · {it.purchase_date}"
                    f" · amount {it.amount if it.amount is not None else 'not found'}.",
                    "success",
                )
            else:
                why = "" if engine_name() else " No OCR engine is installed (run: pip install rapidocr-onnxruntime)."
                flash(
                    f"“{it.title}” was saved, but no text could be read from the bill.{why} Open it to add details.",
                    "warning",
                )
        if not saved:
            return redirect(url_for("vault.upload"))
        return redirect(url_for("vault.detail", iid=saved[0].id) if len(saved) == 1 else url_for("vault.dashboard"))
    companies = Company.query.filter_by(status="active").order_by(Company.name).all()
    return render_template("upload.html", companies=companies)


@bp.post("/upload/ajax")
@user_only
def upload_ajax():
    try:
        cid = request.form.get("company_id", type=int) or current_user.active_company_id
        it, read = ingest(request.files.get("file"), current_user.id, company_id=cid)
    except ValueError as e:
        return jsonify(ok=False, error=str(e)), 422
    audit("item_upload", it.title, current_user.id, cid, "item", it.id)
    return jsonify(
        ok=True,
        id=it.id,
        read=read,
        title=it.title,
        store=it.store,
        date=str(it.purchase_date),
        amount=it.amount,
        category=it.category,
        months=it.warranty_months,
        serial=it.serial,
        expiry=str(it.expiry_date),
        status=it.status,
        url=url_for("vault.detail", iid=it.id),
    )


@bp.route("/reports")
@user_only
def reports():
    mine = Item.query.filter_by(user_id=current_user.id, soft_deleted=False).all()
    today = date.today()
    y, m = today.year, today.month
    fut = [(y + (m - 1 + k) // 12, (m - 1 + k) % 12 + 1) for k in range(12)]
    past = [(y + (m - 1 - k) // 12, (m - 1 - k) % 12 + 1) for k in range(11, -1, -1)]
    forecast = [sum(1 for i in mine if i.expiry_date and (i.expiry_date.year, i.expiry_date.month) == ym) for ym in fut]
    spend_m = [
        round(
            sum(i.amount or 0 for i in mine if i.purchase_date and (i.purchase_date.year, i.purchase_date.month) == ym),
            2,
        )
        for ym in past
    ]
    by_cat, stores = {}, Counter()
    for i in mine:
        by_cat[i.category] = round(by_cat.get(i.category, 0) + (i.amount or 0), 2)
        if i.store:
            stores[i.store] += i.amount or 0
    claims = [c for i in mine for c in i.claims]
    covered = [i for i in mine if i.status in ("Active", "Expiring Soon")]
    return render_template(
        "reports.html",
        n=len(mine),
        covered_value=sum(i.amount or 0 for i in covered),
        covered=len(covered),
        open_claims=sum(1 for c in claims if c.status in OPEN_CLAIM_STATUSES),
        claims=len(claims),
        f_labels=[date(a, b, 1).strftime("%b %y") for a, b in fut],
        forecast=forecast,
        s_labels=[date(a, b, 1).strftime("%b %y") for a, b in past],
        spend_m=spend_m,
        by_cat=by_cat,
        top_stores=stores.most_common(5),
        upcoming=sorted(
            (i for i in mine if i.days_left is not None and i.days_left >= 0),
            key=lambda i: i.days_left,
        )[:6],
    )


@bp.route("/items/new", methods=["GET", "POST"])
@user_only
def new():
    it = Item(user_id=current_user.id, registration_date=date.today())
    if request.method == "POST":
        err = read_form(it)
        if err:
            flash(err, "danger")
        else:
            db.session.add(it)
            db.session.flush()
            if it.purchase_date and (it.warranty_months or 0) > 0:
                db.session.add(
                    WarrantyCoverage(
                        item_id=it.id,
                        policy_id=it.warranty_policy_id,
                        coverage_type="manufacturer",
                        title="Standard Product Warranty",
                        start_date=it.purchase_date,
                        duration_months=it.warranty_months,
                        is_transferable=it.is_transferable,
                    )
                )
            db.session.commit()
            audit("item_create", it.title, current_user.id, it.company_id, "item", it.id)
            flash("Item added.", "success")
            return redirect(url_for("vault.detail", iid=it.id))
    companies = Company.query.filter_by(status="active").order_by(Company.name).all()
    return render_template(
        "item_form.html",
        it=it,
        title="Add item manually",
        cats=current_app.config["CATEGORIES"],
        companies=companies,
    )


@bp.route("/items/<int:iid>")
@user_only
def detail(iid):
    it = get_item(iid)
    eligible, eligibility_msg = is_transfer_eligible(it)
    return render_template(
        "item_detail.html",
        it=it,
        statuses=CLAIM_STATUSES,
        transfer_eligible=eligible,
        transfer_msg=eligibility_msg,
    )


@bp.route("/items/<int:iid>/edit", methods=["GET", "POST"])
@user_only
def edit(iid):
    it = get_item(iid)
    if request.method == "POST":
        err = read_form(it)
        if err:
            flash(err, "danger")
            db.session.rollback()
        else:
            db.session.commit()
            flash("Saved.", "success")
            return redirect(url_for("vault.detail", iid=iid))
    companies = Company.query.filter_by(status="active").order_by(Company.name).all()
    return render_template(
        "item_form.html",
        it=it,
        title="Review & edit details",
        cats=current_app.config["CATEGORIES"],
        companies=companies,
    )


@bp.route("/items/<int:iid>/coverages", methods=["POST"])
@user_only
def add_coverage(iid):
    it = get_item(iid)
    title = request.form.get("title", "").strip()
    ctype = request.form.get("coverage_type", "extended")
    component = request.form.get("component_name", "").strip()
    exclusions = request.form.get("exclusions", "").strip()
    try:
        months = int(request.form.get("duration_months") or 12)
        start_dt = (
            date.fromisoformat(request.form["start_date"])
            if request.form.get("start_date")
            else (it.purchase_date or date.today())
        )
    except ValueError:
        flash("Invalid coverage duration or start date.", "danger")
        return redirect(url_for("vault.detail", iid=iid))
    if not title or months <= 0:
        flash("Coverage title and positive duration are required.", "danger")
        return redirect(url_for("vault.detail", iid=iid))
    cov = WarrantyCoverage(
        item_id=it.id,
        coverage_type=ctype if ctype in ("manufacturer", "extended", "component", "amc") else "extended",
        title=title[:120],
        component_name=component[:80],
        start_date=start_dt,
        duration_months=months,
        is_transferable=request.form.get("is_transferable", "1") != "0",
        exclusions=exclusions,
    )
    db.session.add(cov)
    db.session.commit()
    audit("coverage_added", f"{title} on item #{it.id}", current_user.id, it.company_id, "item", it.id)
    flash("Warranty coverage added.", "success")
    return redirect(url_for("vault.detail", iid=iid))


@bp.route("/items/<int:iid>/delete", methods=["POST"])
@user_only
def delete(iid):
    it = get_item(iid)
    from ..models import DamageAssessment, OwnershipTransfer, RepairRecord, ServiceAppointment
    has_history = bool(
        it.claims
        or it.service_history
        or it.ownership_history
        or ServiceAppointment.query.filter_by(item_id=it.id).first()
        or RepairRecord.query.filter_by(item_id=it.id).first()
        or DamageAssessment.query.filter_by(item_id=it.id).first()
        or OwnershipTransfer.query.filter_by(item_id=it.id).first()
    )
    audit("item_delete", it.title, current_user.id, it.company_id, "item", it.id)
    if has_history:
        it.soft_deleted = True
        db.session.commit()
    else:
        if it.file:
            remove_private_file(it.file)
        db.session.delete(it)
        db.session.commit()
    flash("Item deleted.", "info")
    return redirect(url_for("vault.dashboard"))


@bp.route("/items/<int:iid>/file")
@user_only
def file(iid):
    it = get_item(iid)
    if not it.file:
        abort(404)
    path = resolve_private_path(it.file)
    if not path or not os.path.exists(path):
        abort(404)
    return send_file(path, as_attachment=request.args.get("dl") == "1")


# ---------------- quick claim logging (legacy compatible + enterprise workflow) ----------------
@bp.route("/items/<int:iid>/claims", methods=["POST"])
@user_only
def add_claim(iid):
    it = get_item(iid)
    issue = request.form.get("issue", "").strip()
    issue_category = request.form.get("issue_category", "Hardware Defect")
    priority = request.form.get("priority", "Normal")
    cov_id = request.form.get("coverage_id", type=int)
    try:
        submit_claim(it, current_user, issue, issue_category=issue_category, priority=priority, coverage_id=cov_id)
        flash("Claim submitted and queued for review.", "success")
    except ValueError as e:
        flash(str(e), "danger")
    return redirect(url_for("vault.detail", iid=iid))


@bp.route("/claims/<int:cid>/status", methods=["POST"])
@user_only
def claim_status(cid):
    from ..models import Claim
    c = db.session.get(Claim, cid)
    if not c or c.item.user_id != current_user.id:
        abort(404)
    new_status = request.form.get("status", "")
    try:
        transition_claim(c, current_user, new_status, remarks=request.form.get("remarks", ""))
        flash(f"Claim updated to {c.status}.", "success")
    except (ValueError, PermissionError) as e:
        flash(str(e), "danger")
    return redirect(url_for("vault.detail", iid=c.item_id))


# ---------------- notifications ----------------
@bp.route("/notifications")
@login_required
def notifications():
    rows = Notification.query.filter_by(user_id=current_user.id).order_by(Notification.created_at.desc()).limit(50).all()
    return render_template("notifications.html", notifications=rows)


@bp.post("/notifications/<int:nid>/read")
@login_required
def read_notification(nid):
    mark_read(nid, current_user.id)
    return redirect(request.referrer or url_for("vault.notifications"))


@bp.post("/notifications/read-all")
@login_required
def read_all_notifications():
    mark_all_read(current_user.id)
    flash("All notifications marked as read.", "info")
    return redirect(request.referrer or url_for("vault.notifications"))


# ---------------- export + profile ----------------
@bp.route("/export.csv")
@user_only
def export():
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(
        [
            "Product",
            "Brand",
            "Model",
            "Store",
            "Category",
            "Purchase date",
            "Amount",
            "Serial",
            "Warranty (months)",
            "Expiry date",
            "Days left",
            "Status",
        ]
    )
    for i in Item.query.filter_by(user_id=current_user.id, soft_deleted=False):
        w.writerow(
            [
                i.product,
                i.brand,
                i.model_number,
                i.store,
                i.category,
                i.purchase_date,
                i.amount,
                i.serial,
                i.warranty_months,
                i.expiry_date,
                i.days_left,
                i.status,
            ]
        )
    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=warranty_report.csv"},
    )


@bp.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    u = current_user
    if request.method == "POST":
        u.name = request.form.get("name", u.name).strip() or u.name
        u.phone = request.form.get("phone", u.phone or "").strip()
        u.remind_days = min(max(request.form.get("remind_days", 30, type=int), 1), 365)
        u.email_alerts = bool(request.form.get("email_alerts"))
        new_pw = request.form.get("new_password", "")
        if new_pw:
            if not u.check_password(request.form.get("current_password", "")):
                flash("Current password is incorrect.", "danger")
                return redirect(url_for("vault.profile"))
            if len(new_pw) < 6:
                flash("New password must be 6+ characters.", "danger")
                return redirect(url_for("vault.profile"))
            u.set_password(new_pw)
        for i in u.items:
            i.reminded = False
        db.session.commit()
        flash("Profile updated.", "success")
    return render_template("profile.html")
