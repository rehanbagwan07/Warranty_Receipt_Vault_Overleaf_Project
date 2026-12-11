"""Shared private file upload and receipt OCR ingestion pipeline."""
import hashlib
import json
import os
import uuid
from datetime import date
import cv2
from flask import current_app
from .. import db
from ..models import Item, Receipt, WarrantyCoverage
from .ocr import extract_fields, has_data, pdf_text, process_image

IMAGE_MAGIC = {
    b"\xff\xd8\xff": "jpg",
    b"\x89PNG\r\n\x1a\n": "png",
}


def _safe_ext(filename):
    if not filename or "." not in filename:
        return ""
    return filename.rsplit(".", 1)[-1].lower().strip()


def save_private_file(f, subfolder="", allowed_ext=None, max_bytes=None):
    """Validate, hash, and securely store an uploaded file in private storage.

    Returns (relative_stored_name, original_filename, mime_type, size_bytes, sha256_hex).
    Raises ValueError on validation failure.
    """
    if not f or not getattr(f, "filename", None):
        raise ValueError("No file provided.")
    ext = _safe_ext(f.filename)
    allowed = allowed_ext or current_app.config["ALLOWED_EXT"]
    if ext not in allowed:
        raise ValueError("Unsupported file. Please upload a JPG, JPEG, PNG or PDF.")

    base_dir = current_app.config["UPLOAD_FOLDER"]
    target_dir = os.path.join(base_dir, subfolder) if subfolder else base_dir
    os.makedirs(target_dir, exist_ok=True)

    stored_name = f"{uuid.uuid4().hex}.{ext}"
    rel_name = f"{subfolder}/{stored_name}" if subfolder else stored_name
    full_path = os.path.join(target_dir, stored_name)
    f.save(full_path)

    try:
        size = os.path.getsize(full_path)
        limit = max_bytes or current_app.config.get("MAX_FILE_BYTES", 5 * 1024 * 1024)
        if size == 0:
            raise ValueError("The file is empty.")
        if size > limit:
            raise ValueError(f"File too large. Maximum allowed size is {limit // (1024 * 1024)} MB.")

        with open(full_path, "rb") as fh:
            raw_bytes = fh.read()
        sha256 = hashlib.sha256(raw_bytes).hexdigest()

        if ext == "pdf":
            if not raw_bytes[:5].startswith(b"%PDF"):
                raise ValueError("That PDF is corrupted or not a real PDF.")
            mime = "application/pdf"
        else:
            img = cv2.imread(full_path)
            if img is None:
                raise ValueError("The image is unreadable or corrupted.")
            mime = "image/png" if ext == "png" else "image/jpeg"
    except ValueError:
        if os.path.exists(full_path):
            os.remove(full_path)
        raise

    return rel_name, f.filename[:200], mime, size, sha256


def resolve_private_path(stored_name):
    """Safely resolve a stored relative upload path without directory traversal."""
    if not stored_name:
        return None
    base = os.path.abspath(current_app.config["UPLOAD_FOLDER"])
    candidate = os.path.abspath(os.path.join(base, stored_name))
    if not candidate.startswith(base + os.sep) and candidate != base:
        return None
    return candidate


def remove_private_file(stored_name):
    path = resolve_private_path(stored_name)
    if path and os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass


def ingest(f, user_id, company_id=None, store_id=None):
    """Validate, store and OCR an upload. Returns (item, text_was_read). Raises ValueError with a user message."""
    ext = _safe_ext(f.filename if f else "")
    if ext not in current_app.config["ALLOWED_EXT"]:
        raise ValueError("Unsupported file. Please upload a JPG, JPEG, PNG or PDF.")

    rel_name, orig_name, mime, size, sha256 = save_private_file(f, subfolder="")
    path = resolve_private_path(rel_name)

    fields, text = {}, ""
    try:
        if ext == "pdf":
            text = pdf_text(path)
            fields = extract_fields(text) if text.strip() else {}
        else:
            fields, text = process_image(path)
    except ValueError:
        remove_private_file(rel_name)
        raise

    read = has_data(fields)
    fields, today = dict(fields), date.today()
    notes = [fields.get("notes", "")]
    if not fields.get("purchase_date"):
        fields["purchase_date"] = today
        notes.append("Purchase date not found on the bill - upload date used.")
    if not fields.get("product"):
        fields["product"] = "Purchase from " + fields["store"] if fields.get("store") else f"Receipt {today:%d %b %Y}"
    fields["notes"] = "\n".join(n for n in notes if n)

    it = Item(
        user_id=user_id,
        company_id=company_id,
        store_id=store_id,
        file=rel_name,
        ocr_text=text,
        registration_date=today,
        manufacturer=fields.get("brand", ""),
        **fields,
    )
    db.session.add(it)
    db.session.flush()

    # Store normalized Receipt metadata and initial WarrantyCoverage
    db.session.add(
        Receipt(
            item_id=it.id,
            user_id=user_id,
            company_id=company_id,
            file_name=rel_name,
            original_filename=orig_name,
            mime_type=mime,
            file_size=size,
            sha256_hash=sha256,
            ocr_raw_text=text,
            extracted_json=json.dumps({k: str(v) if isinstance(v, date) else v for k, v in fields.items()}),
            verified=read,
        )
    )
    if it.purchase_date and (it.warranty_months or 0) > 0:
        db.session.add(
            WarrantyCoverage(
                item_id=it.id,
                coverage_type="manufacturer",
                title="Standard Product Warranty",
                start_date=it.purchase_date,
                duration_months=it.warranty_months,
                is_transferable=True,
            )
        )
    db.session.commit()
    return it, read
