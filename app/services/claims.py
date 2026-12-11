"""Enterprise Warranty Claim Workflow, Verification, Approval & Audit Trail."""
import json
import uuid
from .. import db
from ..models import (
    CLAIM_STATUSES,
    CLAIM_TRANSITIONS,
    Claim,
    ClaimDocument,
    ClaimHistory,
    OPEN_CLAIM_STATUSES,
    ROLE_COMPANY_ADMIN,
    ROLE_SERVICE_TECHNICIAN,
    ROLE_STORE_MANAGER,
    ROLE_SUPER_ADMIN,
    ROLE_SUPPORT_AGENT,
    ServiceCentre,
    TechnicianAssignment,
    TechnicianProfile,
    WarrantyCoverage,
    utcnow,
)
from .notifications import notify_user
from .rbac import get_effective_role
from .security import audit


def generate_claim_number():
    return f"CLM-{utcnow().strftime('%Y%m%d')}-{uuid.uuid4().hex[:6].upper()}"


def run_auto_verification(item, user_id, coverage_id=None):
    """Run automated non-blocking claim pre-checks. Never auto-approves or auto-rejects."""
    checks = []
    warranty_valid = True

    if item.user_id != user_id:
        checks.append("Ownership mismatch detected.")
        warranty_valid = False
    else:
        checks.append("Ownership verified.")

    if not item.purchase_date:
        checks.append("Purchase date missing; manual invoice verification required.")
        warranty_valid = False
    else:
        checks.append(f"Purchase date recorded: {item.purchase_date.isoformat()}.")

    if coverage_id:
        cov = db.session.get(WarrantyCoverage, coverage_id)
        if cov and cov.item_id == item.id:
            if cov.days_left is not None and cov.days_left < 0:
                checks.append(f"Selected coverage '{cov.title}' expired on {cov.expiry_date}.")
                warranty_valid = False
            else:
                checks.append(f"Selected coverage '{cov.title}' valid until {cov.expiry_date}.")
        else:
            checks.append("Selected coverage does not match item.")
            warranty_valid = False
    else:
        if item.days_left is not None and item.days_left < 0:
            checks.append(f"Item warranty expired on {item.expiry_date}.")
            warranty_valid = False
        elif item.expiry_date:
            checks.append(f"Warranty active until {item.expiry_date} ({item.days_left} days left).")
        else:
            checks.append("Warranty expiry unknown; manual review required.")
            warranty_valid = False

    has_invoice = bool(item.file or item.receipts)
    checks.append("Invoice attached." if has_invoice else "No purchase receipt attached.")

    existing_open = (
        Claim.query.filter(Claim.item_id == item.id, Claim.status.in_(list(OPEN_CLAIM_STATUSES))).count()
    )
    duplicate_flagged = existing_open > 0
    if duplicate_flagged:
        checks.append(f"Warning: {existing_open} open claim(s) already exist for this product.")

    return {
        "warranty_valid": warranty_valid,
        "duplicate_flagged": duplicate_flagged,
        "notes": " ".join(checks),
    }


def submit_claim(item, user, issue, issue_category="Hardware Defect", priority="Normal",
                 coverage_id=None, save_as_draft=False):
    """Create a claim with automated verification checks and immutable history."""
    issue_clean = (issue or "").strip()
    if not issue_clean:
        raise ValueError("Please describe the issue for the claim.")

    if priority not in ("Low", "Normal", "High", "Urgent"):
        priority = "Normal"

    ver = run_auto_verification(item, user.id, coverage_id=coverage_id)
    initial_status = "DRAFT" if save_as_draft else "SUBMITTED"

    c = Claim(
        claim_number=generate_claim_number(),
        item_id=item.id,
        company_id=item.company_id,
        user_id=user.id,
        coverage_id=coverage_id,
        issue_category=issue_category or "Hardware Defect",
        issue=issue_clean[:500],
        status=initial_status,
        priority=priority,
        verification_notes=ver["notes"],
        warranty_valid_at_submission=ver["warranty_valid"],
        duplicate_flagged=ver["duplicate_flagged"],
    )
    db.session.add(c)
    db.session.flush()

    db.session.add(
        ClaimHistory(
            claim_id=c.id,
            actor_id=user.id,
            from_status="",
            to_status=initial_status,
            action="created_draft" if save_as_draft else "submitted",
            remarks=ver["notes"],
        )
    )
    db.session.commit()

    audit("claim_submit", f"{c.ref} on {item.title}", user.id, item.company_id, "claim", c.id)
    if not save_as_draft:
        notify_user(
            user.id,
            "claim.submitted",
            context={"claim_number": c.ref, "product": item.title},
            company_id=item.company_id,
            link_url=f"/claims/{c.id}",
        )
    return c


