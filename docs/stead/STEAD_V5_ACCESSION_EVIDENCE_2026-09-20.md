# V5 Stead 1.0.0: accession and verification evidence (FD-2026-09-20-29)

Prepared 20 September 2026 by the engineering session for founder approval (answer 6: founder approval suffices; engineering produces the manifest and the evidence). The build began as the fresh superseding version; the same evening the founder supplied the V0.3.1 material, so the badge now carries the canonical mascot and both artifacts are accessioned (`docs/STEAD_DECISION_NOTE.md` section 4).

## Accession of the V0.3.1 material (supplied 20 Sep 2026, evening)

| Field | Value |
| --- | --- |
| Artifact | `docs/stead/v0.3.1/` (Equine Sync Stead Canter Left.jpeg, Equine Sync Stead Canter Right.jpeg, Equine Sync Stead Jump.jpeg, Equine Sync Stead Wave.jpeg, Equine Sync Stead.jpeg, EquineSync Brand Identity Board.png, EquineSync Brand Identity Style Guide.png, EquineSync_Core_Navigation_Visual_System_PIA_Section_V0_3_1_Founder_Approved.md) |
| Record | `docs/stead/STEAD_V0.3.1_ACCESSION.json` |
| Manifest SHA-256 | `f215f83ee8b8dedbd46a6bdaedacc4253b22fe66177980afb3a476d66e46890f` |
| Files, bytes | 8, 4564748 |
| What it is | The founder-approved Core Navigation Visual-System PIA section V0.3.1 (22 Jul 2026 decisions NAV-FD-001 to -008, requirements NAV-REQ-015 to -019 and -022 for the mascot) and the found Stead asset set: five mascot poses on the campaign yellow field (default, wave, jump, canter left, canter right) and the two brand boards. |

**Founder ruling, 20 Sep 2026.** NAV-FD-008 classes the illustrated yellow horse as Stead or campaign artwork and never a production app icon or ordinary shell identity. The founder confirmed the reading applied here: the rule is about the yellow field, which is not a brand colour, and not about the mascot. The badge uses the default pose with the yellow field removed (a chroma key on the flat yellow, then trimmed and resized to 320 px), so no campaign yellow reaches the shell, and the mascot appears only on the two Stead surfaces.

**PIA requirements against this build.** NAV-REQ-015 (identity separation): the mascot never carries status and is not the app icon. NAV-REQ-016 (state allowlist): only `default` is used. NAV-REQ-017 (serious-workflow suppression): the policy's denied route prefixes and denied state keys, fail-closed when `loaded` is not asserted. NAV-REQ-018 (bounded delight): one reveal per session, no hidden moments in G1. NAV-REQ-019 (motion preference): reduced motion gives the still badge, no loops, nothing depends on the animation. NAV-REQ-022 (minor and guardian safety): safeguarding, minor, guardian and student routes are denied. The PIA's easter eggs, idle peeks and other states stay unbuilt: FD-2026-09-20-29 authorizes none of them.

## Accession of the V5 component

| Field | Value |
| --- | --- |
| Artifact | `frontend/src/components/stead/` (Stead.jsx, stead-default.png, stead.css) |
| Record | `docs/stead/STEAD_V5_1.0.0_ACCESSION.json` |
| Manifest SHA-256 | `c1b3799906c49c0cec8818abfc5962ce480f916cf51a97b6330fe32ffaca4eb0` |
| Files, bytes | 3, 114570 |
| Produced by | `backend/scripts/stead_accession.py --artifact frontend/src/components/stead --version 1.0.0` |

`backend/tests/test_service_register_and_stead.py` re-hashes the directory on every CI run and fails if the bytes drift from the record, and fails if the name Stead appears in any file outside the authorized set (in particular any page on a denied surface).

## What was built, against the six answers

| Answer | Implementation |
| --- | --- |
| 1 Form | Still badge, the accessioned V0.3.1 default pose as `stead-default.png`, one reveal animation (`stead.css`, 640 ms) the first time an approved surface earns it in a browser session; the cap is `sessionStorage`, nothing durable across sessions; no product meaning, no props that carry status. |
| 2 Surfaces | `components/dashboard/EmptyBarnCard.jsx` (a loaded summary with zero horses) and `components/onboarding/SetupCompletePanel.jsx` (progress completed). Nowhere else. |
| 3 Decorative | `aria-hidden="true"` on the badge and the image, `alt=""`, `draggable="false"`, no `tabindex`, no `role`, no accessible name, no handler, `pointer-events: none`, no text content. |
| 4 Activation | `REACT_APP_ENABLE_STEAD` read only in `lib/steadPolicy.js`; off unless exactly `true`; per build environment. |
| 5 Analytics | None. The component imports no tracker; `track()` is not called anywhere on its path. |
| 6 Accession | This document and the JSON record. |

## Verification evidence (tests, all green on 20 Sep 2026)

