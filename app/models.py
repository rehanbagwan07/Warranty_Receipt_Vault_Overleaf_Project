from datetime import date, datetime, timezone
import json
import uuid
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash
from . import db

SOON_DAYS = 30

# ---------------- Role & Claim Constants ----------------
ROLE_SUPER_ADMIN = "SUPER_ADMIN"
ROLE_COMPANY_ADMIN = "COMPANY_ADMIN"
ROLE_STORE_MANAGER = "STORE_MANAGER"
ROLE_SUPPORT_AGENT = "CUSTOMER_SUPPORT_AGENT"
ROLE_SERVICE_TECHNICIAN = "SERVICE_TECHNICIAN"
ROLE_CUSTOMER = "CUSTOMER"

ENTERPRISE_ROLES = [
    ROLE_SUPER_ADMIN,
    ROLE_COMPANY_ADMIN,
    ROLE_STORE_MANAGER,
    ROLE_SUPPORT_AGENT,
    ROLE_SERVICE_TECHNICIAN,
    ROLE_CUSTOMER,
]

LEGACY_ROLE_MAP = {
    "admin": ROLE_SUPER_ADMIN,
    "user": ROLE_CUSTOMER,
}

CLAIM_STATUSES = [
    "DRAFT",
    "SUBMITTED",
    "UNDER_DOCUMENT_REVIEW",
    "UNDER_TECHNICAL_REVIEW",
    "APPROVED",
    "REJECTED",
    "SERVICE_ASSIGNED",
    "REPAIR_IN_PROGRESS",
    "WAITING_FOR_PARTS",
    "REPAIR_COMPLETED",
    "RESOLVED",
    "CANCELLED",
]

LEGACY_CLAIM_STATUS_MAP = {
    "Open": "SUBMITTED",
    "In Progress": "REPAIR_IN_PROGRESS",
    "Resolved": "RESOLVED",
    "Rejected": "REJECTED",
}

CLAIM_TRANSITIONS = {
    "DRAFT": {"SUBMITTED", "CANCELLED"},
    "SUBMITTED": {"UNDER_DOCUMENT_REVIEW", "REJECTED", "CANCELLED"},
    "UNDER_DOCUMENT_REVIEW": {"UNDER_TECHNICAL_REVIEW", "APPROVED", "REJECTED", "CANCELLED"},
    "UNDER_TECHNICAL_REVIEW": {"APPROVED", "REJECTED", "CANCELLED"},
    "APPROVED": {"SERVICE_ASSIGNED", "RESOLVED", "CANCELLED"},
    "REJECTED": set(),
    "SERVICE_ASSIGNED": {"REPAIR_IN_PROGRESS", "WAITING_FOR_PARTS", "REPAIR_COMPLETED", "CANCELLED"},
    "REPAIR_IN_PROGRESS": {"WAITING_FOR_PARTS", "REPAIR_COMPLETED", "RESOLVED"},
    "WAITING_FOR_PARTS": {"REPAIR_IN_PROGRESS", "REPAIR_COMPLETED", "CANCELLED"},
    "REPAIR_COMPLETED": {"RESOLVED"},
    "RESOLVED": set(),
    "CANCELLED": set(),
}

OPEN_CLAIM_STATUSES = {
    "DRAFT",
    "SUBMITTED",
    "UNDER_DOCUMENT_REVIEW",
    "UNDER_TECHNICAL_REVIEW",
    "APPROVED",
    "SERVICE_ASSIGNED",
    "REPAIR_IN_PROGRESS",
    "WAITING_FOR_PARTS",
    "REPAIR_COMPLETED",
    "Open",
    "In Progress",
}

DAMAGE_CATEGORIES = [
    "Cracked Screen",
    "Physical Dents",
    "Scratches",
    "Broken Components",
    "Visible Corrosion",
    "Possible Water Damage Indicator",
    "Other Visible Damage",
    "No Visible Damage",
]


