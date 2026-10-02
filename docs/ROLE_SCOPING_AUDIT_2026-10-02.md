# Role-scoping audit, 2 October 2026

Why this exists: on 2 October the riders list was found to return every rider
in a barn to any signed-in member (F-28-1, fixed in #305). That is one instance
of a pattern, so every route under `backend/routes` was read for the same
question: who can call this, and whose records does it return or change?

Method: a read-only pass over the route files, then each high-severity finding
re-read in the code before it was accepted. Two files were not covered and are
batch 3: `routes/task_engine.py` and `routes/notifications.py`.

**Hard stop: no real barn is invited, and the pilot does not open, until
batches 1 and 2 are live in production.**

## Status

| Id | Route or area | What was wrong | Batch | Status |
|---|---|---|---|---|
| X1 | `POST /admin/tenant-reset` | Any barn's `admin` could delete setup data for every barn (no barn filter) | 1 | Fixed: platform `super_admin` only, refused in production; panel hidden |
| X2 | `POST /admin/users/{id}/grant-facility-access` | Any barn's `admin` could grant facility access to any user in any barn | 1 | Fixed: `super_admin`, `platform_admin` |
| X3 | `GET /admin/billing/*`, `GET /admin/barns`, `POST /admin/subscriptions/email-pass` | Any barn's `admin` read every barn's subscriptions and barn list | 1 | Fixed: platform billing roles; legacy page redirects to the portal |
| X4 | `/admin/review-queue*` | Any barn manager could list, approve or reject signups for every barn; two reads returned secret fields other than the password hash | 1 | Fixed: `super_admin`, `platform_admin`, `support_admin`; secret fields projected out (SR-01) |
| A0 | Every route | `role_status` of `pending_review` or `rejected` was never enforced; a public signup lands in barn `primary` with its role's full powers | 1 | Fixed: blocked at `get_current_user` outside sign-in, intake, account, support, subscription and notification paths |
| 1 | `PATCH /horses/{id}` | Free-form body from any barn member; `owner_id` writable | 1 | Fixed: management, trainer or the horse's owner; named fields; assignments for management; ownership never |
| 10 | `POST /invoices` | No role gate: any member could raise an invoice against any owner | 1 | Fixed: barn staff only |
| 2 | `GET /messages` | Barn-wide read of every message | 2 | Open |
| 3, 4 | Lessons read and write | Any member reads all lessons; write not limited to staff | 2 | Open |
| 5 | Incidents, emergency contacts | Barn-wide read, minors' contacts included | 2 | Open |
| 6 | `/feature-modules/{key}` | Any member can switch a barn module | 2 | Open |
| 7 | Push preview | Any member can preview a push to another user | 2 | Open |
| 8 | `GET /horse-ledger/{id}` | Non-owner, non-staff falls through to the staff view | 2 | Open |
| 9 | Owners list | Barn-wide read of owner contact details | 2 | Open |
| 11 | `GET /dashboard/barn-board` | Barn-wide operational board to any member | 2 | Open |
| 12, 13 | Care records read and write | Not limited to staff and the horse's own people | 2 | Open |
| 14 | Training records | Same | 2 | Open |
| 15 | Service requests list | Barn-wide | 2 | Open |
| 16 | Staff invites | Not limited to management | 2 | Open |
| 17 | Owner portal, vet branch | Vet role reads beyond its horses | 2 | Open |
| 18 | Care-plan changes | Not limited to staff | 2 | Open |
| 23 | Onboarding setup writes | Any member can write barn setup | 2 | Open |
| 26 | `prepare-payment` | No minor-account check | 2 | Open |
| 19 | `POST /horses` | Who may add a horse | n/a | Founder decision needed |
| 20 | Safety stops | Who may raise and clear one | n/a | Founder decision needed |
| 21 | `POST /incidents` | Who may file an incident | n/a | Founder decision needed |
| 22 | `POST /service-requests` | Who may request a service | n/a | Founder decision needed |
| 24 | Billing usage, `subscriptions/me` | Which roles see the barn's plan and usage | n/a | Founder decision needed |
| 25 | Trainer invoice authority | Whether a trainer invoices in the barn's name | n/a | Founder decision needed |
| n/a | `routes/task_engine.py`, `routes/notifications.py` | Not yet read | 3 | Open |

## Batch 1 (this change)

- `core/auth.py`: `pending_account_blocked`; `get_current_user` refuses a pending
  or rejected account outside the short allowlist, after the verification check.
- `routes/admin_billing.py`, `routes/subscription_emails.py`, `routes/admin.py`,
  `routes/admin_review.py`: `require_platform_role` in place of the barn
  capability checks. A barn `admin` holds no platform role (FD-2026-09-20-28).
- `routes/horses.py`: role gate and field allowlist on the edit route. `barn_id`
  and `id` are still dropped silently, as before; any other unknown field is 422.
- `routes/billing.py`: invoice creation is staff only.
- Frontend: `/admin/review-queue` and `/admin/billing` redirect to the admin
  portal's Approvals and Billing; the reset panel in Settings shows only to the
  platform super admin.
- Tests: `backend/tests/test_role_scoping_audit_batch1.py`.

Production exposure for X1 to X4 and A0 is being sized by Cowork (finding
series F-30: counts of users in barn `primary`, of pending accounts and of
barn `admin` accounts; counts and role labels only).
