from datetime import date, timedelta
import io
import tempfile
import cv2
import numpy as np
import pytest
from app import create_app, db
from app.models import (
    Claim,
    Company,
    CompanyMembership,
    Item,
    ProductOwnershipHistory,
    ROLE_COMPANY_ADMIN,
    ROLE_CUSTOMER,
    ROLE_SERVICE_TECHNICIAN,
    ROLE_SUPPORT_AGENT,
    ServiceCentre,
    TechnicianProfile,
    User,
    WarrantyCoverage,
    WarrantyPolicy,
    utcnow,
)
from app.services.ownership import initiate_transfer
from config import Config


class WorkflowCfg(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    WTF_CSRF_ENABLED = False
    SCHEDULER = False
    RATELIMIT_ENABLED = False
    UPLOAD_FOLDER = tempfile.mkdtemp()


@pytest.fixture
def app():
    return create_app(WorkflowCfg)


@pytest.fixture
def setup_ctx(app):
    with app.app_context():
        comp = Company(name="Apex", slug="apex", business_type="Electronics Retailer")
        db.session.add(comp)
        db.session.flush()

        pol = WarrantyPolicy(company_id=comp.id, name="Standard", duration_months=12, is_transferable=True, max_transfers=2)
        db.session.add(pol)
        db.session.flush()

        admin_u = User(name="CoAdmin", email="coadmin@t.com", role=ROLE_COMPANY_ADMIN, active_company_id=comp.id)
        admin_u.set_password("secret1")
        sup_u = User(name="Sup", email="sup@t.com", role=ROLE_SUPPORT_AGENT, active_company_id=comp.id)
        sup_u.set_password("secret1")
        tech_u = User(name="Tech", email="tech@t.com", role=ROLE_SERVICE_TECHNICIAN, active_company_id=comp.id)
        tech_u.set_password("secret1")
        cust1 = User(name="Alice", email="alice@t.com", role=ROLE_CUSTOMER)
        cust1.set_password("secret1")
        cust2 = User(name="Bob", email="bob@t.com", role=ROLE_CUSTOMER)
        cust2.set_password("secret1")
        db.session.add_all([admin_u, sup_u, tech_u, cust1, cust2])
        db.session.flush()

        sc = ServiceCentre(company_id=comp.id, name="Apex Care", city="Mumbai", status="active")
        db.session.add(sc)
        db.session.flush()
        tp = TechnicianProfile(user_id=tech_u.id, company_id=comp.id, service_centre_id=sc.id)
        db.session.add(tp)
        db.session.flush()

        db.session.add_all([
            CompanyMembership(user_id=admin_u.id, company_id=comp.id, role_name=ROLE_COMPANY_ADMIN),
            CompanyMembership(user_id=sup_u.id, company_id=comp.id, role_name=ROLE_SUPPORT_AGENT),
            CompanyMembership(user_id=tech_u.id, company_id=comp.id, role_name=ROLE_SERVICE_TECHNICIAN),
        ])

        active_item = Item(
            user_id=cust1.id, company_id=comp.id, warranty_policy_id=pol.id,
            product="Pro Laptop", brand="Dell", purchase_date=date.today() - timedelta(days=30),
            warranty_months=24, serial="SER-123", is_transferable=True,
        )
        expired_item = Item(
            user_id=cust1.id, company_id=comp.id, product="Old Blender",
            purchase_date=date(2020, 1, 1), warranty_months=12, is_transferable=True,
        )
        db.session.add_all([active_item, expired_item])
        db.session.flush()
        db.session.add(WarrantyCoverage(
            item_id=active_item.id, coverage_type="manufacturer", title="2Y Complete",
            start_date=active_item.purchase_date, duration_months=24, is_transferable=True,
        ))
        db.session.commit()
        return {
            "comp_id": comp.id, "sc_id": sc.id, "tech_id": tp.id,
            "active_item_id": active_item.id, "expired_item_id": expired_item.id,
            "cust1_id": cust1.id, "cust2_id": cust2.id,
        }


def _hdr(client, email):
    r = client.post("/api/v1/auth/login", json={"email": email, "password": "secret1"})
    return {"Authorization": "Bearer " + r.get_json()["access_token"]}


def _good_damage_png():
    img = np.full((320, 420, 3), 210, np.uint8)
    cv2.line(img, (40, 40), (360, 270), (20, 20, 20), 3)
    cv2.line(img, (180, 30), (260, 290), (30, 30, 30), 2)
    cv2.rectangle(img, (90, 90), (220, 200), (40, 40, 40), 2)
    return cv2.imencode(".png", img)[1].tobytes()


def test_claim_workflow_transitions_approval_rejection_and_history(app, setup_ctx):
    c = app.test_client()
    h_cust = _hdr(c, "alice@t.com")
    h_sup = _hdr(c, "sup@t.com")
    h_admin = _hdr(c, "coadmin@t.com")
    h_tech = _hdr(c, "tech@t.com")

    # 1. Valid claim submission
    r = c.post("/api/v1/claims", json={"item_id": setup_ctx["active_item_id"], "issue": "Battery issue", "priority": "High"}, headers=h_cust)
    assert r.status_code == 201
    cid = r.get_json()["id"]
    assert r.get_json()["status"] == "SUBMITTED" and r.get_json()["warranty_valid_at_submission"] is True

    # 2. Expired warranty claim is still accepted for human review, flagged invalid
    r_exp = c.post("/api/v1/claims", json={"item_id": setup_ctx["expired_item_id"], "issue": "Motor dead"}, headers=h_cust)
    assert r_exp.status_code == 201 and r_exp.get_json()["warranty_valid_at_submission"] is False
    exp_cid = r_exp.get_json()["id"]

    # 3. Invalid status transition rejected (cannot jump SUBMITTED -> APPROVED)
    assert c.post(f"/api/v1/claims/{cid}/approve", json={"remarks": "skip"}, headers=h_admin).status_code == 422

    # 4. Unauthorized claim updates rejected (customer cannot move to UNDER_DOCUMENT_REVIEW)
    assert c.post(f"/api/v1/claims/{cid}/verify-documents", json={}, headers=h_cust).status_code == 403

    # 5. Document & Technical review -> Approve -> Assign Service Centre -> Repair -> Resolve
    assert c.post(f"/api/v1/claims/{cid}/verify-documents", json={"to_status": "UNDER_DOCUMENT_REVIEW"}, headers=h_sup).status_code == 200
    assert c.post(f"/api/v1/claims/{cid}/verify-documents", json={"to_status": "UNDER_TECHNICAL_REVIEW"}, headers=h_sup).status_code == 200
    assert c.post(f"/api/v1/claims/{cid}/approve", json={"remarks": "Verified"}, headers=h_admin).status_code == 200
    assert c.post(f"/api/v1/claims/{cid}/assign", json={"service_centre_id": setup_ctx["sc_id"], "technician_id": setup_ctx["tech_id"]}, headers=h_sup).status_code == 200

    # Technician updates repair -> completed
    assert c.post("/api/v1/repairs", json={"claim_id": cid, "status": "completed", "diagnosis": "Faulty cell", "repair_performed": "Battery replaced"}, headers=h_tech).status_code == 200
    assert c.post(f"/api/v1/claims/{cid}/status", json={"status": "RESOLVED", "remarks": "Done"}, headers=h_sup).status_code == 200

    # Verify immutable ClaimHistory
    hist = c.get(f"/api/v1/claims/{cid}/history", headers=h_cust).get_json()["history"]
    assert len(hist) >= 6 and hist[-1]["to_status"] == "RESOLVED"

    # 6. Rejection requires mandatory reason
    c.post(f"/api/v1/claims/{exp_cid}/verify-documents", json={"to_status": "UNDER_DOCUMENT_REVIEW"}, headers=h_sup)
    assert c.post(f"/api/v1/claims/{exp_cid}/reject", json={"rejection_reason": ""}, headers=h_admin).status_code == 422
    rej = c.post(f"/api/v1/claims/{exp_cid}/reject", json={"rejection_reason": "Warranty expired in 2021"}, headers=h_admin)
    assert rej.status_code == 200 and rej.get_json()["status"] == "REJECTED"


def test_ownership_transfer_security_and_warranty_preservation(app, setup_ctx):
    c = app.test_client()
    h_alice = _hdr(c, "alice@t.com")
    h_bob = _hdr(c, "bob@t.com")
    iid = setup_ctx["active_item_id"]

    with app.app_context():
        item = db.session.get(Item, iid)
        alice = db.session.get(User, setup_ctx["cust1_id"])
        orig_purchase = item.purchase_date
        orig_months = item.warranty_months
        tr, raw_token, raw_otp = initiate_transfer(item, alice, "bob@t.com", notes="Selling laptop")
        tid = tr.id

    # Duplicate conflicting transfer prevented
    r_dup = c.post("/api/v1/transfers", json={"item_id": iid, "to_email": "bob@t.com"}, headers=h_alice)
    assert r_dup.status_code == 422

    # Invalid OTP rejected
    assert c.post(f"/api/v1/transfers/{tid}/verify", json={"otp": "000000"}, headers=h_bob).status_code == 422

    # Valid OTP verifies, then accept transfers ownership
    assert c.post(f"/api/v1/transfers/{tid}/verify", json={"otp": raw_otp}, headers=h_bob).status_code == 200
    assert c.post(f"/api/v1/transfers/{tid}/accept", headers=h_bob).status_code == 200

    # Reused token/OTP rejected
    assert c.post(f"/api/v1/transfers/{tid}/verify", json={"token": raw_token}, headers=h_bob).status_code == 422

    # Original owner Alice loses private product access; Bob keeps original purchase_date & warranty_months & history
    assert c.get(f"/api/v1/products/{iid}", headers=h_alice).status_code == 404
    bob_item = c.get(f"/api/v1/products/{iid}", headers=h_bob).get_json()
    assert bob_item["purchase_date"] == orig_purchase.isoformat() and bob_item["warranty_months"] == orig_months
    with app.app_context():
        assert ProductOwnershipHistory.query.filter_by(item_id=iid).count() == 1

    # Bob initiates transfer back -> rejects -> expired token check
    with app.app_context():
        item = db.session.get(Item, iid)
        bob = db.session.get(User, setup_ctx["cust2_id"])
        tr2, _, otp2 = initiate_transfer(item, bob, "alice@t.com")
        tid2 = tr2.id
    assert c.post(f"/api/v1/transfers/{tid2}/reject", json={"reason": "No longer needed"}, headers=h_alice).status_code == 200

    with app.app_context():
        item = db.session.get(Item, iid)
        bob = db.session.get(User, setup_ctx["cust2_id"])
        tr3, tok3, _ = initiate_transfer(item, bob, "alice@t.com")
        tr3.expires_at = utcnow() - timedelta(minutes=5)
        db.session.commit()
        tid3 = tr3.id
    assert c.post(f"/api/v1/transfers/{tid3}/verify", json={"token": tok3}, headers=h_alice).status_code == 422


def test_service_centre_double_booking_and_history(app, setup_ctx):
    c = app.test_client()
    h_alice = _hdr(c, "alice@t.com")
    appt_day = (date.today() + timedelta(days=3)).isoformat()

    # Book first appointment
    r1 = c.post("/api/v1/appointments", json={
        "service_centre_id": setup_ctx["sc_id"], "item_id": setup_ctx["active_item_id"],
        "technician_id": setup_ctx["tech_id"], "appointment_date": appt_day, "slot_start": "10:00",
    }, headers=h_alice)
    assert r1.status_code == 201
    aid = r1.get_json()["id"]

    # Double-booking same technician + date + slot blocked with 409
    r2 = c.post("/api/v1/appointments", json={
        "service_centre_id": setup_ctx["sc_id"], "item_id": setup_ctx["active_item_id"],
        "technician_id": setup_ctx["tech_id"], "appointment_date": appt_day, "slot_start": "10:00",
    }, headers=h_alice)
    assert r2.status_code == 409

    # Cancel frees slot for re-booking
    assert c.post(f"/api/v1/appointments/{aid}/cancel", headers=h_alice).status_code == 200
    r3 = c.post("/api/v1/appointments", json={
        "service_centre_id": setup_ctx["sc_id"], "item_id": setup_ctx["active_item_id"],
        "technician_id": setup_ctx["tech_id"], "appointment_date": appt_day, "slot_start": "10:00",
    }, headers=h_alice)
    assert r3.status_code == 201


def test_ai_damage_assessment_and_human_review(app, setup_ctx):
    c = app.test_client()
    h_alice = _hdr(c, "alice@t.com")
    h_sup = _hdr(c, "sup@t.com")

    cid = c.post("/api/v1/claims", json={"item_id": setup_ctx["active_item_id"], "issue": "Cracked lid"}, headers=h_alice).get_json()["id"]

    # Unsupported file rejected
    r_bad = c.post(f"/api/v1/claims/{cid}/damage-assessment",
                   data={"file": (io.BytesIO(b"exe"), "bad.exe")}, headers=h_alice, content_type="multipart/form-data")
    assert r_bad.status_code == 422

    # Corrupted image rejected
    r_corrupt = c.post(f"/api/v1/claims/{cid}/damage-assessment",
                       data={"file": (io.BytesIO(b"not-image"), "corrupt.png")}, headers=h_alice, content_type="multipart/form-data")
    assert r_corrupt.status_code == 422

    # Too-small image fails quality check cleanly
    small_png = cv2.imencode(".png", np.full((30, 30, 3), 255, np.uint8))[1].tobytes()
    r_small = c.post(f"/api/v1/claims/{cid}/damage-assessment",
                     data={"file": (io.BytesIO(small_png), "tiny.png")}, headers=h_alice, content_type="multipart/form-data")
    assert r_small.status_code == 422 and r_small.get_json()["status"] == "failed"

    # Valid image runs OpenCV preprocessing & damage assessment
    r_ok = c.post(f"/api/v1/claims/{cid}/damage-assessment",
                  data={"file": (io.BytesIO(_good_damage_png()), "damage.png")}, headers=h_alice, content_type="multipart/form-data")
    assert r_ok.status_code == 201
    j = r_ok.get_json()
    assert j["status"] == "completed" and j["quality_passed"] is True and 0.0 <= j["confidence_score"] <= 1.0
    aid = j["id"]

    # Customer cannot override assessment
    assert c.post(f"/api/v1/damage-assessments/{aid}/review", json={"reviewer_category": "Scratches"}, headers=h_alice).status_code == 403

    # Support agent / reviewer submits human correction
    rev = c.post(f"/api/v1/damage-assessments/{aid}/review",
                 json={"reviewer_category": "Physical Dents", "reviewer_notes": "Confirmed dent on corner"}, headers=h_sup)
    assert rev.status_code == 200 and rev.get_json()["status"] == "reviewed" and rev.get_json()["reviewer_category"] == "Physical Dents"


def test_jwt_refresh_and_revocation_and_demo_seed(app):
    c = app.test_client()
    c.post("/api/v1/auth/register", json={"name": "J", "email": "jwt@t.com", "password": "secret1"})
    toks = c.post("/api/v1/auth/login", json={"email": "jwt@t.com", "password": "secret1"}).get_json()
    h = {"Authorization": "Bearer " + toks["access_token"]}

    # Refresh works
    r_ref = c.post("/api/v1/auth/refresh", json={"refresh_token": toks["refresh_token"]})
    assert r_ref.status_code == 200 and r_ref.get_json()["access_token"]

    # Logout revokes access & refresh token
    assert c.post("/api/v1/auth/logout", json={"refresh_token": toks["refresh_token"]}, headers=h).status_code == 200
    assert c.get("/api/v1/me", headers=h).status_code == 401
    assert c.post("/api/v1/auth/refresh", json={"refresh_token": toks["refresh_token"]}).status_code == 401

    # Enterprise demo seeding creates all 3 companies + customers + centres
    from app.services.demo import seed_demo
    with app.app_context():
        assert seed_demo() is True
        assert Company.query.count() == 3
        assert ServiceCentre.query.count() == 3
        assert Claim.query.count() >= 4
