# Stead Gate D screenshot set, 21 September 2026 (Directive 20, Part C)

Nine shots of V5 Stead 1.0.0 on staging (`equine-sync-v5-git-main-equine-sync.vercel.app`, main at `00c8cea`, flag on Preview/`main`, API `equine-sync-financial-assurance-staging.onrender.com`). Taken by the engineering session with `backend/scripts/stead_gate_d_capture.py` (Python Playwright, Chromium, tokens injected into `localStorage`, colour scheme dark for the shell chrome). Every shot asserted the badge's DOM contract before the image was taken; `results.json` beside the images carries the assertion output and the run log with addresses removed.

## The set

| File | Route | Conditions | Asserted |
| --- | --- | --- | --- |
| `C5_dashboard_empty_desktop_motion.png` | `/dashboard/facility` | 1440x900, reduced motion off | surface `dashboard_empty_state`, reveal `once`, aria-hidden, alt empty, 0 focusable, second load in the same session `still` |
| `C6_dashboard_empty_desktop_reduced.png` | `/dashboard/facility` | 1440x900, reduced motion on | surface `dashboard_empty_state`, reveal `still`, aria-hidden, alt empty, 0 focusable |
| `C7_dashboard_empty_mobile_motion.png` | `/dashboard/facility` | 390x844, reduced motion off | surface `dashboard_empty_state`, reveal `once`, aria-hidden, alt empty, 0 focusable, second load in the same session `still` |
| `C8_dashboard_empty_mobile_reduced.png` | `/dashboard/facility` | 390x844, reduced motion on | surface `dashboard_empty_state`, reveal `still`, aria-hidden, alt empty, 0 focusable |
| `C1_onboarding_complete_desktop_motion.png` | `/setup/facility` | 1440x900, reduced motion off | surface `onboarding_completion`, reveal `once`, aria-hidden, alt empty, 0 focusable, second load in the same session `still` |
| `C2_onboarding_complete_desktop_reduced.png` | `/setup/facility` | 1440x900, reduced motion on | surface `onboarding_completion`, reveal `still`, aria-hidden, alt empty, 0 focusable |
| `C3_onboarding_complete_mobile_motion.png` | `/setup/facility` | 390x844, reduced motion off | surface `onboarding_completion`, reveal `once`, aria-hidden, alt empty, 0 focusable, second load in the same session `still` |
| `C4_onboarding_complete_mobile_reduced.png` | `/setup/facility` | 390x844, reduced motion on | surface `onboarding_completion`, reveal `still`, aria-hidden, alt empty, 0 focusable |
| `C9_denied_route_medications_desktop.png` | `/medications` | 1440x900, reduced motion off | no `stead-badge` in the DOM |

The reveal plays once per browser session: in every "motion" shot a second load of the same route in the same session returned `still`, and every reduced-motion context returned `still` on the first load (FD-2026-09-20-29 answers 1 and 2; NAV-REQ-018 and -019).

## Accounts and residue on staging

- **Empty-barn dashboard (C5 to C8):** a fresh `barn_owner` created through `/auth/signup` (marketplace signups land in the primary barn, which held zero horses and nothing pending), approved from the review queue with the staging platform login, and marked verified by the founder with `backend/scripts/mark_email_verified.py` because staging sends no mail (below). Login `UAT_STEAD_GATE_D_LOGIN_STAGING_2` in the vault. A first attempt, `UAT_STEAD_GATE_D_LOGIN_STAGING_UNVERIFIED_1`, was registered on a UAT mailbox that does not exist and stays unverified and unusable. The greeting in these shots reads "Good afternoon, Stead" because the account's display name is "Stead Gate D"; cosmetic only.
- **Setup-complete panel (C1 to C4):** the UAT facility admin on the UAT barn, whose horses already existed. A barn owner lacks `barn:manage`, so it cannot clear the barn-name blocker; the fallback in the capture script cleared the UAT barn's five blockers (name "Stead Gate D Stables", one stall, one owner "Gate D Owner", one AM feed template, review marked complete), completed setup, took the shots, and reset that admin's onboarding progress so the concierge state recorded on cutover day is restored. The barn name and the three records remain.
- **Denied route (C9):** the same barn owner on `/medications`.

The two surfaces cannot coexist on one barn at one moment: completion requires at least one horse and the empty card requires none.

## Staging finding (for a founder decision)

Staging runs with `APP_ENV=production`, so it enforces email verification and never returns the developer verification token, while its mailer logs `[mailer:DEV] Email NOT sent (RESEND_API_KEY missing)` for every message (Render logs, 21 Sep 20:52Z, both the confirmation and the welcome mail for this account). The logged preview is only the mail's HTML head. Result: any account created through the product on staging can never sign in; only seeded logins work. Pilot UAT will hit this the first time a tester registers rather than uses a seeded login. Two candidate fixes: a sandbox Resend key on staging, or `ENFORCE_EMAIL_VERIFICATION=false` there. Until decided, `backend/scripts/mark_email_verified.py` (one account, BEFORE/AFTER, audit entry `auth.email_verified.operator` with the operator's reason, refuses production without `--allow-prod`) is the operator path; the founder ran it twice for this account, so two audit entries exist.

**Closed 21 Sep 2026 (Directive 21, founder decision FD-2026-09-21-29).** Cowork created a sending-only Resend key `staging-2026-09-21` scoped to `equine-sync.com`, stored it in the vault as `RESEND_API_KEY_STAGING`, set `RESEND_API_KEY` and `RESEND_FROM` (`EquineSync Staging <hello@equine-sync.com>`) on the Render staging service, and redeployed (`dep-daotlih42hec738513fg`, main `b623824`, health 200). Proof: a password-reset mail for the Gate D account left staging from `EquineSync Staging` and shows delivered in Resend (id `01a0c6c1-72f8-7635-9d8f-8136b8516ecf`); the founder's receipt is filed (redacted screenshot, `EquineSync-ops/evidence/directive21/`), which closes the directive. Verification enforcement stays on. `mark_email_verified.py` remains the production support path only. Two notes from the hand-back: the mailer wrote no log line on a successful send (fixed the same day: `[mailer] sent` and `[mailer] send failed` lines with the address masked), and the reset link points at the `git-main` preview alias, which is the intended staging front end.

## Repeating the set for production

Before pilot open the same script runs against production with `GATE_D_EMAIL_BASE` set to an address the founder reads, after the production flag is set under its own founder go. Production sends mail, so the verification step completes by clicking the link; the operator script is not needed there.
