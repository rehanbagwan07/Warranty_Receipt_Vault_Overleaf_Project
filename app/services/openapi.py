"""OpenAPI 3 description + Swagger UI page for the Enterprise REST API."""


def build_spec():
    auth = [{"bearerAuth": []}]

    def op(summary, tag, secured=True, body=None, params=()):
        o = {"summary": summary, "tags": [tag], "responses": {"200": {"description": "OK"}}}
        if secured:
            o["security"] = auth
        if body:
            o["requestBody"] = {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {"type": "object", "properties": {k: {"type": t} for k, t in body.items()}}
                    }
                },
            }
        if params:
            o["parameters"] = [{"name": n, "in": "query", "schema": {"type": "string"}} for n in params]
        return o

    item = {
        "product": "string",
        "brand": "string",
        "model_number": "string",
        "store": "string",
        "category": "string",
        "purchase_date": "string",
        "amount": "number",
        "warranty_months": "integer",
        "serial": "string",
        "imei": "string",
        "company_id": "integer",
    }
    idp = [{"name": "iid", "in": "path", "required": True, "schema": {"type": "integer"}}]
    cidp = [{"name": "cid", "in": "path", "required": True, "schema": {"type": "integer"}}]
    tidp = [{"name": "tid", "in": "path", "required": True, "schema": {"type": "integer"}}]
    scidp = [{"name": "sc_id", "in": "path", "required": True, "schema": {"type": "integer"}}]
    aidp = [{"name": "aid", "in": "path", "required": True, "schema": {"type": "integer"}}]

    return {
        "openapi": "3.0.3",
        "info": {
            "title": "Warranty & Receipt Vault Enterprise API",
            "version": "2.0.0",
            "description": "Multi-Tenant Warranty, Claims, Service Centre, Ownership Transfer & AI Damage Assessment API. Authenticate at /auth/login and pass Bearer JWT (and optional X-Company-ID header).",
        },
        "servers": [{"url": "/api/v1"}],
        "components": {
            "securitySchemes": {"bearerAuth": {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"}}
        },
        "paths": {
            "/auth/register": {"post": op("Register account", "Auth", False, {"name": "string", "email": "string", "password": "string"})},
            "/auth/login": {"post": op("Obtain access & refresh JWT tokens", "Auth", False, {"email": "string", "password": "string"})},
            "/auth/refresh": {"post": op("Refresh access token", "Auth", False, {"refresh_token": "string"})},
            "/auth/logout": {"post": op("Revoke current JWT token", "Auth")},
            "/auth/password-reset/request": {"post": op("Request password reset", "Auth", False, {"email": "string"})},
            "/auth/password-reset/confirm": {"post": op("Confirm password reset", "Auth", False, {"email": "string", "token": "string", "password": "string"})},
            "/me": {"get": op("Current user profile & company memberships", "Auth")},
            "/companies": {
                "get": op("List accessible companies", "Companies"),
                "post": op("Create company workspace", "Companies", body={"name": "string", "business_type": "string", "city": "string"}),
            },
            "/companies/{cid}": {
                "parameters": cidp,
                "get": op("Get company profile", "Companies"),
                "put": op("Update company profile", "Companies", body={"name": "string", "brand_color": "string"}),
            },
            "/companies/{cid}/switch": {"parameters": cidp, "post": op("Switch active company context", "Companies")},
            "/companies/{cid}/employees": {
                "parameters": cidp,
                "get": op("List company employees", "Companies"),
                "post": op("Invite/assign company employee", "Companies", body={"name": "string", "email": "string", "role": "string"}),
            },
            "/companies/{cid}/dashboard": {"parameters": cidp, "get": op("Company dashboard metrics", "Companies")},
            "/items": {
                "get": op("List items/products (search, filter, sort, paginate)", "Products", params=("q", "category", "status", "sort", "company_id", "page", "per_page")),
                "post": op("Register product", "Products", body=item),
            },
            "/products": {
                "get": op("List products", "Products", params=("q", "category", "status", "company_id")),
                "post": op("Register product", "Products", body=item),
            },
            "/items/upload": {"post": {"summary": "Upload receipt image/PDF with automatic OCR", "tags": ["Products"], "security": auth, "responses": {"201": {"description": "Created"}}}},
            "/items/{iid}": {"parameters": idp, "get": op("Get product", "Products"), "put": op("Update product", "Products", body=item), "delete": op("Delete product", "Products")},
            "/products/{iid}/coverages": {
                "parameters": idp,
                "get": op("List warranty coverages", "Products"),
                "post": op("Add warranty coverage", "Products", body={"title": "string", "coverage_type": "string", "duration_months": "integer"}),
            },
            "/products/{iid}/service-history": {"parameters": idp, "get": op("Get product service history", "Products")},
            "/items/{iid}/claims": {"parameters": idp, "post": op("Submit warranty claim for item", "Claims", body={"issue": "string", "issue_category": "string"})},
            "/claims": {
                "get": op("List claims (tenant & role scoped)", "Claims", params=("status", "company_id")),
                "post": op("Submit warranty claim", "Claims", body={"item_id": "integer", "issue": "string", "issue_category": "string", "priority": "string"}),
            },
            "/claims/{cid}": {"parameters": cidp, "get": op("Get claim details & history", "Claims")},
            "/claims/{cid}/verify-documents": {"parameters": cidp, "post": op("Verify claim documents", "Claims", body={"remarks": "string"})},
            "/claims/{cid}/approve": {"parameters": cidp, "post": op("Approve claim", "Claims", body={"remarks": "string"})},
            "/claims/{cid}/reject": {"parameters": cidp, "post": op("Reject claim with mandatory reason", "Claims", body={"rejection_reason": "string"})},
            "/claims/{cid}/assign": {"parameters": cidp, "post": op("Assign service centre & technician", "Claims", body={"service_centre_id": "integer", "technician_id": "integer"})},
            "/claims/{cid}/status": {"parameters": cidp, "post": op("Transition claim status", "Claims", body={"status": "string", "remarks": "string"})},
            "/claims/{cid}/history": {"parameters": cidp, "get": op("Immutable claim audit history", "Claims")},
            "/claims/{cid}/damage-assessment": {"parameters": cidp, "post": op("Run AI-assisted damage assessment", "AI Damage Assessment", body={"document_id": "integer"})},
            "/damage-assessments/{aid}": {"parameters": aidp, "get": op("View AI damage assessment", "AI Damage Assessment")},
            "/damage-assessments/{aid}/review": {"parameters": aidp, "post": op("Submit human reviewer decision", "AI Damage Assessment", body={"reviewer_category": "string", "reviewer_notes": "string"})},
            "/service-centres": {
                "get": op("List service centres", "Service Centres", params=("company_id",)),
                "post": op("Register service centre", "Service Centres", body={"name": "string", "city": "string", "phone": "string"}),
            },
            "/service-centres/{sc_id}/technicians": {
                "parameters": scidp,
                "get": op("List technicians", "Service Centres"),
                "post": op("Add technician", "Service Centres", body={"name": "string", "email": "string", "specialization": "string"}),
            },
            "/service-centres/{sc_id}/slots": {"parameters": scidp, "get": op("Check available appointment slots", "Service Centres", params=("date", "technician_id"))},
            "/appointments": {
                "get": op("List appointments", "Service Centres"),
                "post": op("Book service appointment", "Service Centres", body={"service_centre_id": "integer", "item_id": "integer", "appointment_date": "string", "slot_start": "string"}),
            },
            "/appointments/{aid}/reschedule": {"parameters": aidp, "post": op("Reschedule appointment", "Service Centres", body={"appointment_date": "string", "slot_start": "string"})},
            "/appointments/{aid}/cancel": {"parameters": aidp, "post": op("Cancel appointment", "Service Centres")},
            "/repairs": {"post": op("Update repair progress", "Service Centres", body={"claim_id": "integer", "status": "string", "diagnosis": "string", "repair_performed": "string"})},
            "/transfers": {
                "get": op("List ownership transfers", "Ownership Transfers"),
                "post": op("Initiate product ownership transfer", "Ownership Transfers", body={"item_id": "integer", "to_email": "string"}),
            },
            "/transfers/{tid}/verify": {"parameters": tidp, "post": op("Verify transfer OTP or token", "Ownership Transfers", body={"otp": "string", "token": "string"})},
            "/transfers/{tid}/accept": {"parameters": tidp, "post": op("Accept ownership transfer", "Ownership Transfers")},
            "/transfers/{tid}/reject": {"parameters": tidp, "post": op("Reject ownership transfer", "Ownership Transfers", body={"reason": "string"})},
            "/transfers/{tid}/cancel": {"parameters": tidp, "post": op("Cancel ownership transfer", "Ownership Transfers")},
            "/notifications": {"get": op("List user notifications", "Notifications")},
            "/stats": {"get": op("Dashboard analytics", "Analytics")},
        },
    }


SWAGGER_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>WRV Enterprise API Docs</title>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.17.14/swagger-ui.css"></head><body>
<div id="ui"></div><script src="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.17.14/swagger-ui-bundle.js"></script>
<script>SwaggerUIBundle({url:'/api/openapi.json',dom_id:'#ui'})</script></body></html>"""
