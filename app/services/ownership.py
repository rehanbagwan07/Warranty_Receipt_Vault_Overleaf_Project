"""Secure Product Ownership Transfer Workflow (OTP/Token verification, history & warranty preservation)."""
from datetime import timedelta
from flask import current_app
from .. import db
from ..models import (
    OPEN_CLAIM_STATUSES,
    Claim,
    OwnershipTransfer,
    ProductOwnershipHistory,
    User,
    utcnow,
)
from .notifications import notify_user
from .security import audit, generate_otp, generate_token, hash_secret, verify_secret

MAX_OTP_ATTEMPTS = 5


def is_transfer_eligible(item):
    """Check whether product & warranty policy permit ownership transfer."""
    if not item or item.soft_deleted:
        return False, "Product not found."
    if not item.is_transferable:
        return False, "This product is marked as non-transferable."
    if item.warranty_policy:
        if not item.warranty_policy.is_transferable:
            return False, "The associated warranty policy does not permit ownership transfers."
        past_count = ProductOwnershipHistory.query.filter_by(item_id=item.id).count()
        if past_count >= (item.warranty_policy.max_transfers or 1):
            return False, f"Maximum transfer limit ({item.warranty_policy.max_transfers}) reached."
    active_covs = [c for c in item.coverages if c.active]
    if active_covs and not any(c.is_transferable for c in active_covs):
        return False, "None of the product's active warranty coverages are transferable."
    open_claims = Claim.query.filter(Claim.item_id == item.id, Claim.status.in_(list(OPEN_CLAIM_STATUSES))).count()
    if open_claims > 0:
        return False, "Cannot transfer product while warranty claims are still open."
    return True, "Eligible for transfer."


def expire_stale_transfers(item_id=None):
    now = utcnow()
    q = OwnershipTransfer.query.filter(
        OwnershipTransfer.status.in_(["pending", "verified"]),
        OwnershipTransfer.expires_at < now,
    )
    if item_id is not None:
        q = q.filter(OwnershipTransfer.item_id == item_id)
    changed = 0
    for tr in q.all():
        tr.status = "expired"
        changed += 1
    if changed:
        db.session.commit()


def initiate_transfer(item, from_user, to_email, notes=""):
    """Initiate an ownership transfer. Returns (transfer, raw_token, raw_otp)."""
    if item.user_id != from_user.id:
        raise PermissionError("Only the current product owner can initiate an ownership transfer.")

    expire_stale_transfers(item.id)

    eligible, reason = is_transfer_eligible(item)
    if not eligible:
        raise ValueError(reason)

    conflict = OwnershipTransfer.query.filter(
        OwnershipTransfer.item_id == item.id,
        OwnershipTransfer.status.in_(["pending", "verified"]),
    ).first()
    if conflict:
        raise ValueError("An active ownership transfer is already in progress for this product.")

    target_email = (to_email or "").strip().lower()
    if not target_email:
        raise ValueError("Recipient email is required.")
    if target_email == from_user.email.lower():
        raise ValueError("You cannot transfer a product to yourself.")

    to_user = User.query.filter_by(email=target_email, active=True).first()
    if not to_user:
        raise ValueError("Recipient must have an active registered account on the platform.")

    raw_token = generate_token(24)
    raw_otp = generate_otp(6)
    mins = current_app.config.get("TRANSFER_OTP_EXPIRY_MIN", 30)
    expires_at = utcnow() + timedelta(minutes=mins)

    tr = OwnershipTransfer(
        item_id=item.id,
        company_id=item.company_id,
        from_user_id=from_user.id,
        to_user_id=to_user.id,
        to_email=target_email,
        token_hash=hash_secret(raw_token),
        otp_hash=hash_secret(raw_otp),
        status="pending",
        verification_status="unverified",
        acceptance_status="pending",
        notes=(notes or "").strip()[:250],
        expires_at=expires_at,
    )
    db.session.add(tr)
    db.session.commit()

    audit("transfer_initiated", f"{tr.transfer_ref} item #{item.id} -> {target_email}",
          from_user.id, item.company_id, "ownership_transfer", tr.id)
    notify_user(
        from_user.id,
        "transfer.initiated",
        context={"product": item.title, "transfer_ref": tr.transfer_ref, "to_email": target_email},
        company_id=item.company_id,
        link_url="/transfers",
    )
    notify_user(
        to_user.id,
        "transfer.initiated",
        title=f"Incoming ownership transfer: {item.title}",
        message=(
            f"{from_user.name} wants to transfer '{item.title}' ({tr.transfer_ref}) to you. "
            f"Verification OTP: {raw_otp} (valid for {mins} minutes)."
        ),
        company_id=item.company_id,
        link_url=f"/transfers/{tr.id}/respond",
    )
    return tr, raw_token, raw_otp


