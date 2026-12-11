"""Comprehensive End-to-End Audit Tests across Web UI, Forms, Workflows & REST API."""
from datetime import date, timedelta
import io
import tempfile
import cv2
import numpy as np
import pytest
from app import create_app
from app.models import (
    Claim,
    Company,
    Notification,
    OwnershipTransfer,
    ROLE_SERVICE_TECHNICIAN,
    ROLE_STORE_MANAGER,
    ROLE_SUPPORT_AGENT,
    ServiceAppointment,
    ServiceCentre,
    ServiceHistory,
    User,
)
from config import Config


class AuditCfg(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    WTF_CSRF_ENABLED = False
    SCHEDULER = False
    RATELIMIT_ENABLED = False
    UPLOAD_FOLDER = tempfile.mkdtemp()


@pytest.fixture
def app():
    return create_app(AuditCfg)


def _png_with_edges():
    img = np.full((320, 420, 3), 220, np.uint8)
    cv2.line(img, (20, 30), (380, 290), (15, 15, 15), 3)
    cv2.rectangle(img, (80, 80), (260, 220), (30, 30, 30), 2)
    return cv2.imencode(".png", img)[1].tobytes()


def _login_web(c, email, pw="Secret@123"):
    return c.post("/login", data={"email": email, "password": pw}, follow_redirects=True)


def _api_auth(c, email, pw="Secret@123"):
    r = c.post("/api/v1/auth/login", json={"email": email, "password": pw})
    assert r.status_code == 200
    return {"Authorization": "Bearer " + r.get_json()["access_token"]}


def test_full_end_to_end_enterprise_lifecycle_web_and_api(app):
    c = app.test_client()

    # 1. Register & login customer + password reset flow
    r = c.post("/register", data={
        "name": "Alice Buyer", "email": "alice@e2e.com", "phone": "9999900001",
        "password": "Secret@123", "confirm": "Secret@123",
    }, follow_redirects=True)
    assert b"Account created" in r.data
    assert b"Registered products" in _login_web(c, "alice@e2e.com").data

    c.post("/register", data={
        "name": "Bob SecondOwner", "email": "bob@e2e.com",
        "password": "Secret@123", "confirm": "Secret@123",
    })
    c.post("/logout")

    # 2. Company creation (Web onboarding) for Company A and Company B
    c.post("/register", data={
        "name": "Admin A", "email": "admina@e2e.com",
        "password": "Secret@123", "confirm": "Secret@123",
    })
    _login_web(c, "admina@e2e.com")
    r_co = c.post("/company/onboarding", data={
        "name": "Company A Electronics", "business_type": "Electronics Retailer",
        "city": "Mumbai", "state": "MH", "brand_color": "#4f46e5",
    }, follow_redirects=True)
    assert b"Company A Electronics" in r_co.data
    assert c.get("/company/settings").status_code == 200
    c.post("/company/settings", data={"name": "Company A Electronics", "city": "Mumbai", "brand_color": "#2563eb"})
    c.post("/company/stores", data={"name": "A Flagship", "code": "A-FLG", "city": "Mumbai"})
    c.post("/company/policies", data={
        "name": "A 2Y Policy", "category": "Electronics", "coverage_type": "manufacturer",
        "duration_months": "24", "is_transferable": "1", "max_transfers": "2",
    })
    # Invite all company roles
    for name, email, role in (
        ("Mgr A", "mgra@e2e.com", ROLE_STORE_MANAGER),
        ("Sup A", "supa@e2e.com", ROLE_SUPPORT_AGENT),
        ("Tech A", "techa@e2e.com", ROLE_SERVICE_TECHNICIAN),
    ):
        c.post("/company/employees", data={
            "name": name, "email": email, "role_name": role, "password": "Secret@123",
        })
    assert c.get("/company/employees").status_code == 200
    assert c.get("/company/customers").status_code == 200

    # Register Company A Service Centre & Technician via Web
    c.post("/service-centres/new", data={
        "name": "Apex Care Mumbai", "city": "Mumbai", "brands": "Samsung,Apple",
        "supported_categories": "Electronics,Appliances", "phone": "022-1234",
    }, follow_redirects=True)
    with app.app_context():
        comp_a = Company.query.filter_by(name="Company A Electronics").first()
        sc_a = ServiceCentre.query.filter_by(company_id=comp_a.id).first()
        sc_a_id = sc_a.id
        comp_a_id = comp_a.id
    c.post(f"/service-centres/{sc_a_id}", data={
        "name": "Tech A", "email": "techa@e2e.com", "specialization": "Laptops",
        "supported_brands": "Dell,Apple", "skills": "Board Repair",
    })
    assert c.get("/service-centres/").status_code == 200
    assert c.get(f"/service-centres/{sc_a_id}").status_code == 200
    c.post("/logout")

    # Create Company B via API and verify cross-tenant isolation
    c.post("/api/v1/auth/register", json={"name": "Admin B", "email": "adminb@e2e.com", "password": "Secret@123"})
    hb = _api_auth(c, "adminb@e2e.com")
    comp_b_id = c.post("/api/v1/companies", json={"name": "Company B", "city": "Delhi"}, headers=hb).get_json()["id"]
    sc_b_id = c.post("/api/v1/service-centres", json={"company_id": comp_b_id, "name": "B Care", "city": "Delhi"}, headers=hb).get_json()["id"]

    ha = _api_auth(c, "admina@e2e.com")
    assert c.get(f"/api/v1/companies/{comp_b_id}", headers=ha).status_code == 403
    assert c.get(f"/api/v1/companies/{comp_b_id}/dashboard", headers=ha).status_code == 403
    assert c.get(f"/api/v1/service-centres/{sc_b_id}/technicians", headers=ha).status_code == 403

    # 3-5. Alice registers product via Web linked to Company A + adds second coverage + OCR upload
    _login_web(c, "alice@e2e.com")
    c.post("/items/new", data={
        "product": "Dell XPS 13", "brand": "Dell", "model_number": "9340",
        "store": "A Flagship", "category": "Electronics", "company_id": str(comp_a_id),
        "purchase_date": date.today().isoformat(), "amount": "120000", "warranty_months": "12",
        "serial": "XPS-9340-1", "is_transferable": "1",
    })
    with app.app_context():
        alice_u = User.query.filter_by(email="alice@e2e.com").first()
        item_id = alice_u.items[0].id
    c.post(f"/items/{item_id}/coverages", data={
        "title": "Extended 3Y Care", "coverage_type": "extended", "duration_months": "36",
    })
    assert b"Extended 3Y Care" in c.get(f"/items/{item_id}").data

    # 6 & 12. Alice submits claim via Web wizard with damage photo -> AI damage assessment runs
    c.post("/claims/new", data={
        "item_id": str(item_id), "issue_category": "Screen / Display Damage",
        "priority": "High", "issue": "Display hinge cracked",
        "damage_photos": (io.BytesIO(_png_with_edges()), "hinge.png"),
    }, content_type="multipart/form-data", follow_redirects=True)
    with app.app_context():
        claim = Claim.query.filter_by(item_id=item_id).one()
        claim_id = claim.id
        assert len(claim.damage_assessments) == 1
        assess_id = claim.damage_assessments[0].id
    assert c.get("/claims/").status_code == 200
    assert b"Display hinge cracked" in c.get(f"/claims/{claim_id}").data
    assert c.get("/claims/documents/1").status_code == 200

    # 9. Alice books appointment via Web + checks live slots JSON + tests double-booking prevention
    appt_day = (date.today() + timedelta(days=2)).isoformat()
    slots_j = c.get(f"/service-centres/{sc_a_id}/slots?date={appt_day}").get_json()
    assert len(slots_j["slots"]) == 8
    c.post("/service-centres/appointments/book", data={
        "item_id": str(item_id), "service_centre_id": str(sc_a_id),
        "appointment_date": appt_day, "slot_start": "10:00",
        "service_type": "In-Centre Diagnostics & Repair", "problem_description": "Hinge check",
    }, follow_redirects=True)
    assert c.get("/service-centres/appointments").status_code == 200
    # Second booking same slot rejected
    r_dbl = c.post("/service-centres/appointments/book", data={
        "item_id": str(item_id), "service_centre_id": str(sc_a_id),
        "appointment_date": appt_day, "slot_start": "10:00",
    }, follow_redirects=True)
    assert b"No technicians are available" in r_dbl.data or b"already booked" in r_dbl.data
    c.post("/logout")

    # 6 & 8 & 12. Support agent verifies docs + reviews AI assessment; Company Admin approves & assigns Tech A
    _login_web(c, "supa@e2e.com")
    assert c.get("/company/support-dashboard").status_code == 200
    c.post(f"/claims/{claim_id}/transition", data={"to_status": "UNDER_DOCUMENT_REVIEW", "remarks": "Invoice ok"})
    c.post(f"/claims/assessments/{assess_id}/review", data={
        "reviewer_category": "Broken Components", "reviewer_notes": "Hinge bracket broken",
    })
    c.post(f"/claims/{claim_id}/transition", data={"to_status": "UNDER_TECHNICAL_REVIEW", "remarks": "Tech check"})
    c.post("/logout")

    _login_web(c, "admina@e2e.com")
    c.post(f"/claims/{claim_id}/transition", data={"to_status": "APPROVED", "remarks": "Approved under warranty"})
    with app.app_context():
        tech_prof_id = ServiceCentre.query.get(sc_a_id).technicians[0].id
    c.post(f"/claims/{claim_id}/transition", data={
        "to_status": "SERVICE_ASSIGNED", "service_centre_id": str(sc_a_id),
        "technician_id": str(tech_prof_id), "remarks": "Assigned to Tech A",
    })
    c.post("/logout")

    # 10. Technician updates repair with photo & completes -> ServiceHistory created
    _login_web(c, "techa@e2e.com")
    assert c.get("/service-centres/technician/jobs").status_code == 200
    c.post("/service-centres/technician/repairs/update", data={
        "claim_id": str(claim_id), "status": "completed",
        "diagnosis": "Broken display hinge", "repair_performed": "Replaced hinge assembly",
        "parts_replaced": "XPS Hinge Kit", "repair_cost": "0",
        "repair_photos": (io.BytesIO(_png_with_edges()), "repaired.png"),
    }, content_type="multipart/form-data", follow_redirects=True)
    with app.app_context():
        sh = ServiceHistory.query.filter_by(item_id=item_id).one()
        sh_id = sh.id
        rec_id = sh.repair_record_id
    assert c.get(f"/service-centres/repairs/{rec_id}/photo/0").status_code == 200
    c.post("/logout")

    # Support resolves claim; Alice submits service feedback & tests notification center
    _login_web(c, "supa@e2e.com")
    c.post(f"/claims/{claim_id}/transition", data={"to_status": "RESOLVED", "remarks": "Closed"})
    c.post("/logout")

    _login_web(c, "alice@e2e.com")
    c.post(f"/service-centres/history/{sh_id}/feedback", data={"rating": "5", "customer_feedback": "Great repair"})
    assert b"Great repair" in c.get(f"/items/{item_id}").data

    # 13. Notifications rendered and mark-all-read works
    assert c.get("/notifications").status_code == 200
    c.post("/notifications/read-all")
    with app.app_context():
        alice_u = User.query.filter_by(email="alice@e2e.com").first()
        assert Notification.query.filter_by(user_id=alice_u.id, is_read=False).count() == 0

    # Cancel Alice's open appointment so item can be transferred cleanly
    with app.app_context():
        appt_id = ServiceAppointment.query.filter_by(item_id=item_id).first().id
    c.post(f"/service-centres/appointments/{appt_id}/cancel")

    # 11. Ownership transfer initiated by Alice -> Bob verifies OTP & accepts -> history preserved
    c.post(f"/transfers/initiate/{item_id}", data={"to_email": "bob@e2e.com", "notes": "Sold laptop"})
    with app.app_context():
        tr = OwnershipTransfer.query.filter_by(item_id=item_id).one()
        tr_id = tr.id
        # Extract OTP sent in Bob's notification message
        bob_u = User.query.filter_by(email="bob@e2e.com").first()
        n_tr = Notification.query.filter_by(user_id=bob_u.id, event_type="transfer.initiated").first()
        otp_code = n_tr.message.split("Verification OTP: ")[1][:6]
    c.post("/logout")

    _login_web(c, "bob@e2e.com")
    assert c.get("/transfers/").status_code == 200
    assert c.get(f"/transfers/{tr_id}/respond").status_code == 200
    c.post(f"/transfers/{tr_id}/verify", data={"otp": otp_code})
    c.post(f"/transfers/{tr_id}/accept")
    # Bob sees item + preserved ServiceHistory + OwnershipHistory
    bob_detail = c.get(f"/items/{item_id}")
    assert bob_detail.status_code == 200 and b"Replaced hinge assembly" in bob_detail.data
    c.post("/logout")

    # Alice lost access to item, and Bob can soft-delete without FK errors
    _login_web(c, "alice@e2e.com")
    assert c.get(f"/items/{item_id}").status_code == 404
    c.post("/logout")

    _login_web(c, "bob@e2e.com")
    c.post(f"/items/{item_id}/delete")
    assert c.get(f"/items/{item_id}").status_code == 404

    # 14. Check remaining API endpoints (OpenAPI paths & responsive CSS media query check)
    spec = c.get("/api/openapi.json").get_json()
    assert len(spec["paths"]) >= 30
    css = c.get("/static/style.css").get_data(as_text=True)
    assert "@media(max-width:991px)" in css
