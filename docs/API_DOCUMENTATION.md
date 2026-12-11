# Warranty & Receipt Vault Enterprise 2.0 — REST API Documentation

Base URL: `/api/v1`  
Interactive Swagger UI: `/api/docs`  
OpenAPI 3.0.3 JSON Spec: `/api/openapi.json`

## Authentication
All protected endpoints require an `Authorization: Bearer <access_token>` header obtained from `POST /api/v1/auth/login`.  
Multi-tenant endpoints accept an optional `X-Company-ID: <id>` header or `company_id` query/body parameter (verified against `CompanyMembership`).

### Auth Endpoints
- `POST /api/v1/auth/register` — Create user account (`name`, `email`, `password`)
- `POST /api/v1/auth/login` — Obtain `access_token` and `refresh_token` (rate-limited 10/min, lockout after 5 failures for 15 min)
- `POST /api/v1/auth/refresh` — Exchange `refresh_token` for a new `access_token`
- `POST /api/v1/auth/logout` — Revoke current `access_token` (and optional `refresh_token`) via `RevokedToken`
- `POST /api/v1/auth/password-reset/request` & `POST /api/v1/auth/password-reset/confirm`
- `GET /api/v1/me` — Current user profile, normalized role, active company & memberships

### Companies & Tenants
- `GET /api/v1/companies` & `POST /api/v1/companies`
- `GET /api/v1/companies/{cid}` & `PUT /api/v1/companies/{cid}`
- `POST /api/v1/companies/{cid}/switch`
- `GET /api/v1/companies/{cid}/employees` & `POST /api/v1/companies/{cid}/employees`
- `GET /api/v1/companies/{cid}/dashboard`

### Products & Warranties
- `GET /api/v1/items` / `GET /api/v1/products` (pagination `page`, `per_page`, filters `q`, `category`, `status`, `company_id`, `sort`)
- `POST /api/v1/items` / `POST /api/v1/products`
- `POST /api/v1/items/upload` — Multipart receipt image/PDF upload with OpenCV + RapidOCR/Tesseract extraction
- `GET/PUT/DELETE /api/v1/items/{iid}` & `GET/PUT /api/v1/products/{iid}`
- `GET/POST /api/v1/products/{iid}/coverages` — Multi-coverage warranties (manufacturer, extended, component, AMC)
- `GET /api/v1/products/{iid}/service-history`

### Claims Workflow
- `GET /api/v1/claims` & `POST /api/v1/claims` & `POST /api/v1/items/{iid}/claims`
- `GET /api/v1/claims/{cid}` & `GET /api/v1/claims/{cid}/history`
- `POST /api/v1/claims/{cid}/verify-documents`
- `POST /api/v1/claims/{cid}/approve`
- `POST /api/v1/claims/{cid}/reject` (requires `rejection_reason`)
- `POST /api/v1/claims/{cid}/assign` (`service_centre_id`, optional `technician_id`)
- `POST /api/v1/claims/{cid}/status`
- `POST /api/v1/claims/{cid}/documents`

### AI Damage Assessment
- `POST /api/v1/claims/{cid}/damage-assessment` — Upload damage image or reference `document_id`
- `GET /api/v1/damage-assessments/{aid}`
- `POST /api/v1/damage-assessments/{aid}/review` — Human reviewer classification confirmation/override

### Service Centres, Technicians & Appointments
- `GET/POST /api/v1/service-centres`
- `GET/POST /api/v1/service-centres/{sc_id}/technicians`
- `GET /api/v1/service-centres/{sc_id}/slots?date=YYYY-MM-DD`
- `GET/POST /api/v1/appointments`, `POST /api/v1/appointments/{aid}/reschedule`, `POST /api/v1/appointments/{aid}/cancel`
- `POST /api/v1/repairs`

### Ownership Transfers & Notifications
- `GET/POST /api/v1/transfers`, `POST /api/v1/transfers/{tid}/verify`, `POST /api/v1/transfers/{tid}/accept`, `POST /api/v1/transfers/{tid}/reject`, `POST /api/v1/transfers/{tid}/cancel`
- `GET /api/v1/notifications`, `POST /api/v1/notifications/{nid}/read`
- `GET /api/v1/stats`, `POST /api/v1/admin/companies/{cid}/status`