| Check the founder asked for | Where | Cases |
| --- | --- | --- |
| Denylist: denied routes | `lib/steadPolicy.test.js` | 27 route prefixes including medication, injury, incident, safeguarding, minor, guardian, students, billing, payment, invoice, checkout, payout, security, legal, privacy, terms, document, sign, waiver, admin, status, outage, login, reset, verify |
| Denylist: denied states | `lib/steadPolicy.test.js` | each of loading, error, offline, permissionDenied, apiFailure, failedWrite, unsentWrites, pending, warning, warnings, degraded, outage refuses when true, positive, non-empty or a non-empty string; falsy forms do not |
| Only the two surfaces, only a loaded state | `lib/steadPolicy.test.js` | help moment and preference confirmation refused; `loaded` must be asserted |
| Decorative accessibility | `components/Stead.test.jsx` | aria-hidden, unfocusable, no role, no label, no handler, no text, no interactive descendants |
| Reduced motion | `components/Stead.test.jsx` | `prefers-reduced-motion: reduce` gives a still badge from the first render, no reveal class; CSS also disables the animation under the media query |
| One reveal per session, nothing durable | `components/Stead.test.jsx` | first mount reveals and writes `sessionStorage` only; second mount is still; `localStorage` untouched |
| Dashboard: valid successful empty state only | `components/dashboard/EmptyBarnCard.test.jsx` | shows with a loaded zero-horse summary and nothing pending; hidden on a failed load, during refresh, offline, and with missed meds, active injuries, overdue invoices or alerts |
| Onboarding completion only | `components/onboarding/SetupCompletePanel.test.jsx` | shows once `progress.completed`; hidden before, on a failed load, and while readiness blockers remain |
| No Stead outside the authorized paths | `backend/tests/test_service_register_and_stead.py` | repository-wide scan plus byte-exact re-hash of the accession |

Frontend: 52 tests in 4 suites. Production build (`CI=true npm run build`) clean.

## Still to do before the flag is turned on

1. Staging: set `REACT_APP_ENABLE_STEAD=true` on the Vercel staging build (preview at the `main` alias) and redeploy; take the Gate D screenshot set (desktop and mobile, light and dark, reduced motion, both surfaces) and attach it here. Founder-side (Cowork) or the engineering session on the founder's go.
2. Production: set the same variable on the production build before pilot open (FD-2026-09-20-26 sequencing), after the staging set passes.

**Status, 21 Sep 2026.** #167 merged to `main` at `00c8cea`. Cowork (Directive 20, Part A) set `REACT_APP_ENABLE_STEAD=true` on the Vercel project `equine-sync-v5` for the Preview environment and branch `main` only (env id `26zLTVsSm24KFwIV`; a post-create read showed the project's variables as that one plus the two pre-existing backend-URL entries, nothing on Production), then redeployed `00c8cea` as `dpl_H1gU6mHDjGQ866ssNTiehuHoZTvC`, READY, serving `equine-sync-v5-git-main-equine-sync.vercel.app`. The session verified the served bundle (`static/js/main.ce80028c.js`, last-modified 21 Sep 17:57:58 GMT): the inlined environment carries `REACT_APP_ENABLE_STEAD:"true"`, the policy's surface and denylist tuples are present, and the badge image module is present. The Gate D screenshot set was taken the same day: `docs/stead/GATE_D_SCREENSHOTS_2026-09-21.md` and `docs/stead/gate_d_2026-09-21/` (nine shots, every badge assertion passed, session cap and reduced motion proven, denied route clean). Production remains off until the founder's separate go.

**Production, 22 Sep 2026 (Directive 22).** Founder authorization 21 Sep ("move Stead to production", FD-2026-09-21-30). Promotion 3 shipped the code (4a5dd2a, Render `dep-daoton60tbcc73fl65m0`, Vercel `dpl_55dFUsM7DUrVLQp1AvhneRDhCgS4`); the history repair #175 (95738fd, one docs line beyond promotion 3; Render `dep-dap0g400cd8s73ba4nd0`, Vercel `JDAyP6KgN4Co5WgJX9pkCwkmq8iN`) auto-built with the Production flag Cowork had set; an interim redeploy of 2c351c1 (`2ccgcQcD8gu9No4YSgBVXipy1jHR`) is superseded. Checks: `main.2948fb64.js` carries `REACT_APP_ENABLE_STEAD:"true"` and the badge module; `/medications` under a signed-in UAT session has no `stead-badge` and no badge text. Evidence in `EquineSync-ops/evidence/directive22/`. The production screenshot set (Directive 22 Part B) is not taken: it would create a test barn owner in production's primary barn and add records to the production UAT barn for the same bundle already photographed on staging; the founder decided on 22 Sep 2026 that the staging set stands as the visual evidence and Part B is not taken.

Stead is not readiness evidence and is never a reason to advance any gate.
