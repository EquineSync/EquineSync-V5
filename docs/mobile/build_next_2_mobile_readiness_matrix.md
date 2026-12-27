# Build-Next-2A: mobile readiness matrix (V5, 11 Sep 2026)

Evidence-only. No product behavior changes.
Build-Next-2A is not the final screenshot closure gate; Build-Next-2B is.

Gate rule for every row: **Build-Next-2B: capture 390x844 screenshot** of the surface on the
current build, name it as in the Screenshot column, and commit it under
`docs/mobile/horseops_1j_screenshots/`. A row is closed only when the JPEG exists at that size.

| Surface | Route | Source pin | Screenshot | Status |
| --- | --- | --- | --- | --- |
| Staff Care Ledger | `/horses/:id` care ledger tab (staff) | `frontend/src/pages/CareLedgerTab.jsx` | `staff-care-ledger-mobile.jpg` | captured 12 Sep 2026 (2B) |
| Staff Daily Check Drawer | care ledger daily check | `frontend/src/pages/CareLedgerTab.jsx` | `staff-daily-check-drawer-mobile.jpg` | captured 12 Sep 2026 (2B) |
| Owner Care Ledger | `/owner/horses/:horseId` | `frontend/src/pages/OwnerCareLedger.jsx` | `owner-care-ledger-mobile.jpg` | captured 12 Sep 2026 (2B) |
| Owner Request Drawer | `/owner/horses/:horseId` "Ask the barn" drawer | `frontend/src/pages/OwnerCareLedger.jsx` | `owner-request-drawer-mobile.jpg` | captured 12 Sep 2026 (2B) |
| Admin Horse Directory | `/horses` | `frontend/src/pages/Horses.jsx` | `admin-horses-mobile.jpg` | captured 12 Sep 2026 (2B) |
| Admin Horse Summary Drawer | `/admin/portal/horses` horse card, ledger summary drawer (platform admin) | `frontend/src/pages/admin/AdminHorses.jsx` | `admin-horse-drawer-mobile.jpg` | captured 12 Sep 2026 (2B) |
| Billing Subscription | `/subscription-billing` | `frontend/src/pages/SubscriptionBilling.jsx` (mobile contract pinned) | Build-Next-4 | source-pinned; screenshot under Build-Next-4 |
| Signup Step 3 | `/signup` step 3 | `frontend/src/pages/Signup.jsx` (mobile contract pinned) | Build-Next-5 | source-pinned; screenshot under Build-Next-5 |
| Dashboard | `/dashboard/*` | `frontend/src/pages/Dashboard.jsx` (mobile contract pinned) | Build-Next-6 | source-pinned; screenshot under Build-Next-6 |
| Mobile Readiness | `/mobile-readiness` | `frontend/src/pages/MobileReadiness.jsx`, routed behind `ROLE_GROUPS.integrations`, in no daily navigation | none required | source PASS |
| Existing-user invite acceptance | invite accept | `backend/routes/invites.py`, `core/account_memberships.py` | Build-Next-4 | source-pinned |
| Minor / parent safeguards | guardian intake, messaging rules | `docs/MINOR_MESSAGING_RULES.md`, `backend/core/minor_communication.py` | Build-Next-5 | source-pinned |
| Document / signature flows | forms and signatures, provider documents | `frontend/src/pages/FormsSignatures.jsx`, `backend/routes/provider_documents.py` | Build-Next-6 | source-pinned; storage proof gated (R2) |

## Screenshot pass (Build-Next-2B)

Ran 12 Sep 2026: the six HorseOps screenshots were captured on the founder's Mac from the local V5 web
build at a 390x844 Chromium viewport (Playwright, device scale factor 1), signed in as the seeded groom,
horse owner, facility admin, and platform admin test accounts; the capture record and the two layout
findings it surfaced are in `PHASE_HORSEOPS_1J_README.md`. The rule for a repeat pass:
the six HorseOps screenshots are captured on the founder's Mac with the web build served at
390x844 (`docs/MOBILE_BUILD_RUNBOOK.md` section 6 for the device path, or a 390x844 browser
viewport against the local web build), signed in as a staff, owner, and admin UAT account on
a seeded local database. Nothing from production data appears in a screenshot
(`docs/PILOT_EVIDENCE_PRIVACY_PROTOCOL.md`). `backend/tests/test_horse_ledger_1j.py` and
`test_horse_ledger_1k.py` read the same six files.

## Out of this matrix

The native shell, push notifications, and the shell's web error reports are delivered under
FD-2026-09-11-02 and measured by RF16 and the FCM tests, not here. Native crash reports are off
(`docs/MOBILE_BUILD_RUNBOOK.md` section 9). Offline is the narrow field
core of FD-2026-09-09-22 (`docs/OFFLINE_SECURITY_MODEL.md`).