def normalize_claim_status(raw_status):
    from ..models import LEGACY_CLAIM_STATUS_MAP
    if raw_status in CLAIM_STATUSES:
        return raw_status
    return LEGACY_CLAIM_STATUS_MAP.get(raw_status, raw_status)


def _check_transition_role(claim, actor, to_status):
    role = get_effective_role(actor, company_id=claim.company_id)
    is_owner = claim.user_id == actor.id or (claim.item and claim.item.user_id == actor.id)

    if role == ROLE_SUPER_ADMIN:
        return True
    if to_status == "SUBMITTED":
        return is_owner or role in (ROLE_COMPANY_ADMIN, ROLE_SUPPORT_AGENT, ROLE_STORE_MANAGER)
    if to_status == "CANCELLED":
        return is_owner or role in (ROLE_COMPANY_ADMIN, ROLE_SUPPORT_AGENT, ROLE_STORE_MANAGER)
    if to_status in ("UNDER_DOCUMENT_REVIEW", "UNDER_TECHNICAL_REVIEW"):
        return role in (ROLE_COMPANY_ADMIN, ROLE_SUPPORT_AGENT, ROLE_STORE_MANAGER)
    if to_status in ("APPROVED", "REJECTED"):
        return role in (ROLE_COMPANY_ADMIN, ROLE_STORE_MANAGER)
    if to_status == "SERVICE_ASSIGNED":
        return role in (ROLE_COMPANY_ADMIN, ROLE_STORE_MANAGER, ROLE_SUPPORT_AGENT)
    if to_status in ("REPAIR_IN_PROGRESS", "WAITING_FOR_PARTS", "REPAIR_COMPLETED"):
        if role == ROLE_SERVICE_TECHNICIAN:
            tech = TechnicianProfile.query.filter_by(user_id=actor.id, active=True).first()
            return bool(tech and claim.assigned_technician_id == tech.id)
        return role in (ROLE_COMPANY_ADMIN, ROLE_SUPPORT_AGENT)
    if to_status == "RESOLVED":
        return role in (ROLE_COMPANY_ADMIN, ROLE_STORE_MANAGER, ROLE_SUPPORT_AGENT)
    return False


