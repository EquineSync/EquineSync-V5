# Role-flow smoke report (V5, 8 Sep 2026)

Evidence-only. No product behavior changes. No backend route, schema, auth, permission, or
navigation change is part of this report. Screenshots are intentionally not included; this
report does not approve public launch.

## Role coverage (source-level)

| Role | UAT account | First-login destination | Intake shell | Source evidence |
| --- | --- | --- | --- | --- |
| platform_admin | uat.platform@equine-sync.com | /admin/portal/dashboard | none (admin portal) | PASS |
| admin | uat.facility-admin@equine-sync.com | /setup/facility or /dashboard/facility | none (facility setup) | PASS |
| barn_owner | uat.facility-admin@equine-sync.com (facility founder path) | /setup/facility or /dashboard/facility | BarnOwnerHome | PASS |
| trainer | seeded by `backend/scripts/seed_bn13_role_smoke_accounts.py` | /role-intake/trainer | TrainerHome | PASS |
| barn_manager | uat.manager@equine-sync.com | /setup/facility or /dashboard/manager | ManagerHome | PASS |
| groom | uat.staff@equine-sync.com | /role-intake/staff | StaffHome | PASS |
| working_student | seeded by `backend/scripts/seed_bn13_role_smoke_accounts.py` | /role-intake/staff | StaffHome | PASS |
| horse_owner | uat.owner@equine-sync.com, uat.individual-owner@equine-sync.com | /role-intake/owner | OwnerHome | PASS |
| parent | uat.guardian@equine-sync.com | /role-intake/guardian | GuardianHome | PASS |
| rider | uat.participant@equine-sync.com | /role-intake/rider | RiderHome | PASS |

Source evidence means the resolver, shell, and navigation pins in
`backend/tests/test_build_next_13j_role_first_login_matrix.py` and
`backend/tests/test_build_next_13k_role_flow_smoke.py` pass against the current source.

## Live evidence status

| Check | Status | Note |
| --- | --- | --- |
| Credentialed staging login smoke | BLOCKED | Blocked pending credentialed login on the official staging service for each UAT role account. |
| Screenshot evidence | BLOCKED | Screenshots require credentialed role sessions; none are attached. |
| Localhost evidence | Reference-only | A local run exercises the same code but localhost is not official staging evidence. |

## Privacy notes

Client-role navigation (staff, owner, individual owner, guardian, rider) carries no admin,
billing, reports, checkout, or document-signature routes. The pins in
`test_navigation_boundaries_match_smoke_privacy_notes` hold this line.
