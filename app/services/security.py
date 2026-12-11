"""Audit trail, brute-force protection, token hashing and JWT lifecycle."""
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import secrets
import uuid
import jwt
from flask import current_app, request
from .. import db
from ..models import AuditLog, RevokedToken, utcnow

MAX_FAILS, LOCK_MINUTES = 5, 15


def audit(action, detail="", user_id=None, company_id=None, entity_type="", entity_id=None):
    ip = request.remote_addr if request else None
    db.session.add(
        AuditLog(
            user_id=user_id,
            company_id=company_id,
            action=str(action)[:60],
            entity_type=str(entity_type or "")[:40],
            entity_id=entity_id,
            detail=str(detail or "")[:250],
            ip=ip,
        )
    )
    db.session.commit()


def is_locked(u):
    return bool(u.locked_until and u.locked_until > utcnow())


def login_failed(u):
    u.failed_logins = (u.failed_logins or 0) + 1
    if u.failed_logins >= MAX_FAILS:
        u.locked_until = utcnow() + timedelta(minutes=LOCK_MINUTES)
        u.failed_logins = 0
        audit("account_locked", u.email, u.id)
    db.session.commit()


def login_ok(u):
    u.failed_logins, u.locked_until = 0, None
    db.session.commit()


def hash_secret(raw_value):
    """Hash OTPs, reset tokens and transfer tokens using SHA-256 with app secret salt."""
    salt = current_app.config.get("SECRET_KEY", "")
    return hmac.new(salt.encode("utf-8"), str(raw_value).encode("utf-8"), hashlib.sha256).hexdigest()


def verify_secret(raw_value, expected_hash):
    if not raw_value or not expected_hash:
        return False
    return hmac.compare_digest(hash_secret(raw_value), expected_hash)


def generate_otp(digits=6):
    return "".join(str(secrets.randbelow(10)) for _ in range(digits))


def generate_token(nbytes=32):
    return secrets.token_urlsafe(nbytes)


def create_jwt(user, token_type="access"):
    now = datetime.now(timezone.utc)
    if token_type == "refresh":
        exp = now + timedelta(days=current_app.config.get("JWT_REFRESH_EXPIRY_DAYS", 7))
    else:
        exp = now + timedelta(minutes=current_app.config.get("JWT_EXPIRY_MIN", 60))
    payload = {
        "sub": str(user.id),
        "jti": uuid.uuid4().hex,
        "type": token_type,
        "role": user.normalized_role,
        "company_id": user.active_company_id,
        "iat": now,
        "exp": exp,
    }
    return jwt.encode(payload, current_app.config["SECRET_KEY"], algorithm="HS256")


def decode_jwt(raw_token, expected_type="access"):
    data = jwt.decode(raw_token, current_app.config["SECRET_KEY"], algorithms=["HS256"])
    if data.get("type", "access") != expected_type:
        raise jwt.InvalidTokenError("Unexpected token type")
    jti = data.get("jti")
    if jti and RevokedToken.query.filter_by(jti=jti).first():
        raise jwt.InvalidTokenError("Token has been revoked")
    return data


def revoke_jwt(data):
    jti = data.get("jti")
    if not jti:
        return
    if not RevokedToken.query.filter_by(jti=jti).first():
        exp_ts = data.get("exp")
        exp_dt = (
            datetime.fromtimestamp(exp_ts, tz=timezone.utc).replace(tzinfo=None)
            if isinstance(exp_ts, (int, float))
            else None
        )
        db.session.add(
            RevokedToken(
                jti=jti,
                user_id=int(data["sub"]),
                token_type=data.get("type", "access"),
                expires_at=exp_dt,
            )
        )
        db.session.commit()
