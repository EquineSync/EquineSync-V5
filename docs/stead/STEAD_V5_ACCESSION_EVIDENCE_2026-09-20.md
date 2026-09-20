# V5 Stead 1.0.0: accession and verification evidence (FD-2026-09-20-29)

Prepared 20 September 2026 by the engineering session for founder approval (answer 6: founder approval suffices; engineering produces the manifest and the evidence). The V0.3.1 artwork was not supplied, so this is the fresh superseding version the founder authorized under the existing supersession record (`docs/STEAD_DECISION_NOTE.md`).

## Accession

| Field | Value |
| --- | --- |
| Artifact | `frontend/src/components/stead/` (Stead.jsx, SteadBadgeArt.jsx, stead.css) |
| Record | `docs/stead/STEAD_V5_1.0.0_ACCESSION.json` |
| Manifest SHA-256 | `8d65f891b3b0a3f199873381abfc2cffa443df5ead57c99261685ff77fc6bf49` |
| Files, bytes | 3, 3766 |
| Produced by | `backend/scripts/stead_accession.py --artifact frontend/src/components/stead --version 1.0.0` |

`backend/tests/test_service_register_and_stead.py` re-hashes the directory on every CI run and fails if the bytes drift from the record, and fails if the name Stead appears in any file outside the authorized set (in particular any page on a denied surface).

## What was built, against the six answers

| Answer | Implementation |
| --- | --- |
| 1 Form | Still SVG badge (`SteadBadgeArt.jsx`), one reveal animation (`stead.css`, 640 ms) the first time an approved surface earns it in a browser session; the cap is `sessionStorage`, nothing durable across sessions; no product meaning, no props that carry status. |
| 2 Surfaces | `components/dashboard/EmptyBarnCard.jsx` (a loaded summary with zero horses) and `components/onboarding/SetupCompletePanel.jsx` (progress completed). Nowhere else. |
| 3 Decorative | `aria-hidden="true"`, `focusable="false"` on the SVG, no `tabindex`, no `role`, no accessible name, no handler, `pointer-events: none`, no text content. |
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

Stead is not readiness evidence and is never a reason to advance any gate.
