"""Service Centre Management, Technician Assignment, Appointment Booking & Repair History."""
from datetime import date
import json
import uuid
from sqlalchemy.exc import IntegrityError
from .. import db
from ..models import (
    ClaimHistory,
    RepairRecord,
    ServiceAppointment,
    ServiceCentre,
    ServiceCentreBrand,
    ServiceHistory,
    TechnicianAssignment,
    TechnicianProfile,
    TechnicianSkill,
    utcnow,
)
from .notifications import notify_user
from .security import audit

DEFAULT_SLOTS = [
    ("09:00", "10:00"),
    ("10:00", "11:00"),
    ("11:00", "12:00"),
    ("12:00", "13:00"),
    ("14:00", "15:00"),
    ("15:00", "16:00"),
    ("16:00", "17:00"),
    ("17:00", "18:00"),
]


def create_service_centre(company_id, data, brands=None):
    name = (data.get("name") or "").strip()
    if not name:
        raise ValueError("Service centre name is required.")
    sc = ServiceCentre(
        company_id=company_id,
        name=name,
        registration_number=(data.get("registration_number") or "").strip(),
        contact_person=(data.get("contact_person") or "").strip(),
        email=(data.get("email") or "").strip().lower(),
        phone=(data.get("phone") or "").strip(),
        address=(data.get("address") or "").strip(),
        city=(data.get("city") or "").strip(),
        state=(data.get("state") or "").strip(),
        pin_code=(data.get("pin_code") or "").strip(),
        supported_categories=(data.get("supported_categories") or "Electronics,Appliances").strip(),
        operating_hours=(data.get("operating_hours") or "09:00-18:00 Mon-Sat").strip(),
        status=data.get("status") if data.get("status") in ("active", "inactive", "suspended") else "active",
    )
    db.session.add(sc)
    db.session.flush()
    for b in brands or []:
        b_clean = b.strip()
        if b_clean:
            db.session.add(ServiceCentreBrand(service_centre_id=sc.id, brand_name=b_clean))
    db.session.commit()
    return sc


def add_technician(service_centre, user, specialization="General Hardware", supported_brands="",
                   employee_code="", skills=None):
    existing = TechnicianProfile.query.filter_by(user_id=user.id, service_centre_id=service_centre.id).first()
    if existing:
        existing.active = True
        existing.specialization = specialization or existing.specialization
        db.session.commit()
        return existing
    tp = TechnicianProfile(
        user_id=user.id,
        company_id=service_centre.company_id,
        service_centre_id=service_centre.id,
        employee_code=employee_code or f"TECH-{user.id:04d}",
        specialization=specialization,
        supported_brands=supported_brands,
        available=True,
        active=True,
    )
    db.session.add(tp)
    db.session.flush()
    for s in skills or []:
        s_clean = s.strip()
        if s_clean:
            db.session.add(TechnicianSkill(technician_id=tp.id, skill_name=s_clean))
    db.session.commit()
    return tp


def _slot_key(service_centre_id, technician_id, appt_date, slot_start):
    tech_part = str(technician_id or "center")
    return f"{service_centre_id}:{tech_part}:{appt_date.isoformat()}:{slot_start}"


def get_available_slots(service_centre_id, target_date, technician_id=None):
    """Return slot availability for a service centre / technician on a given date."""
    q = ServiceAppointment.query.filter(
        ServiceAppointment.service_centre_id == service_centre_id,
        ServiceAppointment.appointment_date == target_date,
        ServiceAppointment.status != "cancelled",
    )
    if technician_id:
        q = q.filter(ServiceAppointment.technician_id == technician_id)
    booked = {(a.slot_start, a.technician_id) for a in q.all()}
    techs = TechnicianProfile.query.filter_by(
        service_centre_id=service_centre_id, active=True, available=True
    ).all()
    out = []
    for start, end in DEFAULT_SLOTS:
        if technician_id:
            is_free = (start, technician_id) not in booked
        elif techs:
            is_free = any((start, t.id) not in booked for t in techs)
        else:
            is_free = (start, None) not in booked
        out.append({"slot_start": start, "slot_end": end, "available": is_free})
    return out


