import io
import tempfile
import cv2
import numpy as np
import pytest
from app import create_app
from app.models import Item
from app.services.demo import seed_demo, DEMO_EMAIL, DEMO_PASSWORD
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
def demo(app):
    with app.app_context():
        assert seed_demo() and not seed_demo()
    c = app.test_client()
    c.post("/login", data={"email": DEMO_EMAIL, "password": DEMO_PASSWORD})
    return c


def test_demo_dataset_has_every_status(app, demo):
    with app.app_context():
        assert {i.status for i in Item.query.all()} >= {"Active", "Expiring Soon", "Expired"}


def test_all_pages_render_with_demo_data(demo):
    for url in ("/dashboard", "/dashboard?status=Expired&q=Samsung", "/reports", "/upload", "/profile", "/items/1"):
        assert demo.get(url).status_code == 200, url


def test_bell_shows_expiring_items(demo):
    html = demo.get("/dashboard").get_data(as_text=True)
    assert "Warranty alerts" in html and "Expires in" in html


def test_reports_content(demo):
    html = demo.get("/reports").get_data(as_text=True)
    assert "Expiry forecast" in html and "Value under warranty" in html


def test_ajax_upload_returns_saved_details(demo, monkeypatch):
    from app.services.ocr import extract_fields
    txt = "Croma\nDate: 12/03/2026\nSamsung Refrigerator\nGrand Total 29,488.20\nWarranty: 2 years"
    monkeypatch.setattr("app.services.uploads.process_image", lambda p: (extract_fields(txt), txt))
    img = cv2.imencode(".png", np.full((50, 50, 3), 255, np.uint8))[1].tobytes()
    j = demo.post("/upload/ajax", data={"file": (io.BytesIO(img), "b.png")}, content_type="multipart/form-data").get_json()
    assert j["ok"] and j["read"] and j["months"] == 24 and j["amount"] == 29488.2 and "Refrigerator" in j["title"]


def test_ajax_upload_rejects_bad_file(demo):
    r = demo.post("/upload/ajax", data={"file": (io.BytesIO(b"x"), "a.exe")}, content_type="multipart/form-data")
    assert r.status_code == 422 and r.get_json()["ok"] is False
