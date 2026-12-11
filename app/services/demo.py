"""Realistic Enterprise 2.0 demo data (development-only seeding)."""
from datetime import date, timedelta
import os
from flask import current_app
from .. import db
from ..models import (
    Claim,
    ClaimHistory,
    Company,
    CompanyMembership,
    CustomerProfile,
    Item,
    Notification,
    OwnershipTransfer,
    ROLE_COMPANY_ADMIN,
    ROLE_CUSTOMER,
    ROLE_SERVICE_TECHNICIAN,
    ROLE_STORE_MANAGER,
    ROLE_SUPER_ADMIN,
    ROLE_SUPPORT_AGENT,
    RepairRecord,
    ServiceAppointment,
    ServiceCentre,
    ServiceCentreBrand,
    ServiceHistory,
    Store,
    TechnicianProfile,
    TechnicianSkill,
    User,
    WarrantyCoverage,
    WarrantyPolicy,
    utcnow,
)
from .rbac import seed_rbac
from .security import generate_token, hash_secret

DEMO_EMAIL, DEMO_PASSWORD = "demo@vault.com", "Demo@123"
# name, brand, store, category, days since purchase, amount, warranty months, serial
ROWS = [
    ("Samsung Refrigerator RT28T3122S8", "Samsung", "Apex Flagship Store", "Appliances", 300, 29488.20, 24, "SN8842KD91"),
    ("Apple iPhone 15 128GB", "Apple", "Apex Flagship Store", "Electronics", 340, 79900.00, 12, "F2LXK9QW1"),
    ("Dell Inspiron 15 Laptop", "Dell", "Apex Tech Hub", "Electronics", 95, 58990.00, 12, "DLL7QX2M4"),
    ("LG 1.5 Ton Split AC", "LG", "HomeSphere Central", "Appliances", 520, 41990.00, 12, "LG-AC-88213"),
    ("Sony WH-1000XM5 Headphones", "Sony", "VoltStream Hub", "Electronics", 210, 29990.00, 12, "S01-4418ZZ7"),
    ("IFB Front Load Washing Machine", "IFB", "HomeSphere Central", "Appliances", 150, 34500.00, 36, "IFB-9921-X"),
    ("Samsung 55in 4K Smart TV", "Samsung", "Apex Flagship Store", "Electronics", 700, 52990.00, 24, "TV55-77120"),
    ("Philips Air Fryer HD9200", "Philips", "HomeSphere West", "Appliances", 60, 6995.00, 24, "PH-AF-3321"),
    ("Wakefit Orthopedic Mattress", "Wakefit", "Wakefit", "Furniture", 400, 18900.00, 120, "WKF-OR-5530"),
    ("Canon EOS 200D Camera", "Canon", "VoltStream Hub", "Electronics", 780, 45990.00, 12, "CN200D-4471"),
    ("Havells Ceiling Fan", "Havells", "Local Electricals", "Appliances", 30, 3250.00, 24, "HV-CF-1190"),
    ("Bosch Cordless Drill GSR 120", "Bosch", "Industrybuying", "Tools", 330, 5490.00, 12, "BSH-GSR-7742"),
    ("Honda Activa 6G", "Honda", "Honda Showroom", "Vehicles", 240, 84500.00, 36, "HA6G-MH12-0042"),
    ("Kent Grand Water Purifier", "Kent", "HomeSphere Central", "Appliances", 560, 17500.00, 12, "KENT-GR-6620"),
]


def _get_or_create_user(name, email, password, role=ROLE_CUSTOMER, company_id=None):
    u = User.query.filter_by(email=email.lower()).first()
    if not u:
        u = User(name=name, email=email.lower(), role=role, active_company_id=company_id)
        u.set_password(password)
        db.session.add(u)
        db.session.flush()
    return u