def verify_transfer(transfer, actor, otp=None, token=None):
    """Verify transfer using single-use OTP or cryptographic verification token."""
    expire_stale_transfers(transfer.item_id)
    db.session.refresh(transfer)

    if transfer.status == "expired" or transfer.expires_at < utcnow():
        transfer.status = "expired"
        db.session.commit()
        raise ValueError("This transfer request has expired.")

    if transfer.status != "pending":
        raise ValueError(f"Transfer cannot be verified in status '{transfer.status}'.")

    if transfer.to_user_id != actor.id:
        raise PermissionError("Only the designated recipient can verify this transfer.")

    if transfer.otp_attempts >= MAX_OTP_ATTEMPTS:
        transfer.verification_status = "failed"
        transfer.status = "cancelled"
        db.session.commit()
        raise ValueError("Maximum OTP verification attempts exceeded. Transfer cancelled.")

    ok = False
    if token and verify_secret(token.strip(), transfer.token_hash):
        ok = True
    elif otp and verify_secret(otp.strip(), transfer.otp_hash):
        ok = True

    if not ok:
        transfer.otp_attempts += 1
        db.session.commit()
        raise ValueError("Invalid verification OTP or token.")

    transfer.verification_status = "verified"
    transfer.status = "verified"
    transfer.verified_at = utcnow()
    db.session.commit()
    audit("transfer_verified", transfer.transfer_ref, actor.id, transfer.company_id, "ownership_transfer", transfer.id)
    return transfer


def accept_transfer(transfer, actor):
    """Complete verified ownership transfer inside a transaction, preserving warranty & history."""
    expire_stale_transfers(transfer.item_id)
    db.session.refresh(transfer)

    if transfer.status == "expired":
        raise ValueError("This transfer request has expired.")
    if transfer.status != "verified" or transfer.verification_status != "verified":
        raise ValueError("Transfer must be verified before acceptance.")
    if transfer.to_user_id != actor.id:
        raise PermissionError("Only the designated recipient can accept this transfer.")

    item = transfer.item
    eligible, reason = is_transfer_eligible(item)
    if not eligible:
        raise ValueError(reason)

    prev_owner_id = transfer.from_user_id
    # Transfer ownership while strictly preserving purchase_date, warranty_months, coverages, receipts, claims, service history
    item.user_id = actor.id
    item.reminded = False
    item.updated_at = utcnow()

    transfer.status = "accepted"
    transfer.acceptance_status = "accepted"
    transfer.completed_at = utcnow()

    db.session.add(
        ProductOwnershipHistory(
            item_id=item.id,
            transfer_id=transfer.id,
            from_user_id=prev_owner_id,
            to_user_id=actor.id,
            notes=transfer.notes or "Verified ownership transfer completed.",
        )
    )
    db.session.commit()

    audit("transfer_completed", f"{transfer.transfer_ref} item #{item.id}", actor.id,
          transfer.company_id, "ownership_transfer", transfer.id)
    for uid in (prev_owner_id, actor.id):
        notify_user(
            uid,
            "transfer.completed",
            context={"product": item.title, "transfer_ref": transfer.transfer_ref},
            company_id=transfer.company_id,
            link_url="/transfers",
        )
    return transfer


def reject_transfer(transfer, actor, reason=""):
    if transfer.to_user_id != actor.id:
        raise PermissionError("Only the designated recipient can reject this transfer.")
    if transfer.status not in ("pending", "verified"):
        raise ValueError(f"Cannot reject transfer in status '{transfer.status}'.")
    transfer.status = "rejected"
    transfer.acceptance_status = "rejected"
    transfer.rejection_reason = (reason or "").strip()[:250]
    db.session.commit()
    audit("transfer_rejected", transfer.transfer_ref, actor.id, transfer.company_id, "ownership_transfer", transfer.id)
    notify_user(
        transfer.from_user_id,
        "transfer.rejected",
        context={
            "transfer_ref": transfer.transfer_ref,
            "product": transfer.item.title,
            "reason": transfer.rejection_reason,
        },
        company_id=transfer.company_id,
        link_url="/transfers",
    )
    return transfer


def cancel_transfer(transfer, actor):
    if transfer.from_user_id != actor.id:
        raise PermissionError("Only the transfer initiator can cancel this transfer.")
    if transfer.status not in ("pending", "verified"):
        raise ValueError(f"Cannot cancel transfer in status '{transfer.status}'.")
    transfer.status = "cancelled"
    db.session.commit()
    audit("transfer_cancelled", transfer.transfer_ref, actor.id, transfer.company_id, "ownership_transfer", transfer.id)
    return transfer
