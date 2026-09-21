# EquineSync Stead: options note for the founder (FD-2026-09-20-09)

Status: **answered 20 September 2026, FD-2026-09-20-29: recommendations accepted with implementation clarifications** (below the table). Built the same day as V5 Stead 1.0.0; the V0.3.1 material arrived that evening and is accessioned, so the badge is the canonical mascot (`docs/STEAD_DECISION_NOTE.md` section 4). Original text: options put to the founder, 20 September 2026. Nothing is built until the founder answers the six choices below; the decision note authorizing V5 scope (prerequisite 1) is the founder's, and the accession-or-supersession record (`docs/STEAD_DECISION_NOTE.md`, prerequisite 3) is unchanged: the V0.3.1 component is accessioned by exact bytes through `backend/scripts/stead_accession.py` or the fresh build proceeds under the recorded supersession. Stead is functional before the pilot opens, on production, behind `REACT_APP_ENABLE_STEAD`, and is never readiness evidence.

The hard constraints are not options and are restated at the end; every option below is chosen inside them.

## The six choices

| # | Choice | Options | Recommendation | Why |
| --- | --- | --- | --- | --- |
| 1 | **Form** | (a) hidden easter egg; (b) onboarding companion; (c) visual badge; (d) animation; (e) command trigger; (f) a mix | **(c) a still visual badge, with (d) a single short reveal animation the first time a surface earns it**, nothing else in G1 | A badge is decorative, needs no interaction contract, cannot hide status, and passes the reduced-motion rule trivially. A companion or command trigger adds copy, focus management and accessibility obligations that belong after the pilot, when there is evidence of where people linger. |
| 2 | **Surfaces** (from the allowlist) | onboarding completion; dashboard empty state; low-risk help moment; non-critical preference confirmation; hidden brand interaction | **Onboarding completion and the dashboard empty state only** | Both are moments where nothing is pending and no warning can be displaced. Help moments and preference confirmations sit next to real messages; a hidden interaction is a form choice, not a surface, and is declined under 1. |
| 3 | **Interactive or decorative** | interactive (focusable, has an accessible name and a dismiss action) or decorative (`aria-hidden`, no focus, no click) | **Decorative** | Decorative Stead cannot capture focus, cannot be mistaken for a control, and needs no keyboard path. The animation, if kept, is the only motion and honours `prefers-reduced-motion` by rendering the still badge. |
| 4 | **Flag scope** | per environment; per tenant; global | **Per environment (`REACT_APP_ENABLE_STEAD` at build time), Gate D first, production on before pilot open** | A per-tenant flag needs a settings surface and a backend read, and the decision says no backend involvement. Per environment matches how every other front-end flag is handled and gives the screenshot pass on Gate D before production. |
| 5 | **Analytics** | none; a single impression event; per-surface events | **None in G1** | Stead is not readiness evidence and must never become a reason to advance a gate; an impression counter invites exactly that reading. Revisit with the marketing gate if a brand metric is wanted. |
| 6 | **Accession approver** | founder; founder plus the engineering session as witness; the multi-round expert review | **Founder, with the engineering session producing the manifest** | The accession script produces the byte-exact manifest and the founder approves the record; the expert review is for privacy and security under D-V12, not for a decorative asset. If the V0.3.1 artifact is not supplied, the build proceeds under the recorded supersession and the note says so. |

## The founder's clarifications (FD-2026-09-20-29)

1. The badge is canonical; the animation is presentational, carries no product meaning, needs no backend and no durable cross-session state, and is suppressed under reduced motion. (Build: the reveal cap is per browser session in `sessionStorage`, not `localStorage`.)
2. "Dashboard empty state" means a successfully loaded, non-error empty state; never in place of or beside loading, offline, permission-denied, API-failure or other failure messaging.
3. Decorative only: non-focusable, non-clickable, hidden from assistive technology, no accessible name, no action, no information needed to use EquineSync.
4. Per-environment front-end flag; staging first; production before the pilot after the visual, accessibility, reduced-motion, approved-surface and denylist checks pass. No per-barn setting, no backend.
5. No analytics in G1; Stead is evidence for no release, product, adoption or gate decision.
6. Founder approval suffices; engineering produces the byte-exact manifest and verification evidence. No expert review.

The denylist remains controlling; accession evidence confirms decorative accessibility, reduced-motion behaviour, and that dashboard Stead appears only in a valid successful empty state. V0.3.1 artwork not supplied: a fresh superseding version proceeds under the existing supersession record. Nothing beyond this narrow scope is authorized.

## What the build is, on those answers

- One component, `frontend/src/components/Stead.jsx`: the still badge, the optional first-reveal animation, `aria-hidden`, no props that carry status.
- One policy helper, `frontend/src/lib/steadPolicy.js`: `steadAllowed(route, surfaceState)` returns false on every denied surface (medication, injury or incident, safeguarding or minor or guardian, payment approval, security, legal or document signature, outage, degraded or failed write) and on any surface carrying a pending warning; the flag is read there and nowhere else.
- Denylist tests land before any surface: a test per denied surface asserting the helper refuses it, and a rendering test that the badge never mounts while a warning or an unsent state is on screen. Frequency cap: the reveal plays at most once per browser (localStorage), then the badge is still.
- Screenshot set on Gate D: desktop and mobile, light and dark, reduced motion, for both surfaces. Then production on, before pilot open (FD-2026-09-20-26 sequencing).
- No backend change of any kind.

## Hard constraints (unchanged from V4, not options)

Never renders on a medication, injury or incident, safeguarding or minor or guardian, payment-approval, security, legal or document-signature, or outage, degraded or failed-write surface; never implies success before the server confirms; never hides status or a warning; reduced motion honoured; frequency caps and a dismiss path if it animates (the recommendation above keeps the animation to a single first reveal, so the dismiss path is the reduced-motion still); accessible name if interactive (declined under 3). Denylist tests before any surface. Stead is not readiness evidence and never a reason to advance any other gate.

## How to answer

Six numbers with a letter or a word each, for example: "1c+d, 2 onboarding and empty state, 3 decorative, 4 per environment, 5 none, 6 founder". Or "recommendations accepted". The build is half a week after the answer and the decision note authorizing V5 scope.