def book_appointment(service_centre, item, customer, appointment_date, slot_start, slot_end=None,
                     service_type="In-Centre Diagnostics & Repair", problem_description="",
                     claim=None, technician_id=None, supporting_photo=""):
    """Book a service appointment with transaction-safe double-booking prevention."""
    if service_centre.status != "active":
        raise ValueError("Selected service centre is not currently active.")
    if item.company_id and item.company_id != service_centre.company_id:
        raise ValueError("Service centre does not belong to the product's company.")
    if appointment_date < date.today():
        raise ValueError("Appointment date cannot be in the past.")

    if not slot_end:
        slot_end = next((e for s, e in DEFAULT_SLOTS if s == slot_start), "10:00")

    chosen_tech = None
    if technician_id:
        chosen_tech = db.session.get(TechnicianProfile, int(technician_id))
        if not chosen_tech or chosen_tech.service_centre_id != service_centre.id or not chosen_tech.active:
            raise ValueError("Selected technician is invalid or inactive.")
    else:
        # Auto-pick first free active technician at this centre for that slot
        techs = TechnicianProfile.query.filter_by(
            service_centre_id=service_centre.id, active=True, available=True
        ).all()
        for t in techs:
            conflict = ServiceAppointment.query.filter(
                ServiceAppointment.service_centre_id == service_centre.id,
                ServiceAppointment.technician_id == t.id,
                ServiceAppointment.appointment_date == appointment_date,
                ServiceAppointment.slot_start == slot_start,
                ServiceAppointment.status != "cancelled",
            ).first()
            if not conflict:
                chosen_tech = t
                break
        if techs and chosen_tech is None:
            raise ValueError("No technicians are available for the selected date and slot.")

    tech_id_val = chosen_tech.id if chosen_tech else None
    key = _slot_key(service_centre.id, tech_id_val, appointment_date, slot_start)

    conflict = ServiceAppointment.query.filter_by(active_slot_key=key).first()
    if conflict:
        raise ValueError("This technician or appointment slot is already booked.")

    appt = ServiceAppointment(
        appointment_ref=f"APT-{utcnow().strftime('%Y%m%d')}-{uuid.uuid4().hex[:5].upper()}",
        company_id=service_centre.company_id,
        service_centre_id=service_centre.id,
        claim_id=claim.id if claim else None,
        item_id=item.id,
        customer_id=customer.id,
        technician_id=tech_id_val,
        appointment_date=appointment_date,
        slot_start=slot_start,
        slot_end=slot_end,
        active_slot_key=key,
        service_type=service_type,
        problem_description=(problem_description or "").strip(),
        supporting_photo=supporting_photo,
        status="scheduled",
    )
    db.session.add(appt)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise ValueError("This technician or appointment slot is already booked.")

    audit("appointment_booked", f"{appt.appointment_ref} at {service_centre.name}", customer.id,
          service_centre.company_id, "service_appointment", appt.id)
    notify_user(
        customer.id,
        "appointment.booked",
        context={
            "appointment_ref": appt.appointment_ref,
            "service_centre": service_centre.name,
            "date": appointment_date.isoformat(),
            "slot": f"{slot_start}-{slot_end}",
        },
        company_id=service_centre.company_id,
        link_url="/service-centres/appointments",
    )
    if chosen_tech:
        notify_user(
            chosen_tech.user_id,
            "appointment.booked",
            context={
                "appointment_ref": appt.appointment_ref,
                "service_centre": service_centre.name,
                "date": appointment_date.isoformat(),
                "slot": f"{slot_start}-{slot_end}",
            },
            company_id=service_centre.company_id,
            link_url="/service-centres/technician/jobs",
        )
    return appt


def reschedule_appointment(appt, actor, new_date, new_slot_start, new_slot_end=None):
    if appt.status in ("completed", "cancelled"):
        raise ValueError(f"Cannot reschedule a {appt.status} appointment.")
    if new_date < date.today():
        raise ValueError("New appointment date cannot be in the past.")
    if not new_slot_end:
        new_slot_end = next((e for s, e in DEFAULT_SLOTS if s == new_slot_start), "10:00")
    new_key = _slot_key(appt.service_centre_id, appt.technician_id, new_date, new_slot_start)
    conflict = ServiceAppointment.query.filter(
        ServiceAppointment.active_slot_key == new_key,
        ServiceAppointment.id != appt.id,
    ).first()
    if conflict:
        raise ValueError("Requested slot is already booked.")

    appt.appointment_date = new_date
    appt.slot_start = new_slot_start
    appt.slot_end = new_slot_end
    appt.active_slot_key = new_key
    appt.status = "rescheduled"
    appt.updated_at = utcnow()
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise ValueError("Requested slot is already booked.")

    audit("appointment_rescheduled", appt.appointment_ref, actor.id, appt.company_id, "service_appointment", appt.id)
    notify_user(
        appt.customer_id,
        "appointment.rescheduled",
        context={
            "appointment_ref": appt.appointment_ref,
            "date": new_date.isoformat(),
            "slot": f"{new_slot_start}-{new_slot_end}",
        },
        company_id=appt.company_id,
        link_url="/service-centres/appointments",
    )
    return appt


def cancel_appointment(appt, actor):
    if appt.status == "completed":
        raise ValueError("Cannot cancel a completed appointment.")
    appt.status = "cancelled"
    appt.active_slot_key = None
    appt.updated_at = utcnow()
    db.session.commit()
    audit("appointment_cancelled", appt.appointment_ref, actor.id, appt.company_id, "service_appointment", appt.id)
    notify_user(
        appt.customer_id,
        "appointment.cancelled",
        context={"appointment_ref": appt.appointment_ref},
        company_id=appt.company_id,
        link_url="/service-centres/appointments",
    )
    return appt


