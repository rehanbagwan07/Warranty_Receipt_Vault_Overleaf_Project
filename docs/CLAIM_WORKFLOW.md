# Enterprise Warranty Claim Workflow

## 1. 12-Stage Status State Machine

```mermaid
stateDiagram-v2
  [*] --> DRAFT
  [*] --> SUBMITTED
  DRAFT --> SUBMITTED
  DRAFT --> CANCELLED
  SUBMITTED --> UNDER_DOCUMENT_REVIEW
  SUBMITTED --> REJECTED
  SUBMITTED --> CANCELLED
  UNDER_DOCUMENT_REVIEW --> UNDER_TECHNICAL_REVIEW
  UNDER_DOCUMENT_REVIEW --> APPROVED
  UNDER_DOCUMENT_REVIEW --> REJECTED
  UNDER_DOCUMENT_REVIEW --> CANCELLED
  UNDER_TECHNICAL_REVIEW --> APPROVED
  UNDER_TECHNICAL_REVIEW --> REJECTED
  UNDER_TECHNICAL_REVIEW --> CANCELLED
  APPROVED --> SERVICE_ASSIGNED
  APPROVED --> RESOLVED
  APPROVED --> CANCELLED
  SERVICE_ASSIGNED --> REPAIR_IN_PROGRESS
  SERVICE_ASSIGNED --> WAITING_FOR_PARTS
  SERVICE_ASSIGNED --> REPAIR_COMPLETED
  SERVICE_ASSIGNED --> CANCELLED
  REPAIR_IN_PROGRESS --> WAITING_FOR_PARTS
  REPAIR_IN_PROGRESS --> REPAIR_COMPLETED
  REPAIR_IN_PROGRESS --> RESOLVED
  WAITING_FOR_PARTS --> REPAIR_IN_PROGRESS
  WAITING_FOR_PARTS --> REPAIR_COMPLETED
  WAITING_FOR_PARTS --> CANCELLED
  REPAIR_COMPLETED --> RESOLVED
```

## 2. Automated Pre-Submission Checks (Non-Blocking)
When a claim is submitted (`claims.submit_claim`), the system automatically checks:
- Product ownership (`item.user_id == claimant.id`)
- Purchase date presence
- Selected `WarrantyCoverage` or item expiry status
- Receipt/invoice attachment presence
- Duplicate open claims on the same product

**Rule:** Automated checks and AI damage assessment NEVER auto-approve or auto-reject a claim. Human reviewers retain final decision authority.

## 3. Rejection & Audit Trail Rules
- Transitioning to `REJECTED` strictly requires a non-empty `rejection_reason` and records `rejected_by_id` and `rejected_at`.
- Every status transition and escalation appends an immutable row to `claim_history` inside a database transaction and triggers customer/staff notifications.