def transition_claim(claim, actor, to_status, remarks="", rejection_reason="",
                     service_centre_id=None, technician_id=None, metadata=None):
    """Execute a validated, transaction-safe claim status transition with immutable history."""
    target = normalize_claim_status(to_status)
    if target not in CLAIM_STATUSES:
        raise ValueError(f"Unsupported claim status: {to_status}")

    if not _check_transition_role(claim, actor, target):
        raise PermissionError(f"Role is not authorized to transition claim to {target}.")

    current_norm = normalize_claim_status(claim.status)
    allowed = CLAIM_TRANSITIONS.get(current_norm, set())
    if target not in allowed:
        raise ValueError(f"Invalid status transition from {current_norm} to {target}.")

    if target == "REJECTED":
        reason = (rejection_reason or remarks or "").strip()
        if not reason:
            raise ValueError("A rejection reason is required when rejecting a claim.")
        claim.rejection_reason = reason
        claim.rejected_by_id = actor.id
        claim.rejected_at = utcnow()

    if target == "APPROVED":
        claim.approved_by_id = actor.id
        claim.approved_at = utcnow()
        claim.approval_remarks = (remarks or "").strip()

    sc_name = ""
    if target == "SERVICE_ASSIGNED":
        if not service_centre_id:
            raise ValueError("A service centre must be selected for SERVICE_ASSIGNED.")
        sc = db.session.get(ServiceCentre, int(service_centre_id))
        if not sc or (claim.company_id and sc.company_id != claim.company_id):
            raise ValueError("Selected service centre is invalid or belongs to another company.")
        claim.service_centre_id = sc.id
        sc_name = sc.name
        if technician_id:
            tech = db.session.get(TechnicianProfile, int(technician_id))
            if not tech or tech.service_centre_id != sc.id:
                raise ValueError("Selected technician does not belong to the chosen service centre.")
            claim.assigned_technician_id = tech.id
            db.session.add(
                TechnicianAssignment(
                    claim_id=claim.id,
                    service_centre_id=sc.id,
                    technician_id=tech.id,
                    assigned_by_id=actor.id,
                    notes=(remarks or "").strip(),
                )
            )
            notify_user(
                tech.user_id,
                "service.assigned",
                context={
                    "claim_number": claim.ref,
                    "product": claim.item.title,
                    "service_centre": sc.name,
                },
                company_id=claim.company_id,
                link_url=f"/claims/{claim.id}",
                commit=False,
            )

    prev = claim.status
    claim.status = target
    claim.updated_at = utcnow()

    db.session.add(
        ClaimHistory(
            claim_id=claim.id,
            actor_id=actor.id,
            from_status=prev,
            to_status=target,
            action=f"status_{target.lower()}",
            remarks=(rejection_reason if target == "REJECTED" else remarks) or "",
            metadata_json=json.dumps(metadata or {}),
        )
    )
    db.session.commit()

    audit("claim_transition", f"{claim.ref}: {prev} -> {target}", actor.id, claim.company_id, "claim", claim.id)

    claimant_id = claim.user_id or (claim.item.user_id if claim.item else None)
    if claimant_id:
        if target == "APPROVED":
            notify_user(
                claimant_id,
                "claim.approved",
                context={"claim_number": claim.ref, "product": claim.item.title, "remarks": remarks},
                company_id=claim.company_id,
                link_url=f"/claims/{claim.id}",
            )
        elif target == "REJECTED":
            notify_user(
                claimant_id,
                "claim.rejected",
                context={"claim_number": claim.ref, "product": claim.item.title, "reason": claim.rejection_reason},
                company_id=claim.company_id,
                link_url=f"/claims/{claim.id}",
            )
        elif target == "SERVICE_ASSIGNED":
            notify_user(
                claimant_id,
                "service.assigned",
                context={"claim_number": claim.ref, "product": claim.item.title, "service_centre": sc_name},
                company_id=claim.company_id,
                link_url=f"/claims/{claim.id}",
            )
        else:
            notify_user(
                claimant_id,
                "claim.status_changed",
                context={
                    "claim_number": claim.ref,
                    "product": claim.item.title,
                    "old_status": prev,
                    "status": target,
                    "remarks": remarks,
                },
                company_id=claim.company_id,
                link_url=f"/claims/{claim.id}",
            )
    return claim


def escalate_claim(claim, actor, reason):
    reason_clean = (reason or "").strip()
    if not reason_clean:
        raise ValueError("Escalation reason is required.")
    claim.escalated = True
    claim.escalation_reason = reason_clean[:250]
    claim.priority = "Urgent"
    claim.updated_at = utcnow()
    db.session.add(
        ClaimHistory(
            claim_id=claim.id,
            actor_id=actor.id,
            from_status=claim.status,
            to_status=claim.status,
            action="escalated",
            remarks=reason_clean,
        )
    )
    db.session.commit()
    audit("claim_escalated", f"{claim.ref}: {reason_clean[:120]}", actor.id, claim.company_id, "claim", claim.id)
    return claim


def attach_claim_document(claim, user, file_storage, doc_type="damage_photo"):
    from .uploads import save_private_file
    allowed_ext = {"jpg", "jpeg", "png"} if doc_type == "damage_photo" else {"jpg", "jpeg", "png", "pdf"}
    rel_name, orig, mime, size, _ = save_private_file(file_storage, subfolder="claims", allowed_ext=allowed_ext)
    doc = ClaimDocument(
        claim_id=claim.id,
        uploaded_by_id=user.id,
        doc_type=doc_type,
        file_name=rel_name,
        original_filename=orig,
        mime_type=mime,
        file_size=size,
    )
    db.session.add(doc)
    db.session.commit()
    return doc
