import io, tempfile
from datetime import date
import pytest
from app import create_app
from app.models import AuditLog
from config import Config


class Cfg(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    WTF_CSRF_ENABLED = False
    SCHEDULER = False
    RATELIMIT_ENABLED = False
    UPLOAD_FOLDER = tempfile.mkdtemp()


@pytest.fixture
def app():
    return create_app(Cfg)


@pytest.fixture
def c(app):
    return app.test_client()


def token(c, email="api@test.com"):
    c.post("/api/v1/auth/register", json={"name": "Api", "email": email, "password": "secret1"})
    r = c.post("/api/v1/auth/login", json={"email": email, "password": "secret1"})
    return {"Authorization": "Bearer " + r.get_json()["access_token"]}


def test_health(c):
    assert c.get("/health").get_json() == {"status": "ok", "database": True}


def test_security_headers_and_request_id(c):
    r = c.get("/login")
    assert r.headers["X-Content-Type-Options"] == "nosniff" and "Content-Security-Policy" in r.headers
    assert r.headers["X-Request-ID"]


def test_api_requires_token(c):
    assert c.get("/api/v1/items").status_code == 401
    assert c.get("/api/v1/items", headers={"Authorization": "Bearer junk"}).status_code == 401


def test_register_validation_and_duplicate(c):
    assert c.post("/api/v1/auth/register", json={"name": "A", "email": "bad", "password": "secret1"}).status_code == 422
    assert c.post("/api/v1/auth/register", json={"name": "A", "email": "d@t.com", "password": "secret1"}).status_code == 201
    assert c.post("/api/v1/auth/register", json={"name": "A", "email": "d@t.com", "password": "secret1"}).status_code == 409


def test_item_crud_flow(c):
    h = token(c)
    r = c.post("/api/v1/items", json={"product": "Laptop", "purchase_date": date.today().isoformat(),
                                      "warranty_months": 12, "amount": 800, "category": "Electronics"}, headers=h)
    assert r.status_code == 201 and r.get_json()["status"] == "Active"
    iid = r.get_json()["id"]
    assert c.put(f"/api/v1/items/{iid}", json={"brand": "HP"}, headers=h).get_json()["brand"] == "HP"
    assert c.post(f"/api/v1/items/{iid}/claims", json={"issue": "Screen flicker"}, headers=h).status_code == 201
    assert len(c.get(f"/api/v1/items/{iid}", headers=h).get_json()["claims"]) == 1
    assert c.delete(f"/api/v1/items/{iid}", headers=h).status_code == 204
    assert c.get(f"/api/v1/items/{iid}", headers=h).status_code == 404


def test_invalid_item_rejected(c):
    h = token(c)
    assert c.post("/api/v1/items", json={"product": "X", "purchase_date": "not-a-date"}, headers=h).status_code == 422
    assert c.post("/api/v1/items", json={"warranty_months": 12}, headers=h).status_code == 422


def test_search_filter_pagination_stats(c):
    h = token(c)
    for n, cat in (("Fridge", "Appliances"), ("Phone", "Electronics"), ("Oven", "Appliances")):
        c.post("/api/v1/items", json={"product": n, "category": cat, "amount": 100, "warranty_months": 12}, headers=h)
    assert c.get("/api/v1/items?q=fri", headers=h).get_json()["total"] == 1
    assert c.get("/api/v1/items?category=Appliances", headers=h).get_json()["total"] == 2
    assert len(c.get("/api/v1/items?per_page=2", headers=h).get_json()["items"]) == 2
    s = c.get("/api/v1/stats", headers=h).get_json()
    assert s["total"] == 3 and s["spend_by_category"]["Appliances"] == 200


def test_tenant_isolation(c):
    h1, h2 = token(c, "one@t.com"), token(c, "two@t.com")
    iid = c.post("/api/v1/items", json={"product": "TV", "warranty_months": 12}, headers=h1).get_json()["id"]
    assert c.get(f"/api/v1/items/{iid}", headers=h2).status_code == 404
    assert c.delete(f"/api/v1/items/{iid}", headers=h2).status_code == 404
    assert c.get("/api/v1/items", headers=h2).get_json()["total"] == 0


def test_upload_rejects_bad_type(c):
    h = token(c)
    r = c.post("/api/v1/items/upload", data={"file": (io.BytesIO(b"x"), "a.exe")}, headers=h,
               content_type="multipart/form-data")
    assert r.status_code == 422


def test_account_lockout(c, app):
    c.post("/api/v1/auth/register", json={"name": "L", "email": "lock@t.com", "password": "secret1"})
    for _ in range(5):
        assert c.post("/api/v1/auth/login", json={"email": "lock@t.com", "password": "bad"}).status_code == 401
    assert c.post("/api/v1/auth/login", json={"email": "lock@t.com", "password": "secret1"}).status_code == 423
    with app.app_context():
        assert AuditLog.query.filter_by(action="account_locked").count() == 1


def test_audit_trail_written(c, app):
    token(c)
    with app.app_context():
        actions = {a.action for a in AuditLog.query.all()}
        assert {"register", "login_api"} <= actions


def test_api_json_404_and_docs(c):
    assert c.get("/api/v1/nope").get_json()["error"]
    spec = c.get("/api/openapi.json").get_json()
    assert spec["openapi"].startswith("3.") and "/items" in spec["paths"]
    assert b"swagger" in c.get("/api/docs").data.lower()


def test_rate_limit_enforced(app):
    class Limited(Cfg):
        RATELIMIT_ENABLED = True
    cl = create_app(Limited).test_client()
    codes = [cl.post("/api/v1/auth/login", json={"email": "x@x.com", "password": "y"}).status_code for _ in range(12)]
    assert 429 in codes


def test_admin_sees_audit_log(c, app):
    token(c)
    c.post("/login", data={"email": "admin@vault.com", "password": "Admin@123"})
    assert b"Audit log" in c.get("/admin/").data