def seed_demo():
    if os.environ.get("FLASK_ENV") == "production" and not current_app.config.get("TESTING"):
        return False
    if User.query.filter_by(email=DEMO_EMAIL).first():
        return False

    seed_rbac()
    today = date.today()

    # Super Admin
    admin_u = User.query.filter(User.role.in_(["admin", ROLE_SUPER_ADMIN])).first()
    if not admin_u:
        admin_u = _get_or_create_user("Super Administrator", "admin@vault.com", "Admin@123", ROLE_SUPER_ADMIN)

    # 3 Independent Companies
    comp_a = Company(
        name="Apex Electronics Retail",
        slug="apex-electronics",
        business_type="Electronics Retailer",
        email="ops@apexelectronics.example",
        phone="+91-98200-11101",
        city="Mumbai",
        state="Maharashtra",
        brand_color="#4f46e5",
        status="active",
        created_by_id=admin_u.id,
    )
    comp_b = Company(
        name="VoltStream Distribution",
        slug="voltstream-distribution",
        business_type="Electronics Distributor",
        email="support@voltstream.example",
        phone="+91-98200-22202",
        city="Bengaluru",
        state="Karnataka",
        brand_color="#0891b2",
        status="active",
        created_by_id=admin_u.id,
    )
    comp_c = Company(
        name="HomeSphere Appliances",
        slug="homesphere-appliances",
        business_type="Home Appliance Retailer",
        email="care@homesphere.example",
        phone="+91-98200-33303",
        city="Pune",
        state="Maharashtra",
        brand_color="#059669",
        status="active",
        created_by_id=admin_u.id,
    )
    db.session.add_all([comp_a, comp_b, comp_c])
    db.session.flush()

    # Stores
    st_a1 = Store(company_id=comp_a.id, name="Apex Flagship Store", code="APX-MUM-01", city="Mumbai", state="Maharashtra")
    st_a2 = Store(company_id=comp_a.id, name="Apex Tech Hub", code="APX-MUM-02", city="Navi Mumbai", state="Maharashtra")
    st_b1 = Store(company_id=comp_b.id, name="VoltStream Hub", code="VLT-BLR-01", city="Bengaluru", state="Karnataka")
    st_c1 = Store(company_id=comp_c.id, name="HomeSphere Central", code="HSP-PUN-01", city="Pune", state="Maharashtra")
    st_c2 = Store(company_id=comp_c.id, name="HomeSphere West", code="HSP-PUN-02", city="Pune", state="Maharashtra")
    db.session.add_all([st_a1, st_a2, st_b1, st_c1, st_c2])
    db.session.flush()

    # Company Employees
    a_admin = _get_or_create_user("Aarav Mehta (Apex Admin)", "admin@apex.demo", "Demo@123", ROLE_COMPANY_ADMIN, comp_a.id)
    a_mgr = _get_or_create_user("Neha Kapoor (Store Mgr)", "manager@apex.demo", "Demo@123", ROLE_STORE_MANAGER, comp_a.id)
    a_sup = _get_or_create_user("Rohan Nair (Support)", "support@apex.demo", "Demo@123", ROLE_SUPPORT_AGENT, comp_a.id)
    a_tech = _get_or_create_user("Vikram Joshi (Technician)", "tech@apex.demo", "Demo@123", ROLE_SERVICE_TECHNICIAN, comp_a.id)

    b_admin = _get_or_create_user("Karan Verma (VoltStream Admin)", "admin@voltstream.demo", "Demo@123", ROLE_COMPANY_ADMIN, comp_b.id)
    c_admin = _get_or_create_user("Sneha Kulkarni (HomeSphere Admin)", "admin@homesphere.demo", "Demo@123", ROLE_COMPANY_ADMIN, comp_c.id)
    c_tech = _get_or_create_user("Manoj Deshmukh (HomeSphere Tech)", "tech@homesphere.demo", "Demo@123", ROLE_SERVICE_TECHNICIAN, comp_c.id)

    st_a1.manager_user_id = a_mgr.id

    # Customers
    demo_cust = _get_or_create_user("Demo Customer", DEMO_EMAIL, DEMO_PASSWORD, ROLE_CUSTOMER)
    cust_2 = _get_or_create_user("Priya Sharma", "priya@vault.demo", "Demo@123", ROLE_CUSTOMER)
    cust_3 = _get_or_create_user("Rahul Iyer", "rahul@vault.demo", "Demo@123", ROLE_CUSTOMER)

    memberships = [
        CompanyMembership(user_id=a_admin.id, company_id=comp_a.id, role_name=ROLE_COMPANY_ADMIN, title="VP Operations"),
        CompanyMembership(user_id=a_mgr.id, company_id=comp_a.id, store_id=st_a1.id, role_name=ROLE_STORE_MANAGER, title="Flagship Manager"),
        CompanyMembership(user_id=a_sup.id, company_id=comp_a.id, role_name=ROLE_SUPPORT_AGENT, title="Senior Warranty Analyst"),
        CompanyMembership(user_id=a_tech.id, company_id=comp_a.id, role_name=ROLE_SERVICE_TECHNICIAN, title="Lead Electronics Tech"),
        CompanyMembership(user_id=b_admin.id, company_id=comp_b.id, role_name=ROLE_COMPANY_ADMIN, title="Director"),
        CompanyMembership(user_id=c_admin.id, company_id=comp_c.id, role_name=ROLE_COMPANY_ADMIN, title="Operations Head"),
        CompanyMembership(user_id=c_tech.id, company_id=comp_c.id, role_name=ROLE_SERVICE_TECHNICIAN, title="Appliance Specialist"),
        CompanyMembership(user_id=demo_cust.id, company_id=comp_a.id, role_name=ROLE_CUSTOMER),
        CompanyMembership(user_id=demo_cust.id, company_id=comp_c.id, role_name=ROLE_CUSTOMER),
        CompanyMembership(user_id=cust_2.id, company_id=comp_a.id, role_name=ROLE_CUSTOMER),
        CompanyMembership(user_id=cust_3.id, company_id=comp_b.id, role_name=ROLE_CUSTOMER),
    ]
    db.session.add_all(memberships)
    db.session.add_all([
        CustomerProfile(user_id=demo_cust.id, company_id=comp_a.id, city="Mumbai", state="Maharashtra", loyalty_tier="Gold"),
        CustomerProfile(user_id=cust_2.id, company_id=comp_a.id, city="Mumbai", state="Maharashtra", loyalty_tier="Standard"),
    ])

    # Policies
    pol_a = WarrantyPolicy(company_id=comp_a.id, name="Apex Care 2-Year Electronics", category="Electronics", duration_months=24, is_transferable=True, max_transfers=2)
    pol_c = WarrantyPolicy(company_id=comp_c.id, name="HomeSphere Appliance Shield", category="Appliances", duration_months=24, is_transferable=True, max_transfers=2)
    db.session.add_all([pol_a, pol_c])
    db.session.flush()

    # Service Centres & Technicians
    sc_a = ServiceCentre(
        company_id=comp_a.id,
        name="Apex Authorised Care - Andheri",
        registration_number="SC-MUM-901",
        contact_person="Vikram Joshi",
        email="care.andheri@apex.demo",
        phone="+91-22-4012-8800",
        address="Plot 14, MIDC Marol",
        city="Mumbai",
        state="Maharashtra",
        pin_code="400093",
        supported_categories="Electronics,Appliances",
    )
    sc_b = ServiceCentre(
        company_id=comp_b.id,
        name="VoltStream Service Hub - Indiranagar",
        registration_number="SC-BLR-312",
        contact_person="Karan Verma",
        email="hub.blr@voltstream.demo",
        phone="+91-80-4112-7700",
        address="100 Feet Road, Indiranagar",
        city="Bengaluru",
        state="Karnataka",
        pin_code="560038",
        supported_categories="Electronics",
    )
    sc_c = ServiceCentre(
        company_id=comp_c.id,
        name="HomeSphere Care Centre - Kothrud",
        registration_number="SC-PUN-509",
        contact_person="Manoj Deshmukh",
        email="care.pun@homesphere.demo",
        phone="+91-20-2544-6600",
        address="Paud Road, Kothrud",
        city="Pune",
        state="Maharashtra",
        pin_code="411038",
        supported_categories="Appliances",
    )
    db.session.add_all([sc_a, sc_b, sc_c])
    db.session.flush()
    for sc, brands in ((sc_a, ["Samsung", "Apple", "Dell"]), (sc_b, ["Sony", "Canon"]), (sc_c, ["LG", "IFB", "Philips", "Kent"])):
        for b in brands:
            db.session.add(ServiceCentreBrand(service_centre_id=sc.id, brand_name=b))

    tp_a = TechnicianProfile(user_id=a_tech.id, company_id=comp_a.id, service_centre_id=sc_a.id,
                             employee_code="APX-T01", specialization="Laptops, Smartphones & Displays", supported_brands="Apple,Dell,Samsung")
    tp_c = TechnicianProfile(user_id=c_tech.id, company_id=comp_c.id, service_centre_id=sc_c.id,
                             employee_code="HSP-T01", specialization="Refrigeration, HVAC & Washers", supported_brands="LG,IFB,Kent")
    db.session.add_all([tp_a, tp_c])
    db.session.flush()
    db.session.add_all([
        TechnicianSkill(technician_id=tp_a.id, skill_name="Micro-soldering & Board Diagnostics", certification="Apple ACMT"),
        TechnicianSkill(technician_id=tp_c.id, skill_name="Inverter Compressor Repair", certification="HVAC Certified"),
    ])

    # Seed Demo Customer's 14 realistic items across companies & personal vault
    created_items = []
    for idx, (name, brand, store, cat, ago, amt, months, serial) in enumerate(ROWS):
        comp_id = comp_a.id if "Apex" in store else comp_b.id if "VoltStream" in store else comp_c.id if "HomeSphere" in store else None
        st_id = st_a1.id if store == "Apex Flagship Store" else st_a2.id if store == "Apex Tech Hub" else st_b1.id if store == "VoltStream Hub" else st_c1.id if store == "HomeSphere Central" else None
        pdate = today - timedelta(days=ago)
        it = Item(
            user_id=demo_cust.id,
            company_id=comp_id,
            store_id=st_id,
            warranty_policy_id=pol_a.id if comp_id == comp_a.id else pol_c.id if comp_id == comp_c.id else None,
            product=name,
            brand=brand,
            manufacturer=brand,
            model_number=serial[:6],
            store=store,
            invoice_number=f"INV-{abs(hash(name)) % 90000 + 10000}",
            category=cat,
            amount=amt,
            purchase_date=pdate,
            registration_date=pdate,
            warranty_months=months,
            serial=serial,
            notes=f"Invoice no: INV-{abs(hash(name)) % 90000 + 10000}",
        )
        db.session.add(it)
        db.session.flush()
        created_items.append(it)

        # Multi-warranty coverage examples
        db.session.add(
            WarrantyCoverage(
                item_id=it.id,
                coverage_type="manufacturer",
                title="Complete Product Warranty",
                start_date=pdate,
                duration_months=months,
                is_transferable=True,
            )
        )
        if brand == "Samsung" and "Refrigerator" in name:
            db.session.add(
                WarrantyCoverage(
                    item_id=it.id,
                    coverage_type="component",
                    title="Digital Inverter Compressor Warranty",
                    component_name="Compressor",
                    start_date=pdate,
                    duration_months=120,
                    is_transferable=True,
                )
            )
        if brand == "Dell":
            db.session.add(
                WarrantyCoverage(
                    item_id=it.id,
                    coverage_type="extended",
                    title="Apex Extended Care + AMC",
                    start_date=pdate,
                    duration_months=24,
                    is_transferable=True,
                )
            )

    # Extra company-specific items for Company B & Company A customers
    b_item = Item(
        user_id=cust_3.id,
        company_id=comp_b.id,
        store_id=st_b1.id,
        product="Sony Bravia 65 OLED TV",
        brand="Sony",
        store="VoltStream Hub",
        category="Electronics",
        purchase_date=today - timedelta(days=45),
        warranty_months=24,
        amount=149900.0,
        serial="SONY-OLED-9012",
    )
    a_item_priya = Item(
        user_id=cust_2.id,
        company_id=comp_a.id,
        store_id=st_a1.id,
        product="Apple MacBook Air M3",
        brand="Apple",
        store="Apex Flagship Store",
        category="Electronics",
        purchase_date=today - timedelta(days=30),
        warranty_months=12,
        amount=114900.0,
        serial="MBA-M3-8821",
    )
    db.session.add_all([b_item, a_item_priya])
    db.session.flush()

    # Claims in multiple workflow stages
    lg_ac = next(i for i in created_items if i.brand == "LG")
    dell = next(i for i in created_items if i.brand == "Dell")
    kent = next(i for i in created_items if i.brand == "Kent")
    iphone = next(i for i in created_items if "iPhone" in i.product)

    c1 = Claim(
        claim_number="CLM-DEMO-1001",
        item_id=dell.id,
        company_id=comp_a.id,
        user_id=demo_cust.id,
        issue_category="Battery / Power Failure",
        issue="Battery drains from 80% to 10% within 25 minutes",
        status="UNDER_DOCUMENT_REVIEW",
        priority="High",
        verification_notes="Ownership verified. Warranty active.",
    )
    c2 = Claim(
        claim_number="CLM-DEMO-1002",
        item_id=iphone.id,
        company_id=comp_a.id,
        user_id=demo_cust.id,
        issue_category="Screen / Display Damage",
        issue="Touch digitizer unresponsive along left edge",
        status="SERVICE_ASSIGNED",
        priority="Normal",
        service_centre_id=sc_a.id,
        assigned_technician_id=tp_a.id,
        approved_by_id=a_admin.id,
        approved_at=utcnow(),
    )
    c3 = Claim(
        claim_number="CLM-DEMO-1003",
        item_id=lg_ac.id,
        company_id=comp_c.id,
        user_id=demo_cust.id,
        issue_category="Hardware Defect",
        issue="Outdoor unit fan noise and weak cooling",
        status="REPAIR_IN_PROGRESS",
        priority="High",
        service_centre_id=sc_c.id,
        assigned_technician_id=tp_c.id,
        approved_by_id=c_admin.id,
        approved_at=utcnow(),
    )
    c4 = Claim(
        claim_number="CLM-DEMO-1004",
        item_id=kent.id,
        company_id=comp_c.id,
        user_id=demo_cust.id,
        issue_category="Performance / Software Issue",
        issue="RO membrane filter replacement under AMC",
        status="RESOLVED",
        priority="Low",
        service_centre_id=sc_c.id,
        assigned_technician_id=tp_c.id,
    )
    db.session.add_all([c1, c2, c3, c4])
    db.session.flush()

    db.session.add_all([
        ClaimHistory(claim_id=c1.id, actor_id=demo_cust.id, from_status="", to_status="SUBMITTED", action="submitted"),
        ClaimHistory(claim_id=c1.id, actor_id=a_sup.id, from_status="SUBMITTED", to_status="UNDER_DOCUMENT_REVIEW", action="status_under_document_review", remarks="Invoice verified"),
        ClaimHistory(claim_id=c2.id, actor_id=a_admin.id, from_status="APPROVED", to_status="SERVICE_ASSIGNED", action="status_service_assigned", remarks="Assigned to Apex Andheri"),
        ClaimHistory(claim_id=c3.id, actor_id=c_tech.id, from_status="SERVICE_ASSIGNED", to_status="REPAIR_IN_PROGRESS", action="repair_in_progress", remarks="Inspecting condenser coil"),
        ClaimHistory(claim_id=c4.id, actor_id=c_admin.id, from_status="REPAIR_COMPLETED", to_status="RESOLVED", action="status_resolved", remarks="Closed with customer signoff"),
    ])

    # Appointments & Repair Records
    appt_date = today + timedelta(days=2)
    appt = ServiceAppointment(
        appointment_ref="APT-DEMO-2001",
        company_id=comp_a.id,
        service_centre_id=sc_a.id,
        claim_id=c2.id,
        item_id=iphone.id,
        customer_id=demo_cust.id,
        technician_id=tp_a.id,
        appointment_date=appt_date,
        slot_start="11:00",
        slot_end="12:00",
        active_slot_key=f"{sc_a.id}:{tp_a.id}:{appt_date.isoformat()}:11:00",
        service_type="In-Centre Diagnostics & Repair",
        problem_description="Screen digitizer diagnostics",
        status="scheduled",
    )
    db.session.add(appt)

    rep = RepairRecord(
        claim_id=c4.id,
        item_id=kent.id,
        company_id=comp_c.id,
        service_centre_id=sc_c.id,
        technician_id=tp_c.id,
        diagnosis="Sediment & RO membrane clogged",
        repair_performed="Replaced RO membrane & flushed tank",
        parts_replaced="Kent RO Membrane Kit",
        repair_cost=0.0,
        status="completed",
        completed_at=utcnow(),
    )
    db.session.add(rep)
    db.session.flush()
    db.session.add(
        ServiceHistory(
            item_id=kent.id,
            company_id=comp_c.id,
            claim_id=c4.id,
            repair_record_id=rep.id,
            service_centre_id=sc_c.id,
            technician_id=tp_c.id,
            service_date=today - timedelta(days=5),
            reported_issue=c4.issue,
            diagnosis=rep.diagnosis,
            repair_performed=rep.repair_performed,
            parts_replaced=rep.parts_replaced,
            repair_cost=0.0,
            completion_date=today - timedelta(days=4),
            customer_rating=5,
            customer_feedback="Quick and professional service!",
        )
    )

    # Sample pending ownership transfer (to demo user from priya)
    db.session.add(
        OwnershipTransfer(
            transfer_ref="TRF-DEMO-3001",
            item_id=a_item_priya.id,
            company_id=comp_a.id,
            from_user_id=cust_2.id,
            to_user_id=demo_cust.id,
            to_email=DEMO_EMAIL,
            token_hash=hash_secret(generate_token(16)),
            otp_hash=hash_secret("123456"),
            status="pending",
            notes="Selling MacBook Air M3 with remaining warranty (Demo OTP: 123456)",
            expires_at=utcnow() + timedelta(days=7),
        )
    )

    # Notifications
    db.session.add_all([
        Notification(
            user_id=demo_cust.id,
            company_id=comp_a.id,
            event_type="claim.status_changed",
            title="Claim CLM-DEMO-1002 assigned to Apex Authorised Care",
            message="Your iPhone 15 claim has been assigned to technician Vikram Joshi.",
            link_url=f"/claims/{c2.id}",
        ),
        Notification(
            user_id=demo_cust.id,
            company_id=comp_a.id,
            event_type="transfer.initiated",
            title="Incoming ownership transfer: Apple MacBook Air M3",
            message="Priya Sharma initiated transfer TRF-DEMO-3001 to your account.",
            link_url="/transfers",
        ),
    ])

    db.session.commit()
    return True