def assign_technician_to_claim(claim, technician, actor, notes=""):
    if claim.company_id and technician.company_id != claim.company_id:
        raise ValueError("Technician belongs to a different company.")
    claim.service_centre_id = technician.service_centre_id
    claim.assigned_technician_id = technician.id
    if claim.status == "APPROVED":
        claim.status = "SERVICE_ASSIGNED"
    claim.updated_at = utcnow()
    db.session.add(
        TechnicianAssignment(
            claim_id=claim.id,
            service_centre_id=technician.service_centre_id,
            technician_id=technician.id,
            assigned_by_id=actor.id,
            notes=notes,
        )
    )
    db.session.add(
        ClaimHistory(
            claim_id=claim.id,
            actor_id=actor.id,
            from_status=claim.status,
            to_status="SERVICE_ASSIGNED",
            action="technician_assigned",
            remarks=f"Assigned technician {technician.user.name}. {notes}".strip(),
        )
    )
    db.session.commit()
    notify_user(
        technician.user_id,
        "service.assigned",
        context={
            "claim_number": claim.ref,
            "product": claim.item.title,
            "service_centre": technician.service_centre.name,
        },
        company_id=claim.company_id,
        link_url=f"/claims/{claim.id}",
    )
    return claim


def update_repair_progress(technician, actor, item, status, diagnosis="", repair_performed="",
                           parts_replaced="", repair_cost=0.0, remarks="", photo_paths=None,
                           claim=None, appointment=None):
    """Create or update a RepairRecord and synchronize ServiceHistory & Claim status."""
    if status not in ("in_progress", "waiting_for_parts", "completed"):
        raise ValueError("Invalid repair status.")

    rec = None
    if claim:
        rec = RepairRecord.query.filter_by(claim_id=claim.id, technician_id=technician.id).first()
    if not rec and appointment:
        rec = RepairRecord.query.filter_by(appointment_id=appointment.id, technician_id=technician.id).first()

    if not rec:
        rec = RepairRecord(
            claim_id=claim.id if claim else None,
            appointment_id=appointment.id if appointment else None,
            item_id=item.id,
            company_id=technician.company_id,
            service_centre_id=technician.service_centre_id,
            technician_id=technician.id,
        )
        db.session.add(rec)

    if diagnosis:
        rec.diagnosis = diagnosis
    if repair_performed:
        rec.repair_performed = repair_performed
    if parts_replaced:
        rec.parts_replaced = parts_replaced
    if repair_cost is not None:
        rec.repair_cost = float(repair_cost or 0.0)
    if remarks:
        rec.remarks = remarks
    if photo_paths:
        existing = rec.photos
        rec.photos_json = json.dumps(existing + list(photo_paths))

    rec.status = status
    if status == "completed":
        rec.completed_at = utcnow()
    db.session.flush()

    if claim:
        old_s = claim.status
        target_s = {"in_progress": "REPAIR_IN_PROGRESS", "waiting_for_parts": "WAITING_FOR_PARTS",
                    "completed": "REPAIR_COMPLETED"}[status]
        claim.status = target_s
        claim.updated_at = utcnow()
        db.session.add(
            ClaimHistory(
                claim_id=claim.id,
                actor_id=actor.id,
                from_status=old_s,
                to_status=target_s,
                action=f"repair_{status}",
                remarks=remarks or repair_performed or diagnosis,
            )
        )

    if appointment:
        appointment.status = "completed" if status == "completed" else "in_progress"
        appointment.updated_at = utcnow()

    if status == "completed":
        sh = ServiceHistory.query.filter_by(repair_record_id=rec.id).first()
        if not sh:
            sh = ServiceHistory(
                item_id=item.id,
                company_id=technician.company_id,
                claim_id=claim.id if claim else None,
                repair_record_id=rec.id,
                service_centre_id=technician.service_centre_id,
                technician_id=technician.id,
                service_date=date.today(),
                reported_issue=claim.issue if claim else (appointment.problem_description if appointment else ""),
            )
            db.session.add(sh)
        sh.diagnosis = rec.diagnosis
        sh.repair_performed = rec.repair_performed
        sh.parts_replaced = rec.parts_replaced
        sh.repair_cost = rec.repair_cost
        sh.photos_json = rec.photos_json
        sh.completion_date = date.today()

    db.session.commit()

    audit("repair_updated", f"Item #{item.id} repair -> {status}", actor.id, technician.company_id, "repair_record", rec.id)
    notify_user(
        item.user_id,
        "repair.completed" if status == "completed" else "repair.updated",
        context={
            "product": item.title,
            "claim_number": claim.ref if claim else f"REP-{rec.id}",
            "status": status,
            "remarks": remarks or repair_performed,
        },
        company_id=technician.company_id,
        link_url=f"/items/{item.id}",
    )
    return rec


def submit_feedback(service_history, user, rating, feedback_text=""):
    if service_history.item.user_id != user.id:
        raise PermissionError("Only the product owner can submit feedback.")
    r = int(rating)
    if r < 1 or r > 5:
        raise ValueError("Rating must be between 1 and 5.")
    service_history.customer_rating = r
    service_history.customer_feedback = (feedback_text or "").strip()
    db.session.commit()
    return service_history
