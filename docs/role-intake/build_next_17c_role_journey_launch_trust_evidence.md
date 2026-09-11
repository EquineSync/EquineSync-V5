# Build-Next-17C: role journey launch-trust evidence (V5, 11 Sep 2026)

Status: source-verified on V5 main; BN17D cleanup applied.

BN17C is not a feature phase. It records, per role, what a signed-in user can reach, what a
direct URL refuses, and which copy or shell would mislead a pilot user.
No runtime behavior was changed for BN17C. The findings it raised were closed by the BN17D cleanup
(`build_next_17d_role_journey_cleanup_evidence.md` in this directory); this V5 report records
the state after that cleanup, read from the source the tests pin.

Do not mark any row founder-accepted from BN17C alone: acceptance is the founder's, at the
close-of-pilot review (FD-2026-09-11-01).

## Role Evidence Matrix

| Role | Dashboard route | Dashboard gate (`ROLE_DASHBOARD_ROLES`) | Intake shell | Status |
| --- | --- | --- | --- | --- |
| admin, barn_owner | `/dashboard/facility` | `facility: ["admin", "barn_owner"]` | none (facility setup) | source PASS |
| barn_manager | `/dashboard/manager` | `manager: ["barn_manager"]` | ManagerHome | source PASS |
| groom, working_student | `/dashboard/staff` | `staff: ["groom", "working_student"]` | StaffHome | source PASS |
| trainer | `/dashboard/trainer` | `trainer: ["trainer"]` | TrainerHome | source PASS |
| horse_owner | `/dashboard/owner` | `owner: ["horse_owner"]` | OwnerHome | source PASS |
| parent | `/dashboard/guardian` | `guardian: ["parent"]` | GuardianHome | source PASS |
| rider | `/dashboard/rider` | `rider: ["rider"]` | RiderHome | source PASS |
| service_provider, veterinarian, farrier | `/dashboard/service-provider` | `serviceProvider: ["service_provider", "veterinarian", "farrier"]` | none (provider dashboard) | source PASS |

Source PASS means the `permit(<Component />, ROLE_DASHBOARD_ROLES.<key>)` route in
`frontend/src/App.js` is present for the row and its role list is the one shown.

## Direct URL Denial Evidence

Every legacy product route is role-gated through `BN17D_DIRECT_ROUTE_ROLES` in
`frontend/src/App.js`; none is a plain authenticated route.

| Route | Gate group | Roles allowed |
| --- | --- | --- |
| `/today` | barnOperations | admin, barn_owner, barn_manager, trainer, groom, working_student |
| `/horses`, `/horses/:id` | horseDirectory | admin, barn_owner, barn_manager, trainer, groom, working_student |
| `/riders`, `/owners` | facilityDirectory | admin, barn_owner |
| `/lessons`, `/training` | trainingWorkflow | admin, barn_owner, barn_manager, trainer |
| `/health`, `/stall-rest`, `/medications`, `/turnout`, `/feed`, `/incidents` | careWorkflow | admin, barn_owner, barn_manager, trainer, groom, working_student |
| `/inventory` | inventoryWorkflow | admin, barn_owner, barn_manager |
| `/messaging` | operationalMessaging | admin, barn_owner, barn_manager, trainer, groom, working_student |
| `/settings` | accountSettings | every signed-in role |
| `/billing/success` | checkoutReturn | every subscribing role |

Owner, guardian, rider, and service-provider roles are absent from every operational group
above, so a pasted URL to `/horses`, `/owners`, `/riders`, `/feed`, `/inventory`,
`/incidents`, `/messaging`, or `/today` is refused for them by the route gate, not by the page.

## Owner / Guardian / Rider Safety Evidence

`frontend/src/features/dashboards/PersonalDashboard.jsx` is a safe shell: its primary action
is `primary: { label: "Facility Connection Pending", to: null }`; it links to no owner portal,
no intake form, and makes no API call. Intake happens only in the role intake shells, and the
navigation for these roles carries no admin, billing, staff, reports, checkout, or signature
routes (`frontend/src/lib/roleNavigation.js`).

