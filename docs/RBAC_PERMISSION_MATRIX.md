# RBAC Permission Matrix

## Roles
1. `SUPER_ADMIN` (also maps legacy `admin`)
2. `COMPANY_ADMIN`
3. `STORE_MANAGER`
4. `CUSTOMER_SUPPORT_AGENT`
5. `SERVICE_TECHNICIAN`
6. `CUSTOMER` (also maps legacy `user`)

## Permission Matrix

| Capability / Permission | SUPER_ADMIN | COMPANY_ADMIN | STORE_MANAGER | CUSTOMER_SUPPORT_AGENT | SERVICE_TECHNICIAN | CUSTOMER |
|---|:---:|:---:|:---:|:---:|:---:|:---:|
| Manage platform companies & suspend tenants | Yes | No | No | No | No | No |
| View platform-wide audit logs & health | Yes | No | No | No | No | No |
| Manage own company settings & branding | Yes | Yes | No | No | No | No |
| Invite & assign company employees (`can_assign_role`) | Yes | Yes (non-super) | No | No | No | No |
| Manage stores & warranty policies | Yes | Yes | View | No | No | No |
| Register company/store products | Yes | Yes | Yes | No | No | Own only |
| Verify claim documents & advance review | Yes | Yes | Yes | Yes | No | No |
| Approve or reject warranty claims | Yes | Yes | Yes | No | No | No |
| Assign service centre & technician | Yes | Yes | Yes | Yes | No | No |
| View & update assigned repair jobs | Yes | Yes | No | No | Assigned only | No |
| Review / override AI damage assessment | Yes | Yes | No | Yes | Yes | No |
| Manage personal vault, submit claims, book appointments, transfer ownership | Platform | Own items | Own items | Own items | Own items | Yes |

## Guard Enforcement
- Decorators: `@role_required(...)`, `@permission_required(...)`, `@tenant_required` in `app/services/rbac.py`.
- Privilege escalation protection: `can_assign_role()` prevents non-super-admins from assigning `SUPER_ADMIN`, and restricts `COMPANY_ADMIN` to company-scoped roles within their own tenant.
