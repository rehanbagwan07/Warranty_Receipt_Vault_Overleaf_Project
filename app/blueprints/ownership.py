from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from .. import db
from ..models import Item, OwnershipTransfer
from ..services.ownership import (
    accept_transfer,
    cancel_transfer,
    expire_stale_transfers,
    initiate_transfer,
    reject_transfer,
    verify_transfer,
)

bp = Blueprint("ownership", __name__, url_prefix="/transfers")


@bp.route("/")
@login_required
def index():
    expire_stale_transfers()
    outgoing = (
        OwnershipTransfer.query.filter_by(from_user_id=current_user.id)
        .order_by(OwnershipTransfer.created_at.desc())
        .all()
    )
    incoming = (
        OwnershipTransfer.query.filter(
            db.or_(
                OwnershipTransfer.to_user_id == current_user.id,
                OwnershipTransfer.to_email == current_user.email.lower(),
            )
        )
        .order_by(OwnershipTransfer.created_at.desc())
        .all()
    )
    my_items = Item.query.filter_by(user_id=current_user.id, soft_deleted=False).all()
    return render_template("transfers.html", outgoing=outgoing, incoming=incoming, my_items=my_items)


@bp.post("/initiate/<int:iid>")
@login_required
def initiate(iid):
    it = db.session.get(Item, iid)
    if not it or it.soft_deleted:
        abort(404)
    try:
        tr, raw_token, raw_otp = initiate_transfer(
            it,
            current_user,
            request.form.get("to_email", ""),
            notes=request.form.get("notes", ""),
        )
        flash(
            f"Transfer {tr.transfer_ref} initiated! Recipient has been notified with their single-use OTP.",
            "success",
        )
        return redirect(url_for("ownership.index"))
    except PermissionError:
        abort(403)
    except ValueError as e:
        flash(str(e), "danger")
        return redirect(url_for("vault.detail", iid=iid))


@bp.route("/<int:tid>/respond", methods=["GET"])
@login_required
def respond(tid):
    tr = db.session.get(OwnershipTransfer, tid)
    if not tr:
        abort(404)
    if tr.to_user_id != current_user.id and tr.from_user_id != current_user.id:
        abort(403)
    return render_template("transfer_respond.html", tr=tr, token=request.args.get("token", ""))


@bp.post("/<int:tid>/verify")
@login_required
def verify(tid):
    tr = db.session.get(OwnershipTransfer, tid)
    if not tr:
        abort(404)
    try:
        verify_transfer(
            tr,
            current_user,
            otp=request.form.get("otp"),
            token=request.form.get("token"),
        )
        flash("Transfer verified! You may now accept ownership.", "success")
    except PermissionError:
        abort(403)
    except ValueError as e:
        flash(str(e), "danger")
    return redirect(url_for("ownership.respond", tid=tid))


@bp.post("/<int:tid>/accept")
@login_required
def accept(tid):
    tr = db.session.get(OwnershipTransfer, tid)
    if not tr:
        abort(404)
    try:
        accept_transfer(tr, current_user)
        flash(f"Ownership of '{tr.item.title}' transferred to you with full warranty history preserved!", "success")
        return redirect(url_for("vault.detail", iid=tr.item_id))
    except PermissionError:
        abort(403)
    except ValueError as e:
        flash(str(e), "danger")
        return redirect(url_for("ownership.respond", tid=tid))


@bp.post("/<int:tid>/reject")
@login_required
def reject(tid):
    tr = db.session.get(OwnershipTransfer, tid)
    if not tr:
        abort(404)
    try:
        reject_transfer(tr, current_user, reason=request.form.get("reason", ""))
        flash("Transfer rejected.", "info")
    except PermissionError:
        abort(403)
    except ValueError as e:
        flash(str(e), "danger")
    return redirect(url_for("ownership.index"))


@bp.post("/<int:tid>/cancel")
@login_required
def cancel(tid):
    tr = db.session.get(OwnershipTransfer, tid)
    if not tr:
        abort(404)
    try:
        cancel_transfer(tr, current_user)
        flash("Transfer cancelled.", "info")
    except PermissionError:
        abort(403)
    except ValueError as e:
        flash(str(e), "danger")
    return redirect(url_for("ownership.index"))
