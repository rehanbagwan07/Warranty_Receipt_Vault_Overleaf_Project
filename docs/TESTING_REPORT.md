# Testing & Quality Assurance Report

## Test Suites
1. `tests/test_app.py`: Core authentication, item CRUD, warranty date calculations, OCR uploads, search/filter, admin access, reminders, claims, CSV export (15 tests).
2. `tests/test_api.py`: REST API v1 authentication, JWT validation, CRUD, tenant isolation, rate limiting, account lockout, audit trail, OpenAPI/Swagger docs (14 tests).
3. `tests/test_extraction.py`: OCR receipt field extraction, date parsing, PDF handling, RapidOCR integration (13 tests).
4. `tests/test_ui.py`: Demo seeding, dashboard/reports/detail page rendering, notification bell alerts, AJAX uploads (6 tests).
5. `tests/test_enterprise_rbac_multitenant.py`: Cross-company isolation across products, claims, service centres, and context switching (Web + API), RBAC enforcement across all 6 roles, privilege escalation prevention, company suspension (3 tests).
6. `tests/test_enterprise_workflows.py`: 12-stage claim lifecycle, expired warranty handling, mandatory rejection reason, immutable history, ownership transfer OTP/token verification/expiry/reuse/warranty preservation, service centre appointment double-booking prevention, OpenCV damage assessment & human review override, JWT refresh & revocation, enterprise demo seeding (5 tests).

## Migration Verification
- Alembic `upgrade` -> `downgrade` -> `upgrade` verified on clean SQLite schema (`7a11faf8191c` <-> `923e79dbcdf5`).
- In-place migration verified on existing `vault.db` preserving all existing `user`, `item`, and `claim` records.

## Security & Isolation Verification
- Verified that `rbac.get_effective_role(user, company_id=...)` strictly scopes role evaluation to active `CompanyMembership` for the requested `company_id`.
- Verified that claim status transitions enforce role authorization before state transition checks (`403` returned to unauthorized actors).
- Verified private storage of uploaded invoices, claim documents, repair photos, and company logos outside `/static/`.
