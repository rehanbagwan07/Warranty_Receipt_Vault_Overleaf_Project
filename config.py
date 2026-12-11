import os

BASE = os.path.abspath(os.path.dirname(__file__))


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-secret-change-me-in-production-key")
    _db = os.environ.get("DATABASE_URL", "")
    SQLALCHEMY_DATABASE_URI = (
        _db.replace("postgres://", "postgresql://", 1)
        if _db
        else "sqlite:///" + os.path.join(BASE, "vault.db")
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    AUTO_CREATE_DB = os.environ.get("AUTO_CREATE_DB", "1") == "1"
    JWT_EXPIRY_MIN = int(os.environ.get("JWT_EXPIRY_MIN", 60))
    JWT_REFRESH_EXPIRY_DAYS = int(os.environ.get("JWT_REFRESH_EXPIRY_DAYS", 7))
    RATELIMIT_STORAGE_URI = os.environ.get("RATELIMIT_STORAGE_URI", "memory://")
    LOG_DIR = os.path.join(BASE, "logs")
    UPLOAD_FOLDER = os.path.join(BASE, "uploads")
    MAX_CONTENT_LENGTH = 10 * 1024 * 1024  # 10 MB max request, per-file checked at 5 MB
    MAX_FILE_BYTES = 5 * 1024 * 1024
    ALLOWED_EXT = {"jpg", "jpeg", "png", "pdf"}
    ALLOWED_IMAGE_EXT = {"jpg", "jpeg", "png"}
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.environ.get("SESSION_COOKIE_SECURE", "0") == "1"
    ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "admin@vault.com")
    ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "Admin@123")
    MAIL_SERVER = os.environ.get("MAIL_SERVER", "")
    MAIL_PORT = int(os.environ.get("MAIL_PORT", 587))
    MAIL_USERNAME = os.environ.get("MAIL_USERNAME", "")
    MAIL_PASSWORD = os.environ.get("MAIL_PASSWORD", "")
    MAIL_FROM = os.environ.get("MAIL_FROM", "") or MAIL_USERNAME
    TESSERACT_CMD = os.environ.get("TESSERACT_CMD", "")
    SCHEDULER = os.environ.get("SCHEDULER", "1") == "1"
    CELERY_BROKER_URL = os.environ.get("CELERY_BROKER_URL", "")
    CELERY_RESULT_BACKEND = os.environ.get("CELERY_RESULT_BACKEND", "")
    AI_DAMAGE_MODE = os.environ.get("AI_DAMAGE_MODE", "local_cv")  # local_cv | onnx | demo
    AI_DAMAGE_MODEL_PATH = os.environ.get("AI_DAMAGE_MODEL_PATH", "")
    TRANSFER_OTP_EXPIRY_MIN = int(os.environ.get("TRANSFER_OTP_EXPIRY_MIN", 30))
    TRANSFER_LINK_EXPIRY_HOURS = int(os.environ.get("TRANSFER_LINK_EXPIRY_HOURS", 48))
    PASSWORD_RESET_EXPIRY_MIN = int(os.environ.get("PASSWORD_RESET_EXPIRY_MIN", 30))
    PER_PAGE = 10
    CATEGORIES = ["Electronics", "Appliances", "Furniture", "Vehicles", "Tools", "Others"]
    ISSUE_CATEGORIES = [
        "Hardware Defect",
        "Screen / Display Damage",
        "Battery / Power Failure",
        "Water / Liquid Damage",
        "Physical / Accidental Damage",
        "Performance / Software Issue",
        "Missing / Broken Component",
        "Other",
    ]
    SERVICE_TYPES = [
        "In-Centre Diagnostics & Repair",
        "Warranty Replacement Inspection",
        "Preventive Maintenance / AMC",
        "Pickup & Drop Service",
        "On-Site Technician Visit",
    ]
