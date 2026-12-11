# Warranty & Receipt Vault Enterprise 2.0 — System Architecture

## 1. Overview
Warranty & Receipt Vault Enterprise 2.0 is a multi-tenant, AI-assisted Warranty, Claims, Service Centre, and Product Lifecycle Management Platform built on Python, Flask, SQLAlchemy, Alembic, OpenCV, RapidOCR/Tesseract, Bootstrap 5, and PostgreSQL/SQLite.

## 2. High-Level Component Architecture

```mermaid
flowchart TB
  Browser[Web Browser · Bootstrap 5 + Chart.js] -->|Session + CSRF| FlaskApp[Flask Application Factory]
  API[External / Mobile Clients] -->|Bearer JWT + X-Company-ID| FlaskApp

  subgraph Blueprints
    AuthBP[auth.py]
    VaultBP[vault.py]
    CompanyBP[company.py]
    ClaimsBP[claims.py]
    ServiceBP[service_centre.py]
    TransferBP[ownership.py]
    AdminBP[admin.py]
    ApiBP[api.py /v1 + Swagger]
  end

  FlaskApp --> Blueprints

  subgraph Services
    RBAC[rbac.py · Tenant & Role Enforcement]
    OCR[ocr.py · OpenCV + RapidOCR + Tesseract + PyPDF]
    Uploads[uploads.py · Private Storage & Validation]
    ClaimsSvc[claims.py · State Machine & Verification]
    ServiceSvc[service_centre.py · Booking & Repair History]
    OwnerSvc[ownership.py · OTP/Token Transfer]
    AISvc[damage_ai.py · OpenCV Quality & Assistive Classifier]
    NotifSvc[notifications.py · In-App + Email + Retries]
    SecSvc[security.py · JWT, Lockout, Hashing, AuditLog]
  end

  Blueprints --> Services
  Services --> DB[(PostgreSQL / SQLite)]
  Services --> PrivateFS[(Private Upload Storage)]
  Worker[Celery Worker / APScheduler] --> NotifSvc
  Worker --> Redis[(Redis Broker)]
```

## 3. Multi-Tenancy Strategy
- **Shared Schema with Tenant Scoping (`company_id`)**: Every company-owned entity (`Store`, `WarrantyPolicy`, `ServiceCentre`, `TechnicianProfile`, `ServiceAppointment`, `RepairRecord`, `CompanyMembership`, company `Item`, company `Claim`, `DamageAssessment`, `Notification`) is linked via foreign keys to `company.id` with indexes.
- **Membership & Active Context**: Users belong to zero, one, or multiple companies via `CompanyMembership` (`user_id`, `company_id`, `role_name`, `store_id`, `active`). Individual customers retain their personal vault (`company_id = NULL` or company-linked) while staff operate within their verified `active_company_id` or `X-Company-ID`.
- **Backend Isolation**: All tenant queries pass through `rbac.tenant_required`, `rbac.get_membership()`, `rbac.scope_to_company()`, and explicit ownership/tenant checks on both Web routes and `/api/v1` endpoints. Suspended companies are blocked for non-super-admins.

## 4. Security Architecture
- Password hashing via Werkzeug PBKDF2 (`generate_password_hash` / `check_password_hash`).
- JWT access & refresh tokens with `jti` revocation (`RevokedToken` table) and brute-force lockout (5 failures -> 15 min lock).
- CSRF protection on all HTML forms; CSP, `X-Frame-Options`, `X-Content-Type-Options`, `Referrer-Policy`, and `Permissions-Policy` headers on all responses.
- Private file storage (`uploads/`, `uploads/claims/`, `uploads/repairs/`, `uploads/appointments/`, `uploads/logos/`) with magic-byte / OpenCV verification and UUID filenames. Never exposed via `/static/`.
- Hashed single-use OTPs, ownership transfer tokens, and password reset tokens using HMAC-SHA256.
