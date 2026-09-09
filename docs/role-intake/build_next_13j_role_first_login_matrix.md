# Role first-login matrix (V5, verified 8 Sep 2026)

Source: `frontend/src/lib/roleLanding.js` (`resolvePostLoginPath`, `resolveRoleIntakePath`,
`resolveDashboardPath`). Evidence-only; this table records what the code does and approves
nothing. Localhost runs are reference-only: localhost is not official staging evidence.

| Role | First-login destination | After intake / setup |
| --- | --- | --- |
| platform_admin (any `platform_role`) | `/admin/portal/dashboard` | same |
| admin | `/setup/facility` while setup is incomplete | `/dashboard/facility` |
| barn_owner | `/setup/facility` while setup is incomplete | `/dashboard/facility` |
| barn_manager | `/setup/facility` while setup is incomplete | `/dashboard/manager` |
| trainer | `/role-intake/trainer` | `/dashboard/trainer` |
| groom | `/role-intake/staff` | `/dashboard/staff` |
| working_student | `/role-intake/staff` | `/dashboard/staff` |
| horse_owner | `/role-intake/owner` (or `/billing/subscription` when a paid individual plan is unpaid) | `/dashboard/owner` |
| parent | `/role-intake/guardian` | `/dashboard/guardian` |
| rider | `/role-intake/rider` | `/dashboard/rider` |
| service_provider, veterinarian, farrier | `/dashboard/service-provider` | same |

Legacy paths `/role-home/<profile>` and `/intake/<profile>` still resolve to the same intake
shells. No public launch decision is recorded here.