## Service Provider Safety Evidence

`frontend/src/features/dashboards/ServiceProviderDashboard.jsx` reads only
`/service-provider/*` endpoints (operating center, reports, documents). It contains no Stripe
or DocuSign call and no `fetch(`. Premium capabilities render locked until verified
(`docs/SERVICE_PROVIDER_PREMIUM_READINESS.md`); the FD-2026-09-09 decisions on provider
scope (FD-2026-09-09-09 to -12, -17) are the authority for what the dashboard may do.

## Trainer Adequacy Evidence

The trainer intake shell and its review posture are recorded in
`BUILD_NEXT_13G_TRAINER_INTAKE_README.md` and `docs/GATE_2_TRAINER_PROVIDER_PROMISE_PLAN.md`.
The trainer reaches the Trainer Workspace (`/trainer/operating-center`, RF9) only after
review; `TRAINER_NAVIGATION` carries no admin, billing, or staff routes.

## Pending-Review Account Evidence

`frontend/src/components/AppShell.jsx` renders `data-testid="pending-review-banner"` for
trainer, barn-owner, and service-provider accounts in `role_status === "pending_review"`,
with the trainer-specific wording from the Gate 2 plan. Rejected accounts see the rejection
banner. Neither banner links into product workflows.

## Production Copy Scan

The BN17D copy findings are closed in V5: none of the flagged strings ("Email delivery is in
dev mode", "backend/.env", "magic link", "push is coming soon", "coming in Admin-2",
"workflow shell", "Live envelope sending remains gated", "later phase") appears in
`StaffStep.jsx`, `NotificationPrefsCard.jsx`, `AdminTopbar.jsx`, `FeatureWorkspace.jsx`, or
`FormsSignatures.jsx`. The replacement copy is status-aware ("Invite link available", "Email
delivery is not available for this invite.", "Additional delivery channels appear here after
they are configured.", "Envelope sending appears only after the signature provider is enabled
for this account.").

## Feature-Shell Exposure Review

RF17 (`backend/core/rf17_feature_shell_ux_truth.py`) redirects the retired feature shells to
their canonical surfaces and keeps readiness pages out of daily navigation. The Mobile
Readiness page is routed at `/mobile-readiness` behind `ROLE_GROUPS.integrations` (platform
roles) and appears in no role navigation.

## P0 Scoping Smoke Checks

| Check | Result |
| --- | --- |
| Every `/dashboard/*` route is `permit(...)`-gated | PASS (source) |
| Every legacy product route is in `BN17D_DIRECT_ROUTE_ROLES` | PASS (source) |
| Owner, guardian, provider navigation has no operational messaging link | PASS (source) |
| Flagged production copy absent | PASS (source) |
| Live role sessions on staging | PENDING: the staging rehearsal (`docs/STAGING_REHEARSAL_RUNBOOK.md`) and the pilot supply the live evidence; source evidence is not a substitute |

## BN17D Candidate Fixes

Recorded by BN17C and closed by BN17D:

- **BN17D-ROUTE-1**: legacy product routes (`/today`, `/horses`, `/owners`, `/riders`,
  `/lessons`, `/training`, `/health`, `/stall-rest`, `/medications`, `/turnout`, `/feed`,
  `/inventory`, `/incidents`, `/messaging`, `/settings`, `/billing/success`) were plain
  authenticated routes; now gated by `BN17D_DIRECT_ROUTE_ROLES`.
- **BN17D-COPY-1**: launch-hostile copy on invite, notification, admin top bar, feature
  workspace, and forms surfaces; replaced with status-aware copy.
- **BN17D-FEATURE-1**: owner, guardian, and provider navigation linked into operational
  messaging; the links were removed and messaging stays with facility, manager, trainer, and
  staff roles.
