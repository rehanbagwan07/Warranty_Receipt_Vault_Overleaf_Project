import io
import tempfile
from datetime import date
import cv2
import numpy as np
import pytest
from app import create_app
from app.models import Item
from app.services.ocr import extract_fields, pdf_text
from config import Config

BILL = """CROMA ELECTRONICS PVTLTD
GSTIN:27ABCDE1234F1Z5
TaxInvoiceNo:INV-20458
Date: 12/03/2026
Samsung Refrigerator RT28 253L
Model:RT28T3122S8
Serial No:SN8842KD91
Qty 1 Price 24,990.00
GST 18%  4,498.20
Grand Total29,488.20
Warranty: 2 years on product
10 years on compressor"""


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
def client(app):
    c = app.test_client()
    c.post("/register", data={"name": "T", "email": "t@t.com", "password": "secret1", "confirm": "secret1"})
    c.post("/login", data={"email": "t@t.com", "password": "secret1"})
    return c


def png():
    img = np.full((300, 400, 3), 255, np.uint8)
    cv2.putText(img, "SHOP", (10, 150), cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 0, 0), 2)
    return cv2.imencode(".png", img)[1].tobytes()


def test_extracts_all_fields_from_bill_text():
    f = extract_fields(BILL)
    assert f["store"] == "Croma Electronics Pvt Ltd"
    assert f["purchase_date"] == date(2026, 3, 12)
    assert f["amount"] == 29488.20
    assert f["brand"] == "Samsung" and f["category"] == "Appliances"
    assert f["product"] == "Samsung Refrigerator RT28T3122S8"
    assert f["serial"] == "SN8842KD91" and f["warranty_months"] == 24
    assert "INV-20458" in f["notes"]


@pytest.mark.parametrize("line,expected", [
    ("Bill Date: 05 Jan 2026", date(2026, 1, 5)), ("Invoice Date 2026-02-14", date(2026, 2, 14)),
    ("Date: 3rd March 2026", date(2026, 3, 3)), ("Dated Mar 9, 2026", date(2026, 3, 9)),
    ("Date: 25-12-25", date(2025, 12, 25))])
def test_date_formats(line, expected):
    assert extract_fields("Shop\n" + line)["purchase_date"] == expected


def test_names_unbranded_item_from_line_item():
    f = extract_fields("Sharma Traders\nDate: 01/02/2026\nWooden Study Table 1 8,500.00\nTotal 8,500.00")
    assert f["product"] == "Wooden Study Table" and f["amount"] == 8500.0


def test_warranty_assumed_when_missing():
    f = extract_fields("Shop\nLaptop Dell\nTotal 50,000.00")
    assert f["warranty_months"] == 12 and "assumed" in f["notes"]


def test_upload_auto_saves_everything(client, app, monkeypatch):
    monkeypatch.setattr("app.services.uploads.process_image", lambda p: (extract_fields(BILL), BILL))
    r = client.post("/upload", data={"file": (io.BytesIO(png()), "bill.png")}, content_type="multipart/form-data",
                    follow_redirects=True)
    assert b"Saved automatically as" in r.data and b"Samsung Refrigerator" in r.data
    with app.app_context():
        it = Item.query.one()
        assert it.amount == 29488.2 and it.warranty_months == 24 and it.category == "Appliances"


def test_upload_unreadable_bill_still_saved_with_auto_name(client, app, monkeypatch):
    monkeypatch.setattr("app.services.uploads.process_image", lambda p: ({}, ""))
    client.post("/upload", data={"file": (io.BytesIO(png()), "x.png")}, content_type="multipart/form-data")
    with app.app_context():
        it = Item.query.one()
        assert it.title.startswith("Receipt ") and it.purchase_date == date.today()


def test_multi_upload_saves_all_and_goes_to_dashboard(client, app, monkeypatch):
    monkeypatch.setattr("app.services.uploads.process_image", lambda p: (extract_fields(BILL), BILL))
    r = client.post("/upload", data={"file": [(io.BytesIO(png()), "a.png"), (io.BytesIO(png()), "b.png")]},
                    content_type="multipart/form-data")
    assert r.status_code == 302 and r.headers["Location"].endswith("/dashboard")
    with app.app_context():
        assert Item.query.count() == 2


def test_pdf_text_handles_garbage():
    p = tempfile.mktemp(suffix=".pdf")
    open(p, "wb").write(b"%PDF-1.4 garbage")
    assert pdf_text(p) == ""


def test_real_ocr_reads_a_bill_image(client, app):
    pytest.importorskip("rapidocr_onnxruntime")
    img = np.full((620, 760, 3), 255, np.uint8)
    for i, t in enumerate(BILL.splitlines()):
        cv2.putText(img, t, (20, 45 + i * 46), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 0), 2, cv2.LINE_AA)
    data = cv2.imencode(".png", img)[1].tobytes()
    client.post("/upload", data={"file": (io.BytesIO(data), "bill.png")}, content_type="multipart/form-data")
    with app.app_context():
        it = Item.query.one()
        assert it.amount == 29488.2 and it.purchase_date == date(2026, 3, 12)
        assert "Refrigerator" in it.product and it.warranty_months == 24
