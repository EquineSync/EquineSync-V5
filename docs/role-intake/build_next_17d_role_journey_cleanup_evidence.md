# Build-Next-17D: role journey cleanup evidence (V5, 11 Sep 2026)

Evidence-only. No backend route/schema/auth/permission/privacy changes. No new product behavior.
This report records the V5 source state for the three BN17C findings.

## BN17D-ROUTE-1: direct legacy product routes are role-gated

`frontend/src/App.js` declares `const BN17D_DIRECT_ROUTE_ROLES` and every route below is
`permit(<Component />, BN17D_DIRECT_ROUTE_ROLES.<group>)`; the plain `element={<Component />}`
form is absent for each.

| Route | Component | Group |
| --- | --- | --- |
| `/today` | Today | barnOperations |
| `/horses`, `/horses/:id` | Horses, HorseProfile | horseDirectory |
| `/riders`, `/owners` | Riders, Owners | facilityDirectory |
| `/lessons`, `/training` | Lessons, Training | trainingWorkflow |
| `/health`, `/stall-rest`, `/medications`, `/turnout`, `/feed`, `/incidents` | Health, Rehab, Medications, Turnout, Feed, Incidents | careWorkflow |
| `/inventory` | Inventory | inventoryWorkflow |
| `/billing/success` | SubscriptionSuccess | checkoutReturn |
| `/messaging` | Messaging | operationalMessaging |
| `/settings` | Settings | accountSettings |

## BN17D-COPY-1: launch-hostile copy removed

Absent from the five sources: "Email delivery is in dev mode", "backend/.env", "magic link",
"push is coming soon", "coming in Admin-2", "workflow shell", "Live envelope sending remains
gated", "later phase". Present: "Invite link available", "Email delivery is not available for
this invite.", "Additional delivery channels appear here after they are configured.",
"Envelope sending appears only after the signature provider is enabled for this account."

## BN17D-FEATURE-1: operational messaging out of unsafe navigation

`item("/messaging", "Messages", "messages")` is absent from `OWNER_NAVIGATION`,
`INDIVIDUAL_OWNER_NAVIGATION`, `GUARDIAN_NAVIGATION`, `SERVICE_PROVIDER_NAVIGATION`, and
`DEFAULT_NAVIGATION`, and present in `FACILITY_ADMIN_NAVIGATION`, `MANAGER_NAVIGATION`,
`TRAINER_NAVIGATION`, and `STAFF_NAVIGATION`. `PLATFORM_NAVIGATION` carries only
`item("/admin/portal/settings", "Profile", "settings")`.

## Next

BN18A follows; in V5 the native and store readiness work is RF16 and FD-2026-09-11-02.
