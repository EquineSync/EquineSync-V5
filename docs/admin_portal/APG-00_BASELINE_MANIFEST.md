# APG-00 / ADM-001: baseline manifest

Gate APG-00 · Task ADM-001 · Packet ADM-001-P1 (source, deployment and working-tree identity) · Section reviews RV-02, RV-11
Recorded 13 Oct 2026 by the Claude Code builder session. Every value below was read from git, GitHub Actions or commit statuses in this session unless marked otherwise.

## 1. Repository and build identity

| Item | Value | How obtained |
|---|---|---|
| Repository | `rianray2012-coder/EquineSync-V5` | `git remote` / `gh` |
| Local checkout (Founder working tree) | `/Users/rianray/EquineSync-V5` on `claude/f37-1-device-scoped-signout` at `5a28619` | `git status` |
| APG-00 worktree (this work) | `/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00`, branch `claude/admin-portal-apg-00` | `git worktree add … origin/main` |
| **APG baseline commit (re-pinned)** | **`b4ee8ef212037ed97bfa741d1f0578bac00e7444`** (`origin/main`, "F-37-1: sign-out disables only the signing-out device … (#398)"), re-pinned 13 Oct after review finding F2 | `git fetch; git rev-parse origin/main` |
| First pin (superseded) | `fcf03c31d00df63edb066037aa517162e3af9e05` (#397). Kept as dated evidence: the source revalidation was performed there | first `git rev-parse` |
| Plan's reviewed commit | `65c11dce52cd09252d8fc6bee8ea3dc2d9cea755` (plan Section 2) | build plan |
| Drift plan → first pin | 2 commits: `2f86de3` (#394, admin sidebar "Back to EquineSync" lands in a barn; frontend + roleLanding) and `fcf03c3` (#397, docs only) | `git log 65c11dc..fcf03c3` |
| Drift first pin → re-pin | 2 commits: `195ef1e` (#396, cutover log row 73, docs only) and `b4ee8ef` (#398, F-37-1). Files: `backend/notifications.py`, `backend/tests/test_fcm_push_notifications.py`, `backend/tests/test_native_shell_store_posture.py`, `docs/V5_PRODUCTION_CUTOVER_PLAN.md`, `frontend/src/native/pushRegistration.js` | `git diff --name-only fcf03c3 b4ee8ef` |
| Drift effect on plan findings | None. Neither drift range touches any file cited by S2–S13 or by the matrix: `git diff --quiet fcf03c3 b4ee8ef` holds for `platform_assist.py`, `helpers.py`, `support.py`, `routes/admin_portal/`, `admin_billing.py`, `admin_billing_actions.py`, `audit.py`, `permissions.py`, `pages/admin/`, `AuthContext.jsx`, `App.js`. Every cited line number still matches (section 5). | `git diff --quiet` per path + revalidation |

## 2. Deployed surfaces

| Surface | Environment | Deployed source | Evidence |
|---|---|---|---|
| API (Render) | production | `release/production` = `45e02eed032ecaa13a94bc1e5cfb943b282f6955` (promotion 73, merge of #395). Its tree differed from `main` at `2f86de3` only in docs, so production **code** equals `2f86de3`. `main` at `b4ee8ef` is ahead of production by #398 (F-37-1: `backend/notifications.py`, `frontend/src/native/pushRegistration.js`), which is not yet promoted. | Deploy workflow run `38373025112` (workflow_dispatch on `release/production`, job "Deploy production" success, 13 Oct 08:58Z); Render deploy id `dep-db6v5jij9qps73almgo0` from the run log |
| Web (Vercel `equine-sync-v5`) | production | `45e02ee` | Commit status "Vercel success" 13 Oct 08:59:44Z, deployment `BDLBFtncNjms71JWch132u8mLC77` |
| API (Render, Gate D app-development) | staging | `b4ee8ef` | Deploy workflow run `38379850632` (push to `main`, 13 Oct 09:56Z, success). Earlier: `fcf03c3` via run `38377327313` |
| Web (Vercel preview at the `main` alias) | staging | `b4ee8ef` | Commit status "Vercel success" 13 Oct 09:57:27Z, deployment `aoan5cae5EN2YANJmjFmGHpypWto` |
| iOS / Android shells | TestFlight / Play internal | **N/A for the admin build's bounded scope (D-13 accepted 13 Oct: admin is web-only). Identities stay unknown; native access is neither disabled nor verified.** Original finding: The shells bundle the web build (`frontend/capacitor.config.json`: `webDir: "build"`, `server.hostname` only, no remote `server.url`), so each binary carries the frontend of the commit it was built from. Source declares 1.0.1 (2) (`android/app/build.gradle:10-11`; iOS `MARKETING_VERSION`/`CURRENT_PROJECT_VERSION`, `project.pbxproj:306,313`). `native-builds.yml` last ran 11 Sep (shells are now built locally), so no CI record links an uploaded binary to a commit. | **Needed input:** for the current TestFlight and Play internal builds, the build number and the git commit each was built from (App Store Connect / Play Console + the local build record). Alternative: decision D-13 (admin release surface is the web browser only), which makes this row N/A for the admin build. |

**Evidence limits.** The rows above prove which commit each pipeline built and that the pipeline reported success. They are not independent runtime verification of admin behaviour. The production cutover log (`docs/V5_PRODUCTION_CUTOVER_PLAN.md`) now records row 73 on `main` (`195ef1e`): promotion 73, `45e02ee`, live 13 Oct 09:00Z.

## 3. Working changes preserved (not touched by APG work)

In `/Users/rianray/EquineSync-V5` (Founder checkout), at the start of this session:

- Branch `claude/f37-1-device-scoped-signout` with 2 commits ahead of `main` (`f0eea75`, `5a28619`; F-37-1 device-scoped sign-out), pushed to its remote branch. It was later merged to `main` as #398 (`b4ee8ef`) by its own workflow, not by APG work.
- Modified: `.claude/launch.json`.
- Untracked: `.claude/session-scripts/`, `.claude/worktrees/`, and many `Claude outputs/*.md` Cowork directive records.
- Other worktrees: `.claude/worktrees/posthog` (`claude/posthog-staging-on`), `scratchpad/promo70-wt` … `promo73-wt`.

APG work happens only in the `admin-apg00` worktree. Nothing above was modified, stashed or reset.

## 4. Environment and provider mode for APG evidence

| Item | Value |
|---|---|
| Local Python / Mongo | CLAUDE.md: Python 3.11 venv; Mongo 7 on `localhost:27017`. Memory notes (12 Sep, 10 Oct) report Homebrew `mongod` with a broken launchd service (start with `mongod --fork`). Local `mongod` was reachable on 27017 during this packet. APG-00 ran the **two test modules** `test_service_register_and_stead.py` and `test_platform_role_isolation.py`: **14 mixed local checks** (7 source/document scans, 4 unit/script tests, 3 in-process API tests on a fake database with mocked audit capture). That is not end-to-end, staging, production, MFA or durable-audit proof; deployed admin workflows were not verified. Canonical check record and raw runs: `APG-00_REVIEW.md`. |
| Default target for APG-01+ verification | Local test database (`DB_NAME=equinesync_test` set by `conftest.py`), then staging (Gate D app-development) for walkthroughs. |
| Provider mode for APG evidence | Stripe sandbox/test keys; store billing sandbox; Resend staging key (staging sends real mail since 21 Sep, so only controlled recipient addresses may be used). **No production data, provider call or customer message is used by APG-00.** |
| Production | Read-only identity checks only (git refs, Actions logs, commit statuses). No production datastore was queried. |

## 5. Plan source findings revalidated at `fcf03c3`

All CONFIRMED; line numbers unchanged from the plan. Detail and quotes in `APG-00_REVALIDATION.md`.

| ID | Finding | Status at `fcf03c3` | Owning task |
|---|---|---|---|
| S2 | Permissions page is a placeholder (`App.js:307`) | CONFIRMED | ADM-006 (matrix), ADM-047 (UI) |
| S3/S4 | Assist account view reads the full user row (`platform_assist.py:144`) and scrubs with its own `SENSITIVE_KEYS` (`:68-72`), which omits `mfa_pending_secret`, `mfa_recovery_hashes`, `mfa_trusted_devices` (incl. nested `hash`) and `session_version` from `USER_SECRET_FIELDS` (`helpers.py:48-56`) | CONFIRMED (source-level; no live incident claimed) | ADM-002 |
| S5 | Tickets are written with `submitter_user_id` (`support.py:122`); Assist looks up `user_id` / `created_by_user_id` / `requester_user_id` (`platform_assist.py:158-160`) and so misses them | CONFIRMED | ADM-004 |
| S6 | Dashboard turns query failures into 0 (`dashboard.py:99-104`) and MRR = Σ active `amount_cents`, no cycle normalisation | CONFIRMED | ADM-008, ADM-009 |
| S7 | `admin_billing.py:87-124` monthly-equivalent with catalog fallback; disagrees with S6 | CONFIRMED | ADM-008 |
| S8 | Integrations "healthy" from key presence / `SCHEDULER_ENABLED` / hard-coded `configured: True` (`integrations.py:104-170`) | CONFIRMED | ADM-009, ADM-026 |
| S9 | `AdminLogin.jsx:41-67` cannot complete an MFA challenge; `AuthContext.jsx:45-76` can | CONFIRMED | ADM-003 |
| S12 | `audit.record` fails open (`audit.py:148-173`) | CONFIRMED | ADM-005 |
| S13 | Reports group by `tier` (`reports.py:157-164`); billing uses `plan_tier_code` (`admin_billing.py:231`) | CONFIRMED | ADM-008 |

## 6. Canonical handoff and AI work ownership (ADM-001 acceptance item)

- **Canonical records:** `docs/admin_portal/APG_BACKLOG.csv` and `docs/admin_portal/APG_GATE_REGISTER.csv` (working copies of the dated pack). The dated originals stay unchanged in `docs/admin_portal/pack_2026-10-13/` with their `SHA256SUMS.txt`.
- **Handoff file:** `docs/admin_portal/HANDOFF.md` is the single note a Codex or Claude Code session reads first and updates last.
- **Ownership rule:** one active writer per packet, in its own worktree and branch named `claude/admin-portal-<packet>` or `codex/admin-portal-<packet>`. The writer is named in the HANDOFF "Active writer" line. A reviewer session works read-only against the pushed branch.
