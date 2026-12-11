# Database Design & Entity-Relationship Diagram

## 1. Entity-Relationship Diagram

```mermaid
erDiagram
  USER ||--o{ COMPANY_MEMBERSHIP : has
  COMPANY ||--o{ COMPANY_MEMBERSHIP : employs
  COMPANY ||--o{ STORE : operates
  COMPANY ||--o{ WARRANTY_POLICY : defines
  COMPANY ||--o{ SERVICE_CENTRE : authorizes
  USER ||--o{ ITEM : owns
  COMPANY ||--o{ ITEM : tracks
  STORE ||--o{ ITEM : sells
  ITEM ||--o{ WARRANTY_COVERAGE : covered_by
  ITEM ||--o{ RECEIPT : backed_by
  ITEM ||--o{ CLAIM : has
  WARRANTY_COVERAGE ||--o{ CLAIM : applies_to
  CLAIM ||--o{ CLAIM_DOCUMENT : attaches
  CLAIM ||--o{ CLAIM_HISTORY : logs
  CLAIM ||--o{ DAMAGE_ASSESSMENT : evaluated_by
  SERVICE_CENTRE ||--o{ TECHNICIAN_PROFILE : staffs
  SERVICE_CENTRE ||--o{ SERVICE_APPOINTMENT : schedules
  TECHNICIAN_PROFILE ||--o{ SERVICE_APPOINTMENT : assigned_to
  CLAIM ||--o{ REPAIR_RECORD : repaired_via
  ITEM ||--o{ SERVICE_HISTORY : maintains
  ITEM ||--o{ OWNERSHIP_TRANSFER : transfers
  ITEM ||--o{ PRODUCT_OWNERSHIP_HISTORY : records
  USER ||--o{ NOTIFICATION : receives
  USER ||--o{ AUDIT_LOG : audited
```

## 2. Core Table Groups
- **Identity & RBAC**: `user`, `role`, `permission`, `role_permission`, `revoked_token`, `audit_log`
- **Multi-Tenancy**: `company`, `company_membership`, `store`, `customer_profile`, `subscription_plan`, `company_subscription`, `webhook_subscription`
- **Products & Warranties**: `item`, `warranty_policy`, `warranty_coverage`, `receipt`
- **Claims & AI**: `claim`, `claim_document`, `claim_history`, `damage_assessment`
- **Service Centres & Repairs**: `service_centre`, `service_centre_brand`, `technician_profile`, `technician_skill`, `service_appointment` (unique `active_slot_key` prevents double-booking), `technician_assignment`, `repair_record`, `service_history`
- **Ownership & Notifications**: `ownership_transfer`, `product_ownership_history`, `notification`

## 3. Migration & Backward-Compatibility Strategy
- Revision `7a11faf8191c` -> `923e79dbcdf5` uses Alembic `batch_alter_table` so schema upgrades and downgrades work on both SQLite and PostgreSQL.
- Existing `user`, `item`, `claim`, and `audit_log` rows are preserved in-place and backfilled (`is_transferable`, `soft_deleted`, `registration_date`, legacy claim statuses mapped to enterprise workflow states).
