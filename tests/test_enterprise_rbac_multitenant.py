import tempfile
import pytest
from app import create_app, db
from app.models import (
    Claim,
    Company,
    CompanyMembership,
    Item,
    ROLE_COMPANY_ADMIN,
    ROLE_CUSTOMER,
    ROLE_SERVICE_TECHNICIAN,
    ROLE_STORE_MANAGER,
    ROLE_SUPPORT_AGENT,
    ServiceCentre,
    Store,
    TechnicianProfile,
    User,
)
from config import Config


class EnterpriseCfg(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    WTF_CSRF_ENABLED = False
    SCHEDULER = False
    RATELIMIT_ENABLED = False
    UPLOAD_FOLDER = tempfile.mkdtemp()


@pytest.fixture
def app():
    return create_app(EnterpriseCfg)


@pytest.fixture
def env_data(app):
    with app.app_context():
        comp_a = Company(name="Company A", slug="comp-a", business_type="Electronics Retailer")
        comp_b = Company(name="Company B", slug="comp-b", business_type="Electronics Distributor")
        db.session.add_all([comp_a, comp_b])
        db.session.flush()

        u_a_admin = User(name="A Admin", email="a_admin@t.com", role=ROLE_COMPANY_ADMIN, active_company_id=comp_a.id)
        u_a_admin.set_password("secret1")
        u_b_admin = User(name="B Admin", email="b_admin@t.com", role=ROLE_COMPANY_ADMIN, active_company_id=comp_b.id)
        u_b_admin.set_password("secret1")
        u_a_mgr = User(name="A Mgr", email="a_mgr@t.com", role=ROLE_STORE_MANAGER, active_company_id=comp_a.id)
        u_a_mgr.set_password("secret1")
        u_a_sup = User(name="A Support", email="a_sup@t.com", role=ROLE_SUPPORT_AGENT, active_company_id=comp_a.id)
        u_a_sup.set_password("secret1")
        u_a_tech = User(name="A Tech", email="a_tech@t.com", role=ROLE_SERVICE_TECHNICIAN, active_company_id=comp_a.id)
        u_a_tech.set_password("secret1")
        u_b_tech = User(name="B Tech", email="b_tech@t.com", role=ROLE_SERVICE_TECHNICIAN, active_company_id=comp_b.id)
        u_b_tech.set_password("secret1")
        u_cust = User(name="Cust", email="cust@t.com", role=ROLE_CUSTOMER)
        u_cust.set_password("secret1")
        db.session.add_all([u_a_admin, u_b_admin, u_a_mgr, u_a_sup, u_a_tech, u_b_tech, u_cust])
        db.session.flush()

        st_a = Store(company_id=comp_a.id, name="Store A1", code="A1", manager_user_id=u_a_mgr.id)
        st_b = Store(company_id=comp_b.id, name="Store B1", code="B1")
        db.session.add_all([st_a, st_b])
        db.session.flush()

        sc_a = ServiceCentre(company_id=comp_a.id, name="SC A", city="Mumbai")
        sc_b = ServiceCentre(company_id=comp_b.id, name="SC B", city="Delhi")
        db.session.add_all([sc_a, sc_b])
        db.session.flush()

        tp_a = TechnicianProfile(user_id=u_a_tech.id, company_id=comp_a.id, service_centre_id=sc_a.id)
        tp_b = TechnicianProfile(user_id=u_b_tech.id, company_id=comp_b.id, service_centre_id=sc_b.id)
        db.session.add_all([tp_a, tp_b])
        db.session.flush()

        db.session.add_all([
            CompanyMembership(user_id=u_a_admin.id, company_id=comp_a.id, role_name=ROLE_COMPANY_ADMIN),
            CompanyMembership(user_id=u_b_admin.id, company_id=comp_b.id, role_name=ROLE_COMPANY_ADMIN),
            CompanyMembership(user_id=u_a_mgr.id, company_id=comp_a.id, store_id=st_a.id, role_name=ROLE_STORE_MANAGER),
            CompanyMembership(user_id=u_a_sup.id, company_id=comp_a.id, role_name=ROLE_SUPPORT_AGENT),
            CompanyMembership(user_id=u_a_tech.id, company_id=comp_a.id, role_name=ROLE_SERVICE_TECHNICIAN),
            CompanyMembership(user_id=u_b_tech.id, company_id=comp_b.id, role_name=ROLE_SERVICE_TECHNICIAN),
        ])

        item_a = Item(user_id=u_cust.id, company_id=comp_a.id, store_id=st_a.id, product="A Laptop", warranty_months=12)
        item_b = Item(user_id=u_cust.id, company_id=comp_b.id, store_id=st_b.id, product="B Fridge", warranty_months=24)
        db.session.add_all([item_a, item_b])
        db.session.flush()

        claim_a = Claim(claim_number="CLM-A1", item_id=item_a.id, company_id=comp_a.id, user_id=u_cust.id,
                        issue="A Screen broken", status="SERVICE_ASSIGNED", service_centre_id=sc_a.id, assigned_technician_id=tp_a.id)
        claim_b = Claim(claim_number="CLM-B1", item_id=item_b.id, company_id=comp_b.id, user_id=u_cust.id,
                        issue="B Cooling fail", status="SERVICE_ASSIGNED", service_centre_id=sc_b.id, assigned_technician_id=tp_b.id)
        db.session.add_all([claim_a, claim_b])
        db.session.commit()

        return {
            "comp_a": comp_a.id, "comp_b": comp_b.id,
            "item_a": item_a.id, "item_b": item_b.id,
            "claim_a": claim_a.id, "claim_b": claim_b.id,
            "sc_a": sc_a.id, "sc_b": sc_b.id,
        }


def _api_headers(client, email):
    r = client.post("/api/v1/auth/login", json={"email": email, "password": "secret1"})
    return {"Authorization": "Bearer " + r.get_json()["access_token"]}


def test_multitenancy_web_and_api_isolation(app, env_data):
    c = app.test_client()
    # Login as Company A admin via API
    ha = _api_headers(c, "a_admin@t.com")
    # Company A cannot access Company B products
    assert c.get(f"/api/v1/products/{env_data['item_b']}", headers=ha).status_code == 404
    assert c.get(f"/api/v1/products?company_id={env_data['comp_b']}", headers=ha).status_code == 403
    # Company A cannot access Company B claims
    assert c.get(f"/api/v1/claims/{env_data['claim_b']}", headers=ha).status_code == 403
    assert c.get(f"/api/v1/claims?company_id={env_data['comp_b']}", headers=ha).status_code == 403
    # Company A cannot access Company B service centre records
    assert c.get(f"/api/v1/service-centres/{env_data['sc_b']}/technicians", headers=ha).status_code == 403
    assert c.get(f"/api/v1/service-centres?company_id={env_data['comp_b']}", headers=ha).status_code == 403
    # Cannot switch company context without membership
    assert c.post(f"/api/v1/companies/{env_data['comp_b']}/switch", headers=ha).status_code == 403

    # Web UI isolation
    c.post("/login", data={"email": "a_admin@t.com", "password": "secret1"})
    assert c.post(f"/company/switch/{env_data['comp_b']}").status_code == 403
    assert c.get(f"/claims/{env_data['claim_b']}").status_code == 403
    assert c.get(f"/service-centres/{env_data['sc_b']}").status_code == 404


def test_rbac_enforcement_across_all_roles(app, env_data):
    c = app.test_client()

    # Customer cannot access admin dashboard or company dashboard
    c.post("/login", data={"email": "cust@t.com", "password": "secret1"})
    assert c.get("/admin/").status_code == 403
    assert c.get("/company/dashboard").status_code in (302, 403)
    h_cust = _api_headers(c, "cust@t.com")
    assert c.get(f"/api/v1/companies/{env_data['comp_a']}/dashboard", headers=h_cust).status_code == 403
    c.post("/logout")

    # Technician cannot approve claims or access unrelated repair jobs
    h_tech_a = _api_headers(c, "a_tech@t.com")
    assert c.post(f"/api/v1/claims/{env_data['claim_a']}/approve", json={"remarks": "ok"}, headers=h_tech_a).status_code == 403
    assert c.get(f"/api/v1/claims/{env_data['claim_b']}", headers=h_tech_a).status_code == 403
    assert c.post("/api/v1/repairs", json={"claim_id": env_data["claim_b"], "status": "in_progress"}, headers=h_tech_a).status_code == 403

    # Support agent cannot assign themselves unauthorized roles (privilege escalation)
    h_sup = _api_headers(c, "a_sup@t.com")
    r_esc = c.post(f"/api/v1/companies/{env_data['comp_a']}/employees",
                   json={"email": "a_sup@t.com", "role": "COMPANY_ADMIN"}, headers=h_sup)
    assert r_esc.status_code == 403
    assert c.post(f"/api/v1/claims/{env_data['claim_a']}/approve", json={"remarks": "ok"}, headers=h_sup).status_code == 403

    # Company Admin cannot access Super Admin functions or assign SUPER_ADMIN
    h_a_admin = _api_headers(c, "a_admin@t.com")
    assert c.post(f"/api/v1/admin/companies/{env_data['comp_b']}/status", json={"status": "suspended"}, headers=h_a_admin).status_code == 403
    assert c.post(f"/api/v1/companies/{env_data['comp_a']}/employees",
                  json={"name": "Bad", "email": "x@t.com", "role": "SUPER_ADMIN"}, headers=h_a_admin).status_code == 403

    c.post("/login", data={"email": "a_admin@t.com", "password": "secret1"})
    assert c.get("/admin/").status_code == 403
    c.post("/logout")


def test_role_dashboards_render_and_company_suspension(app, env_data):
    c = app.test_client()
    for email, expected_url, marker in (
        ("admin@vault.com", "/admin/", b"Platform Users"),
        ("a_admin@t.com", "/company/dashboard", b"Company A"),
        ("a_mgr@t.com", "/company/store-dashboard", b"Store Operations"),
        ("a_sup@t.com", "/company/support-dashboard", b"Customer Support Queue"),
        ("a_tech@t.com", "/service-centres/technician/jobs", b"Service Technician Dashboard"),
        ("cust@t.com", "/dashboard", b"Registered products"),
    ):
        pw = "Admin@123" if email == "admin@vault.com" else "secret1"
        c.post("/login", data={"email": email, "password": pw})
        r = c.get(expected_url)
        assert r.status_code == 200 and marker in r.data
        c.post("/logout")

    # Super Admin suspends Company A -> Company A admin is blocked from tenant routes
    h_super = {"Authorization": "Bearer " + c.post("/api/v1/auth/login", json={"email": "admin@vault.com", "password": "Admin@123"}).get_json()["access_token"]}
    assert c.post(f"/api/v1/admin/companies/{env_data['comp_a']}/status", json={"status": "suspended"}, headers=h_super).status_code == 200
    h_a_admin = _api_headers(c, "a_admin@t.com")
    assert c.get(f"/api/v1/companies/{env_data['comp_a']}/dashboard", headers=h_a_admin).status_code == 403
