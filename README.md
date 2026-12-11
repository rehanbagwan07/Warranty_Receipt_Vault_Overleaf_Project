# Warranty & Receipt Vault Enterprise 2.0

An AI-powered, multi-tenant **Warranty, Claims, Service Centre & Product Lifecycle Management Platform** built with Python, Flask, SQLAlchemy, Alembic, OpenCV, RapidOCR/Tesseract, Bootstrap 5, Docker, and PostgreSQL.

## Enterprise Capabilities
- **Multi-Tenant Architecture**: Independent company workspaces (`Company`, `Store`, `CompanyMembership`) with tenant-scoped queries, custom branding/logos, company suspension/activation, and personal customer vaults.
- **6-Role RBAC System**: `SUPER_ADMIN`, `COMPANY_ADMIN`, `STORE_MANAGER`, `CUSTOMER_SUPPORT_AGENT`, `SERVICE_TECHNICIAN`, and `CUSTOMER` enforced via centralized `@role_required`, `@permission_required`, and `@tenant_required` decorators.
- **OCR & Multi-Coverage Warranties**: Preserves OpenCV deskewing, RapidOCR, Tesseract fallback, and PyPDF text extraction alongside independent `WarrantyCoverage` records (Manufacturer, Component, Extended, AMC).
- **12-Stage Claim Workflow**: Automated non-blocking pre-checks, document/technical review, approval/rejection with mandatory reasons, service assignment, escalation, and immutable `ClaimHistory`.
- **Service Centre & Technician Management**: Authorized centres, technician skills, transaction-safe appointment booking (DB-enforced double-booking prevention), repair records, service history, and customer feedback.
- **Secure Product Ownership Transfers**: Expiring, single-use hashed OTP/token verification preserving original purchase dates, invoices, warranty coverages, claims, and service history while revoking prior owner access.
- **AI-Assisted Damage Assessment**: OpenCV image preprocessing & quality validation (`Laplacian` blur, brightness, contrast, resolution) + pluggable ONNX/local CV classifier with confidence/uncertainty scores and mandatory human reviewer decision authority.
- **Notifications & REST API v1**: In-app + optional SMTP email notifications with retry tracking, JWT access/refresh + token revocation (`RevokedToken`), and interactive Swagger/OpenAPI docs at `/api/docs`.

## Quick Start (Local Development)
```bash
python -m venv venv
venv\Scripts\activate
pip install -r requirements-dev.txt
flask --app run db upgrade
flask --app run seed-admin
flask --app run seed-demo    # development-only demo dataset
python run.py                # http://127.0.0.1:5000 (Swagger: /api/docs)
```

## Demo Credentials (Development Only)
- **Super Admin**: `admin@vault.com` / `Admin@123`
- **Customer (with 14 items, coverages, claims, appointments & pending transfer OTP `123456`)**: `demo@vault.com` / `Demo@123`
- **Company A (Apex Electronics Retail)**:
  - Company Admin: `admin@apex.demo` / `Demo@123`
  - Store Manager: `manager@apex.demo` / `Demo@123`
  - Support Agent: `support@apex.demo` / `Demo@123`
  - Service Technician: `tech@apex.demo` / `Demo@123`
- **Company B (VoltStream Distribution)** Admin: `admin@voltstream.demo` / `Demo@123`
- **Company C (HomeSphere Appliances)** Admin: `admin@homesphere.demo` / `Demo@123` | Tech: `tech@homesphere.demo` / `Demo@123`

## Documentation
- [Architecture](docs/ARCHITECTURE.md)
- [Database Design & ER Diagram](docs/DATABASE_DESIGN.md)
- [RBAC Permission Matrix](docs/RBAC_PERMISSION_MATRIX.md)
- [Claim Workflow](docs/CLAIM_WORKFLOW.md)
- [REST API Documentation](docs/API_DOCUMENTATION.md)
- [Deployment & Recovery Guide](docs/DEPLOYMENT_GUIDE.md)
- [Testing Report](docs/TESTING_REPORT.md)

## Tests & Linting
```bash
python -m pytest -v
flake8 app tests config.py run.py
```
