import io, tempfile
from datetime import date
import cv2, numpy as np, pytest
from app import create_app, db
from app.models import Item, User, add_months
from config import Config


class TestConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    WTF_CSRF_ENABLED = False
    SCHEDULER = False
    RATELIMIT_ENABLED = False
    UPLOAD_FOLDER = tempfile.mkdtemp()


@pytest.fixture
def app():
    return create_app(TestConfig)


@pytest.fixture
def client(app):
    return app.test_client()


def register_login(c, email="a@test.com"):
    c.post("/register", data={"name": "A", "email": email, "password": "secret1", "confirm": "secret1"})
    return c.post("/login", data={"email": email, "password": "secret1"}, follow_redirects=True)


def png_bytes():
    img = np.full((300, 400, 3), 255, np.uint8)
    cv2.putText(img, "SHOP TOTAL 99.00", (10, 150), cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 0, 0), 2)
    return cv2.imencode(".png", img)[1].tobytes()


def test_add_months_edge_cases():
    assert add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert add_months(date(2026, 1, 10), 12) == date(2027, 1, 10)


def test_register_and_login(client):
    assert b"Upload" in register_login(client).data


def test_wrong_password_rejected(client):
    client.post("/register", data={"name": "A", "email": "b@test.com", "password": "secret1", "confirm": "secret1"})
    r = client.post("/login", data={"email": "b@test.com", "password": "nope"})
    assert b"Invalid email or password" in r.data


def test_manual_item_status(client, app):
    register_login(client)
    client.post("/items/new", data={"product": "Laptop", "purchase_date": date.today().isoformat(),
                                    "amount": "500", "warranty_months": "12", "category": "Electronics"})
    with app.app_context():
        it = Item.query.first()
        assert it.status == "Active" and it.days_left >= 364


def test_expired_and_soon(app):
    with app.app_context():
        assert Item(purchase_date=date(2020, 1, 1), warranty_months=12).status == "Expired"
        assert Item(purchase_date=date.today(), warranty_months=0).status == "Expiring Soon"
        assert Item().status == "Unknown"


def test_reject_bad_file_type(client):
    register_login(client)
    r = client.post("/upload", data={"file": (io.BytesIO(b"x"), "virus.exe")}, follow_redirects=True)
    assert b"Unsupported file" in r.data


def test_upload_image_creates_item(client, app):
    register_login(client)
    client.post("/upload", data={"file": (io.BytesIO(png_bytes()), "r.png")},
                content_type="multipart/form-data")
    with app.app_context():
        assert Item.query.count() == 1


def test_corrupted_image_rejected(client, app):
    register_login(client)
    r = client.post("/upload", data={"file": (io.BytesIO(b"not an image"), "r.jpg")},
                    content_type="multipart/form-data", follow_redirects=True)
    assert b"unreadable or corrupted" in r.data


def test_cannot_open_other_users_item(client, app):
    register_login(client, "u1@test.com")
    client.post("/items/new", data={"product": "TV", "warranty_months": "12"})
    client.post("/logout")
    register_login(client, "u2@test.com")
    assert client.get("/items/1").status_code == 404


def test_search_and_filter(client):
    register_login(client)
    client.post("/items/new", data={"product": "Samsung Fridge", "category": "Appliances", "warranty_months": "12"})
    client.post("/items/new", data={"product": "Sony Phone", "category": "Electronics", "warranty_months": "12"})
    r = client.get("/dashboard?q=fridge")
    assert b"Samsung Fridge" in r.data and b"Sony Phone" not in r.data


def test_admin_protected_and_works(client, app):
    register_login(client)
    assert client.get("/admin/").status_code == 403
    client.post("/logout")
    r = client.post("/login", data={"email": "admin@vault.com", "password": "Admin@123"}, follow_redirects=True)
    assert b"Administration" in r.data


def test_disabled_user_cannot_login(client, app):
    register_login(client, "d@test.com"); client.post("/logout")
    with app.app_context():
        User.query.filter_by(email="d@test.com").first().active = False; db.session.commit()
    r = client.post("/login", data={"email": "d@test.com", "password": "secret1"})
    assert b"disabled" in r.data


def test_reminder_job(app):
    from app.services.reminders import run_reminders
    with app.app_context():
        u = User(name="R", email="r@test.com"); u.set_password("secret1"); db.session.add(u); db.session.commit()
        db.session.add(Item(user_id=u.id, product="X", purchase_date=date.today(), warranty_months=0)); db.session.commit()
    assert run_reminders(app) == 1
    assert run_reminders(app) == 0


def test_claim_flow(client, app):
    register_login(client)
    client.post("/items/new", data={"product": "AC", "warranty_months": "12"})
    client.post("/items/1/claims", data={"issue": "Not cooling"})
    assert b"Not cooling" in client.get("/items/1").data


def test_csv_export(client):
    register_login(client)
    client.post("/items/new", data={"product": "Mixer", "warranty_months": "6"})
    r = client.get("/export.csv")
    assert r.mimetype == "text/csv" and b"Mixer" in r.data