def utcnow():
    """Return current UTC time as a naive UTC datetime compatible with SQLAlchemy columns."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def add_months(d, m):
    y, mo = divmod(d.month - 1 + m, 12)
    y += d.year
    mo += 1
    last = [
        31,
        29 if y % 4 == 0 and (y % 100 or y % 400 == 0) else 28,
        31,
        30,
        31,
        30,
        31,
        31,
        30,
        31,
        30,
        31,
    ][mo - 1]
    return date(y, mo, min(d.day, last))


# ---------------- Core Identity & RBAC ----------------
class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False, index=True)
    phone = db.Column(db.String(30), default="")
    password_hash = db.Column(db.String(256), nullable=False)
    role = db.Column(db.String(40), default="user", index=True)
    active = db.Column(db.Boolean, default=True)
    active_company_id = db.Column(db.Integer, db.ForeignKey("company.id"), nullable=True, index=True)
    remind_days = db.Column(db.Integer, default=30)
    email_alerts = db.Column(db.Boolean, default=True)
    failed_logins = db.Column(db.Integer, default=0)
    locked_until = db.Column(db.DateTime)
    password_reset_token_hash = db.Column(db.String(128))
    password_reset_expires_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    items = db.relationship("Item", backref="owner", cascade="all, delete-orphan", foreign_keys="Item.user_id")
    memberships = db.relationship(
        "CompanyMembership",
        backref="user",
        cascade="all, delete-orphan",
        foreign_keys="CompanyMembership.user_id",
    )
    notifications = db.relationship(
        "Notification",
        backref="user",
        cascade="all, delete-orphan",
        order_by="Notification.created_at.desc()",
    )

    @property
    def is_active(self):
        return self.active

    @property
    def normalized_role(self):
        r = (self.role or "user").strip()
        if r in LEGACY_ROLE_MAP:
            return LEGACY_ROLE_MAP[r]
        up = r.upper()
        return up if up in ENTERPRISE_ROLES else ROLE_CUSTOMER

    @property
    def is_admin(self):
        return self.normalized_role == ROLE_SUPER_ADMIN

    @property
    def is_super_admin(self):
        return self.normalized_role == ROLE_SUPER_ADMIN

    def set_password(self, p):
        self.password_hash = generate_password_hash(p)

    def check_password(self, p):
        return check_password_hash(self.password_hash, p)


class Role(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(40), unique=True, nullable=False, index=True)
    description = db.Column(db.String(200), default="")
    is_system = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=utcnow)
    permissions = db.relationship("RolePermission", backref="role", cascade="all, delete-orphan")


class Permission(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(80), unique=True, nullable=False, index=True)
    description = db.Column(db.String(200), default="")
    module = db.Column(db.String(40), default="general")


class RolePermission(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    role_id = db.Column(db.Integer, db.ForeignKey("role.id"), nullable=False, index=True)
    permission_id = db.Column(db.Integer, db.ForeignKey("permission.id"), nullable=False, index=True)
    permission = db.relationship("Permission")
    __table_args__ = (db.UniqueConstraint("role_id", "permission_id", name="uq_role_perm"),)


# ---------------- Multi-Tenancy: Companies, Stores & Memberships ----------------
class Company(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    slug = db.Column(db.String(80), unique=True, nullable=False, index=True)
    business_type = db.Column(db.String(60), default="Retailer")
    registration_number = db.Column(db.String(80), default="")
    email = db.Column(db.String(120), default="")
    phone = db.Column(db.String(30), default="")
    address = db.Column(db.String(250), default="")
    city = db.Column(db.String(80), default="")
    state = db.Column(db.String(80), default="")
    country = db.Column(db.String(80), default="India")
    logo_file = db.Column(db.String(120), default="")
    brand_color = db.Column(db.String(20), default="#4f46e5")
    status = db.Column(db.String(20), default="active", index=True)  # active | suspended
    settings_json = db.Column(db.Text, default="{}")
    created_by_id = db.Column(db.Integer)
    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    stores = db.relationship("Store", backref="company", cascade="all, delete-orphan")
    memberships = db.relationship("CompanyMembership", backref="company", cascade="all, delete-orphan")
    policies = db.relationship("WarrantyPolicy", backref="company", cascade="all, delete-orphan")
    service_centres = db.relationship("ServiceCentre", backref="company", cascade="all, delete-orphan")

    @property
    def is_active(self):
        return self.status == "active"

    @property
    def settings(self):
        try:
            return json.loads(self.settings_json or "{}")
        except (ValueError, TypeError):
            return {}

    def set_settings(self, data):
        self.settings_json = json.dumps(data or {})

    def to_dict(self):
        return {
            "id": self.id,
            "name": self.name,
            "slug": self.slug,
            "business_type": self.business_type,
            "email": self.email,
            "phone": self.phone,
            "city": self.city,
            "state": self.state,
            "country": self.country,
            "brand_color": self.brand_color,
            "status": self.status,
            "has_logo": bool(self.logo_file),
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class Store(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(db.Integer, db.ForeignKey("company.id"), nullable=False, index=True)
    name = db.Column(db.String(120), nullable=False)
    code = db.Column(db.String(40), nullable=False)
    city = db.Column(db.String(80), default="")
    state = db.Column(db.String(80), default="")
    address = db.Column(db.String(250), default="")
    phone = db.Column(db.String(30), default="")
    email = db.Column(db.String(120), default="")
    manager_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True, index=True)
    active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    manager = db.relationship("User", foreign_keys=[manager_user_id])
    __table_args__ = (db.UniqueConstraint("company_id", "code", name="uq_store_company_code"),)


class CompanyMembership(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    company_id = db.Column(db.Integer, db.ForeignKey("company.id"), nullable=False, index=True)
    store_id = db.Column(db.Integer, db.ForeignKey("store.id"), nullable=True, index=True)
    role_name = db.Column(db.String(40), nullable=False, default=ROLE_CUSTOMER, index=True)
    title = db.Column(db.String(80), default="")
    active = db.Column(db.Boolean, default=True)
    invited_by_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    joined_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    store = db.relationship("Store", foreign_keys=[store_id])
    __table_args__ = (db.UniqueConstraint("user_id", "company_id", name="uq_user_company_membership"),)


class CustomerProfile(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    company_id = db.Column(db.Integer, db.ForeignKey("company.id"), nullable=True, index=True)
    phone = db.Column(db.String(30), default="")
    address = db.Column(db.String(250), default="")
    city = db.Column(db.String(80), default="")
    state = db.Column(db.String(80), default="")
    postal_code = db.Column(db.String(20), default="")
    loyalty_tier = db.Column(db.String(30), default="Standard")
    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    user = db.relationship("User", foreign_keys=[user_id])


class SubscriptionPlan(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(40), unique=True, nullable=False)
    name = db.Column(db.String(80), nullable=False)
    max_users = db.Column(db.Integer, default=25)
    max_products = db.Column(db.Integer, default=5000)
    max_service_centres = db.Column(db.Integer, default=10)
    monthly_price = db.Column(db.Float, default=0.0)
    features_json = db.Column(db.Text, default="{}")
    active = db.Column(db.Boolean, default=True)


class CompanySubscription(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(db.Integer, db.ForeignKey("company.id"), nullable=False, index=True)
    plan_id = db.Column(db.Integer, db.ForeignKey("subscription_plan.id"), nullable=False)
    status = db.Column(db.String(20), default="active")
    started_at = db.Column(db.DateTime, default=utcnow)
    expires_at = db.Column(db.DateTime)
    plan = db.relationship("SubscriptionPlan")


class WebhookSubscription(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(db.Integer, db.ForeignKey("company.id"), nullable=False, index=True)
    target_url = db.Column(db.String(255), nullable=False)
    events = db.Column(db.String(255), default="claim.updated,repair.completed")
    secret_hash = db.Column(db.String(128), default="")
    active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=utcnow)


# ---------------- Products, Policies, Coverages & Receipts ----------------
class WarrantyPolicy(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(db.Integer, db.ForeignKey("company.id"), nullable=False, index=True)
    name = db.Column(db.String(120), nullable=False)
    category = db.Column(db.String(40), default="Electronics")
    coverage_type = db.Column(db.String(30), default="manufacturer")  # manufacturer | extended | component | amc
    duration_months = db.Column(db.Integer, default=12)
    is_transferable = db.Column(db.Boolean, default=True)
    max_transfers = db.Column(db.Integer, default=2)
    exclusions = db.Column(db.Text, default="Physical impact, unauthorized repair, liquid submersion unless covered.")
    terms_text = db.Column(db.Text, default="")
    active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)


class Item(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    company_id = db.Column(db.Integer, db.ForeignKey("company.id"), nullable=True, index=True)
    store_id = db.Column(db.Integer, db.ForeignKey("store.id"), nullable=True, index=True)
    warranty_policy_id = db.Column(db.Integer, db.ForeignKey("warranty_policy.id"), nullable=True)

    file = db.Column(db.String(120))
    product = db.Column(db.String(120), default="")
    brand = db.Column(db.String(80), default="")
    manufacturer = db.Column(db.String(80), default="")
    model_number = db.Column(db.String(80), default="")
    store = db.Column(db.String(120), default="")
    invoice_number = db.Column(db.String(80), default="")
    purchase_date = db.Column(db.Date)
    registration_date = db.Column(db.Date, default=date.today)
    amount = db.Column(db.Float)
    serial = db.Column(db.String(80), default="", index=True)
    imei = db.Column(db.String(40), default="", index=True)
    warranty_months = db.Column(db.Integer, default=12)
    category = db.Column(db.String(30), default="Others")
    notes = db.Column(db.Text, default="")
    ocr_text = db.Column(db.Text, default="")
    reminded = db.Column(db.Boolean, default=False)
    is_transferable = db.Column(db.Boolean, default=True)
    soft_deleted = db.Column(db.Boolean, default=False, index=True)
    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    company = db.relationship("Company", foreign_keys=[company_id])
    store_ref = db.relationship("Store", foreign_keys=[store_id])
    warranty_policy = db.relationship("WarrantyPolicy", foreign_keys=[warranty_policy_id])
    claims = db.relationship(
        "Claim",
        backref="item",
        cascade="all, delete-orphan",
        order_by="Claim.claim_date.desc(), Claim.id.desc()",
    )
    coverages = db.relationship(
        "WarrantyCoverage",
        backref="item",
        cascade="all, delete-orphan",
        order_by="WarrantyCoverage.id.asc()",
    )
    receipts = db.relationship("Receipt", backref="item", cascade="all, delete-orphan")
    service_history = db.relationship(
        "ServiceHistory",
        backref="item",
        cascade="all, delete-orphan",
        order_by="ServiceHistory.service_date.desc()",
    )
    ownership_history = db.relationship(
        "ProductOwnershipHistory",
        backref="item",
        cascade="all, delete-orphan",
        order_by="ProductOwnershipHistory.transferred_at.desc()",
    )

    @property
    def title(self):
        return self.product or self.store or f"Item #{self.id}"

    @property
    def expiry_date(self):
        if self.coverages:
            dates = [c.expiry_date for c in self.coverages if c.active and c.expiry_date]
            if dates:
                return max(dates)
        if not self.purchase_date:
            return None
        return add_months(self.purchase_date, self.warranty_months or 0)

    @property
    def days_left(self):
        return None if not self.expiry_date else (self.expiry_date - date.today()).days

    @property
    def progress(self):
        """Percent of the warranty period already used (0-100)."""
        if not self.purchase_date or (not self.warranty_months and not self.coverages):
            return None
        exp = self.expiry_date
        if not exp:
            return None
        total = (exp - self.purchase_date).days
        used = (date.today() - self.purchase_date).days
        return 100 if total <= 0 else max(0, min(100, round(used * 100 / total)))

    @property
    def status(self):
        d = self.days_left
        if d is None:
            return "Unknown"
        return "Expired" if d < 0 else "Expiring Soon" if d <= SOON_DAYS else "Active"

    @property
    def has_active_warranty(self):
        d = self.days_left
        return d is not None and d >= 0

    def to_dict(self):
        return {
            "id": self.id,
            "user_id": self.user_id,
            "company_id": self.company_id,
            "store_id": self.store_id,
            "product": self.product,
            "brand": self.brand,
            "manufacturer": self.manufacturer,
            "model_number": self.model_number,
            "store": self.store,
            "invoice_number": self.invoice_number,
            "category": self.category,
            "serial": self.serial,
            "imei": self.imei,
            "notes": self.notes,
            "purchase_date": self.purchase_date.isoformat() if self.purchase_date else None,
            "registration_date": self.registration_date.isoformat() if self.registration_date else None,
            "amount": self.amount,
            "warranty_months": self.warranty_months,
            "expiry_date": self.expiry_date.isoformat() if self.expiry_date else None,
            "days_left": self.days_left,
            "status": self.status,
            "progress": self.progress,
            "has_file": bool(self.file),
            "is_transferable": self.is_transferable,
            "coverages": [c.to_dict() for c in self.coverages],
            "claims": [
                {
                    "id": c.id,
                    "claim_number": c.claim_number,
                    "date": c.claim_date.isoformat() if c.claim_date else None,
                    "issue": c.issue,
                    "status": c.status,
                }
                for c in self.claims
            ],
        }


class WarrantyCoverage(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    item_id = db.Column(db.Integer, db.ForeignKey("item.id"), nullable=False, index=True)
    policy_id = db.Column(db.Integer, db.ForeignKey("warranty_policy.id"), nullable=True)
    coverage_type = db.Column(db.String(30), default="manufacturer")  # manufacturer | extended | component | amc
    title = db.Column(db.String(120), nullable=False)
    component_name = db.Column(db.String(80), default="")
    start_date = db.Column(db.Date, nullable=False, default=date.today)
    duration_months = db.Column(db.Integer, nullable=False, default=12)
    is_transferable = db.Column(db.Boolean, default=True)
    exclusions = db.Column(db.Text, default="")
    document_file = db.Column(db.String(120), default="")
    active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=utcnow)

    @property
    def expiry_date(self):
        if not self.start_date:
            return None
        return add_months(self.start_date, self.duration_months or 0)

    @property
    def days_left(self):
        return None if not self.expiry_date else (self.expiry_date - date.today()).days

    @property
    def status(self):
        d = self.days_left
        if d is None:
            return "Unknown"
        return "Expired" if d < 0 else "Expiring Soon" if d <= SOON_DAYS else "Active"

    def to_dict(self):
        return {
            "id": self.id,
            "coverage_type": self.coverage_type,
            "title": self.title,
            "component_name": self.component_name,
            "start_date": self.start_date.isoformat() if self.start_date else None,
            "duration_months": self.duration_months,
            "expiry_date": self.expiry_date.isoformat() if self.expiry_date else None,
            "days_left": self.days_left,
            "status": self.status,
            "is_transferable": self.is_transferable,
            "exclusions": self.exclusions,
        }


class Receipt(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    item_id = db.Column(db.Integer, db.ForeignKey("item.id"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    company_id = db.Column(db.Integer, db.ForeignKey("company.id"), nullable=True, index=True)
    file_name = db.Column(db.String(120), nullable=False)
    original_filename = db.Column(db.String(200), default="")
    mime_type = db.Column(db.String(80), default="")
    file_size = db.Column(db.Integer, default=0)
    sha256_hash = db.Column(db.String(64), default="")
    ocr_raw_text = db.Column(db.Text, default="")
    extracted_json = db.Column(db.Text, default="{}")
    verified = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=utcnow)


# ---------------- Advanced Warranty Claim Workflow ----------------
class Claim(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    claim_number = db.Column(db.String(32), unique=True, nullable=True, index=True)
    item_id = db.Column(db.Integer, db.ForeignKey("item.id"), nullable=False, index=True)
    company_id = db.Column(db.Integer, db.ForeignKey("company.id"), nullable=True, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True, index=True)
    coverage_id = db.Column(db.Integer, db.ForeignKey("warranty_coverage.id"), nullable=True)

    claim_date = db.Column(db.Date, default=date.today)
    issue_category = db.Column(db.String(60), default="Hardware Defect")
    issue = db.Column(db.String(500), nullable=False)
    status = db.Column(db.String(40), default="SUBMITTED", index=True)
    priority = db.Column(db.String(20), default="Normal")  # Low | Normal | High | Urgent

    verification_notes = db.Column(db.Text, default="")
    warranty_valid_at_submission = db.Column(db.Boolean, default=True)
    duplicate_flagged = db.Column(db.Boolean, default=False)

    assigned_agent_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True, index=True)
    assigned_technician_id = db.Column(db.Integer, db.ForeignKey("technician_profile.id"), nullable=True, index=True)
    service_centre_id = db.Column(db.Integer, db.ForeignKey("service_centre.id"), nullable=True, index=True)

    approval_remarks = db.Column(db.Text, default="")
    approved_by_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    approved_at = db.Column(db.DateTime)

    rejection_reason = db.Column(db.Text, default="")
    rejected_by_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    rejected_at = db.Column(db.DateTime)

    escalated = db.Column(db.Boolean, default=False)
    escalation_reason = db.Column(db.String(250), default="")
    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    company = db.relationship("Company", foreign_keys=[company_id])
    claimant = db.relationship("User", foreign_keys=[user_id])
    coverage = db.relationship("WarrantyCoverage", foreign_keys=[coverage_id])
    assigned_agent = db.relationship("User", foreign_keys=[assigned_agent_id])
    service_centre = db.relationship("ServiceCentre", foreign_keys=[service_centre_id])
    documents = db.relationship("ClaimDocument", backref="claim", cascade="all, delete-orphan")
    history = db.relationship(
        "ClaimHistory",
        backref="claim",
        cascade="all, delete-orphan",
        order_by="ClaimHistory.created_at.asc(), ClaimHistory.id.asc()",
    )
    damage_assessments = db.relationship(
        "DamageAssessment",
        backref="claim",
        cascade="all, delete-orphan",
        order_by="DamageAssessment.created_at.desc()",
    )

    @property
    def ref(self):
        return self.claim_number or f"CLM-{self.id:05d}"

    def to_dict(self):
        return {
            "id": self.id,
            "claim_number": self.ref,
            "item_id": self.item_id,
            "company_id": self.company_id,
            "user_id": self.user_id,
            "coverage_id": self.coverage_id,
            "claim_date": self.claim_date.isoformat() if self.claim_date else None,
            "issue_category": self.issue_category,
            "issue": self.issue,
            "status": self.status,
            "priority": self.priority,
            "warranty_valid_at_submission": self.warranty_valid_at_submission,
            "service_centre_id": self.service_centre_id,
            "assigned_technician_id": self.assigned_technician_id,
            "rejection_reason": self.rejection_reason,
            "approval_remarks": self.approval_remarks,
            "escalated": self.escalated,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


class ClaimDocument(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    claim_id = db.Column(db.Integer, db.ForeignKey("claim.id"), nullable=False, index=True)
    uploaded_by_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    doc_type = db.Column(db.String(30), default="damage_photo")  # damage_photo | invoice | technical_report
    file_name = db.Column(db.String(160), nullable=False)
    original_filename = db.Column(db.String(200), default="")
    mime_type = db.Column(db.String(80), default="")
    file_size = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=utcnow)


class ClaimHistory(db.Model):
    """Immutable claim workflow audit trail."""
    id = db.Column(db.Integer, primary_key=True)
    claim_id = db.Column(db.Integer, db.ForeignKey("claim.id"), nullable=False, index=True)
    actor_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    from_status = db.Column(db.String(40), default="")
    to_status = db.Column(db.String(40), nullable=False)
    action = db.Column(db.String(60), nullable=False)
    remarks = db.Column(db.Text, default="")
    metadata_json = db.Column(db.Text, default="{}")
    created_at = db.Column(db.DateTime, default=utcnow, index=True)

    actor = db.relationship("User", foreign_keys=[actor_id])


# ---------------- AI Damage Assessment ----------------
class DamageAssessment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    claim_id = db.Column(db.Integer, db.ForeignKey("claim.id"), nullable=False, index=True)
    claim_document_id = db.Column(db.Integer, db.ForeignKey("claim_document.id"), nullable=True)
    item_id = db.Column(db.Integer, db.ForeignKey("item.id"), nullable=False, index=True)
    company_id = db.Column(db.Integer, db.ForeignKey("company.id"), nullable=True, index=True)
    image_file = db.Column(db.String(160), nullable=False)

    model_name = db.Column(db.String(80), default="OpenCV-Structural-Inspector")
    model_version = db.Column(db.String(40), default="1.0.0-cv")
    execution_mode = db.Column(db.String(30), default="local_cv")  # local_cv | onnx | demo

    image_quality_score = db.Column(db.Float, default=0.0)
    quality_passed = db.Column(db.Boolean, default=False)
    quality_notes = db.Column(db.String(250), default="")

    predicted_category = db.Column(db.String(80), default="Other Visible Damage")
    confidence_score = db.Column(db.Float, default=0.0)
    uncertainty_score = db.Column(db.Float, default=1.0)
    scores_json = db.Column(db.Text, default="{}")
    summary = db.Column(db.Text, default="")

    status = db.Column(db.String(30), default="completed")  # pending | completed | failed | reviewed
    error_message = db.Column(db.String(250), default="")

    reviewer_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    reviewer_category = db.Column(db.String(80), default="")
    reviewer_notes = db.Column(db.Text, default="")
    reviewed_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=utcnow)

    reviewer = db.relationship("User", foreign_keys=[reviewer_id])

    @property
    def scores(self):
        try:
            return json.loads(self.scores_json or "{}")
        except (ValueError, TypeError):
            return {}

    def to_dict(self):
        return {
            "id": self.id,
            "claim_id": self.claim_id,
            "item_id": self.item_id,
            "model_name": self.model_name,
            "model_version": self.model_version,
            "execution_mode": self.execution_mode,
            "image_quality_score": self.image_quality_score,
            "quality_passed": self.quality_passed,
            "quality_notes": self.quality_notes,
            "predicted_category": self.predicted_category,
            "confidence_score": self.confidence_score,
            "uncertainty_score": self.uncertainty_score,
            "scores": self.scores,
            "summary": self.summary,
            "status": self.status,
            "error_message": self.error_message,
            "reviewer_id": self.reviewer_id,
            "reviewer_category": self.reviewer_category,
            "reviewer_notes": self.reviewer_notes,
            "reviewed_at": self.reviewed_at.isoformat() if self.reviewed_at else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


# ---------------- Service Centre & Repair Management ----------------
class ServiceCentre(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(db.Integer, db.ForeignKey("company.id"), nullable=False, index=True)
    name = db.Column(db.String(120), nullable=False)
    registration_number = db.Column(db.String(80), default="")
    contact_person = db.Column(db.String(80), default="")
    email = db.Column(db.String(120), default="")
    phone = db.Column(db.String(30), default="")
    address = db.Column(db.String(250), default="")
    city = db.Column(db.String(80), default="", index=True)
    state = db.Column(db.String(80), default="")
    pin_code = db.Column(db.String(20), default="")
    supported_categories = db.Column(db.String(250), default="Electronics,Appliances")
    operating_hours = db.Column(db.String(120), default="09:00-18:00 Mon-Sat")
    status = db.Column(db.String(20), default="active", index=True)  # active | inactive | suspended
    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    brands = db.relationship("ServiceCentreBrand", backref="service_centre", cascade="all, delete-orphan")
    technicians = db.relationship("TechnicianProfile", backref="service_centre", cascade="all, delete-orphan")
    appointments = db.relationship("ServiceAppointment", backref="service_centre", cascade="all, delete-orphan")

    def to_dict(self):
        return {
            "id": self.id,
            "company_id": self.company_id,
            "name": self.name,
            "registration_number": self.registration_number,
            "contact_person": self.contact_person,
            "email": self.email,
            "phone": self.phone,
            "address": self.address,
            "city": self.city,
            "state": self.state,
            "pin_code": self.pin_code,
            "supported_categories": self.supported_categories,
            "supported_brands": [b.brand_name for b in self.brands],
            "operating_hours": self.operating_hours,
            "status": self.status,
        }


class ServiceCentreBrand(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    service_centre_id = db.Column(db.Integer, db.ForeignKey("service_centre.id"), nullable=False, index=True)
    brand_name = db.Column(db.String(80), nullable=False)
    __table_args__ = (db.UniqueConstraint("service_centre_id", "brand_name", name="uq_sc_brand"),)


class TechnicianProfile(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    company_id = db.Column(db.Integer, db.ForeignKey("company.id"), nullable=False, index=True)
    service_centre_id = db.Column(db.Integer, db.ForeignKey("service_centre.id"), nullable=False, index=True)
    employee_code = db.Column(db.String(40), default="")
    specialization = db.Column(db.String(120), default="General Hardware & Appliances")
    supported_brands = db.Column(db.String(250), default="")
    available = db.Column(db.Boolean, default=True)
    max_daily_jobs = db.Column(db.Integer, default=6)
    active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=utcnow)

    user = db.relationship("User", foreign_keys=[user_id])
    skills = db.relationship("TechnicianSkill", backref="technician", cascade="all, delete-orphan")


class TechnicianSkill(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    technician_id = db.Column(db.Integer, db.ForeignKey("technician_profile.id"), nullable=False, index=True)
    skill_name = db.Column(db.String(80), nullable=False)
    certification = db.Column(db.String(120), default="")


class ServiceAppointment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    appointment_ref = db.Column(db.String(32), unique=True, nullable=True, index=True)
    company_id = db.Column(db.Integer, db.ForeignKey("company.id"), nullable=False, index=True)
    service_centre_id = db.Column(db.Integer, db.ForeignKey("service_centre.id"), nullable=False, index=True)
    claim_id = db.Column(db.Integer, db.ForeignKey("claim.id"), nullable=True, index=True)
    item_id = db.Column(db.Integer, db.ForeignKey("item.id"), nullable=False, index=True)
    customer_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    technician_id = db.Column(db.Integer, db.ForeignKey("technician_profile.id"), nullable=True, index=True)

    appointment_date = db.Column(db.Date, nullable=False, index=True)
    slot_start = db.Column(db.String(10), nullable=False)  # e.g. "10:00"
    slot_end = db.Column(db.String(10), nullable=False)    # e.g. "11:00"
    # Active lock key prevents double-booking of a technician slot at DB level; NULL when cancelled
    active_slot_key = db.Column(db.String(120), unique=True, nullable=True)

    service_type = db.Column(db.String(80), default="In-Centre Diagnostics & Repair")
    problem_description = db.Column(db.Text, default="")
    supporting_photo = db.Column(db.String(160), default="")
    status = db.Column(
        db.String(30),
        default="scheduled",
        index=True,
    )  # scheduled | confirmed | rescheduled | in_progress | completed | cancelled
    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    item = db.relationship("Item", foreign_keys=[item_id])
    customer = db.relationship("User", foreign_keys=[customer_id])
    technician = db.relationship("TechnicianProfile", foreign_keys=[technician_id])
    claim = db.relationship("Claim", foreign_keys=[claim_id])

    def to_dict(self):
        return {
            "id": self.id,
            "appointment_ref": self.appointment_ref or f"APT-{self.id:05d}",
            "company_id": self.company_id,
            "service_centre_id": self.service_centre_id,
            "claim_id": self.claim_id,
            "item_id": self.item_id,
            "customer_id": self.customer_id,
            "technician_id": self.technician_id,
            "appointment_date": self.appointment_date.isoformat() if self.appointment_date else None,
            "slot_start": self.slot_start,
            "slot_end": self.slot_end,
            "service_type": self.service_type,
            "problem_description": self.problem_description,
            "status": self.status,
        }


class TechnicianAssignment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    claim_id = db.Column(db.Integer, db.ForeignKey("claim.id"), nullable=False, index=True)
    service_centre_id = db.Column(db.Integer, db.ForeignKey("service_centre.id"), nullable=False)
    technician_id = db.Column(db.Integer, db.ForeignKey("technician_profile.id"), nullable=False, index=True)
    assigned_by_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    status = db.Column(db.String(30), default="assigned")  # assigned | accepted | in_progress | completed | reassigned
    notes = db.Column(db.Text, default="")
    assigned_at = db.Column(db.DateTime, default=utcnow)

    claim = db.relationship("Claim", foreign_keys=[claim_id])
    technician = db.relationship("TechnicianProfile", foreign_keys=[technician_id])


class RepairRecord(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    claim_id = db.Column(db.Integer, db.ForeignKey("claim.id"), nullable=True, index=True)
    appointment_id = db.Column(db.Integer, db.ForeignKey("service_appointment.id"), nullable=True)
    item_id = db.Column(db.Integer, db.ForeignKey("item.id"), nullable=False, index=True)
    company_id = db.Column(db.Integer, db.ForeignKey("company.id"), nullable=False, index=True)
    service_centre_id = db.Column(db.Integer, db.ForeignKey("service_centre.id"), nullable=False)
    technician_id = db.Column(db.Integer, db.ForeignKey("technician_profile.id"), nullable=False, index=True)

    diagnosis = db.Column(db.Text, default="")
    repair_performed = db.Column(db.Text, default="")
    parts_replaced = db.Column(db.String(250), default="")
    repair_cost = db.Column(db.Float, default=0.0)
    remarks = db.Column(db.Text, default="")
    photos_json = db.Column(db.Text, default="[]")
    status = db.Column(db.String(30), default="in_progress")  # in_progress | waiting_for_parts | completed
    started_at = db.Column(db.DateTime, default=utcnow)
    completed_at = db.Column(db.DateTime)

    @property
    def photos(self):
        try:
            return json.loads(self.photos_json or "[]")
        except (ValueError, TypeError):
            return []


class ServiceHistory(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    item_id = db.Column(db.Integer, db.ForeignKey("item.id"), nullable=False, index=True)
    company_id = db.Column(db.Integer, db.ForeignKey("company.id"), nullable=True, index=True)
    claim_id = db.Column(db.Integer, db.ForeignKey("claim.id"), nullable=True)
    repair_record_id = db.Column(db.Integer, db.ForeignKey("repair_record.id"), nullable=True)
    service_centre_id = db.Column(db.Integer, db.ForeignKey("service_centre.id"), nullable=True)
    technician_id = db.Column(db.Integer, db.ForeignKey("technician_profile.id"), nullable=True)

    service_date = db.Column(db.Date, default=date.today)
    reported_issue = db.Column(db.Text, default="")
    diagnosis = db.Column(db.Text, default="")
    repair_performed = db.Column(db.Text, default="")
    parts_replaced = db.Column(db.String(250), default="")
    repair_cost = db.Column(db.Float, default=0.0)
    photos_json = db.Column(db.Text, default="[]")
    completion_date = db.Column(db.Date)
    customer_rating = db.Column(db.Integer)
    customer_feedback = db.Column(db.Text, default="")
    created_at = db.Column(db.DateTime, default=utcnow)

    service_centre = db.relationship("ServiceCentre", foreign_keys=[service_centre_id])
    technician = db.relationship("TechnicianProfile", foreign_keys=[technician_id])


# ---------------- Product Ownership Transfer ----------------
class OwnershipTransfer(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    transfer_ref = db.Column(db.String(32), unique=True, nullable=False, default=lambda: f"TRF-{uuid.uuid4().hex[:8].upper()}")
    item_id = db.Column(db.Integer, db.ForeignKey("item.id"), nullable=False, index=True)
    company_id = db.Column(db.Integer, db.ForeignKey("company.id"), nullable=True, index=True)
    from_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    to_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True, index=True)
    to_email = db.Column(db.String(120), nullable=False, index=True)

    token_hash = db.Column(db.String(128), nullable=False)
    otp_hash = db.Column(db.String(128), nullable=False)
    otp_attempts = db.Column(db.Integer, default=0)

    status = db.Column(
        db.String(20),
        default="pending",
        index=True,
    )  # pending | verified | accepted | rejected | cancelled | expired
    verification_status = db.Column(db.String(20), default="unverified")  # unverified | verified | failed
    acceptance_status = db.Column(db.String(20), default="pending")  # pending | accepted | rejected
    rejection_reason = db.Column(db.String(250), default="")
    notes = db.Column(db.String(250), default="")

    expires_at = db.Column(db.DateTime, nullable=False)
    verified_at = db.Column(db.DateTime)
    completed_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=utcnow)

    item = db.relationship("Item", foreign_keys=[item_id])
    from_user = db.relationship("User", foreign_keys=[from_user_id])
    to_user = db.relationship("User", foreign_keys=[to_user_id])

    def to_dict(self):
        return {
            "id": self.id,
            "transfer_ref": self.transfer_ref,
            "item_id": self.item_id,
            "from_user_id": self.from_user_id,
            "to_user_id": self.to_user_id,
            "to_email": self.to_email,
            "status": self.status,
            "verification_status": self.verification_status,
            "acceptance_status": self.acceptance_status,
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
            "verified_at": self.verified_at.isoformat() if self.verified_at else None,
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class ProductOwnershipHistory(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    item_id = db.Column(db.Integer, db.ForeignKey("item.id"), nullable=False, index=True)
    transfer_id = db.Column(db.Integer, db.ForeignKey("ownership_transfer.id"), nullable=True)
    from_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    to_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    notes = db.Column(db.String(250), default="")
    transferred_at = db.Column(db.DateTime, default=utcnow)

    from_user = db.relationship("User", foreign_keys=[from_user_id])
    to_user = db.relationship("User", foreign_keys=[to_user_id])


# ---------------- Notifications, Security & Audit ----------------
class Notification(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    company_id = db.Column(db.Integer, db.ForeignKey("company.id"), nullable=True, index=True)
    event_type = db.Column(db.String(60), nullable=False, index=True)
    title = db.Column(db.String(160), nullable=False)
    message = db.Column(db.Text, nullable=False)
    link_url = db.Column(db.String(250), default="")
    channel = db.Column(db.String(20), default="in_app")  # in_app | email | both
    delivery_status = db.Column(db.String(20), default="delivered")  # pending | delivered | failed
    retry_count = db.Column(db.Integer, default=0)
    error_message = db.Column(db.String(250), default="")
    is_read = db.Column(db.Boolean, default=False, index=True)
    read_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=utcnow, index=True)

    def to_dict(self):
        return {
            "id": self.id,
            "event_type": self.event_type,
            "title": self.title,
            "message": self.message,
            "link_url": self.link_url,
            "channel": self.channel,
            "delivery_status": self.delivery_status,
            "is_read": self.is_read,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class RevokedToken(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    jti = db.Column(db.String(64), unique=True, nullable=False, index=True)
    user_id = db.Column(db.Integer, nullable=False, index=True)
    token_type = db.Column(db.String(20), default="access")
    revoked_at = db.Column(db.DateTime, default=utcnow)
    expires_at = db.Column(db.DateTime)


class AuditLog(db.Model):
    """Who did what, when, from where (security and compliance trail)."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, index=True)
    company_id = db.Column(db.Integer, index=True)
    action = db.Column(db.String(60), index=True)
    entity_type = db.Column(db.String(40), default="")
    entity_id = db.Column(db.Integer)
    detail = db.Column(db.String(250), default="")
    ip = db.Column(db.String(45))
    created_at = db.Column(db.DateTime, default=utcnow, index=True)
