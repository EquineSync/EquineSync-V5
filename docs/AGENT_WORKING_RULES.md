# Agent working rules (Claude and ChatGPT)

These rules apply to every AI agent working on this repository: Claude sessions on the founder's main Mac and ChatGPT (Codex) tasks on the founder's other Mac. The founder approved them on 21 Nov 2026. `CLAUDE.md` and `AGENTS.md` hold the setup notes; this file holds how we work together.

GitHub (`EquineSync/EquineSync-V5`: issues, PRs, CI) is the only thing both Macs share. Nothing here depends on a file outside the repo.

## 1. Roles and the two paths

- **The founder** makes decisions and approves production deploys (the GitHub "Production" environment), 1Password reads and Stripe actions.
- **The lead** (a Claude session) runs the merge queue, makes rulings, posts founder questions and reads every head before it merges, whoever wrote it.
- **One path to main.** Only the lead merges to `main`, pinned to the exact head it read (`--match-head-commit`), after the gate passes on that head.
- **One path to production.** Nothing goes onto `release/production` except a promotion PR, which the lead merges with the founder's OK. Workflow and rollback changes go to `main` first.
- **Stand-in lead.** While Claude is out of credits, ChatGPT may act as lead under these same rules. It records every merge and ruling on the pinned issue **"Stand-in lead log"**, and Claude re-reads them when it returns. Production still needs the founder's approval.
- **No production access** from the other Mac: no production database URLs, Render keys or live Stripe keys there.

## 2. The board (GitHub issues)

- One issue per item, labelled `lane:claude` or `lane:chatgpt`, and `area:<group>`.
- **Claim** an item before starting it: add `claimed` and comment the branch name. Never start an item someone else has claimed.
- **Questions for the founder:** write them on the issue and add `needs:founder`. The lead posts them on the founder's page with a recommended reply and posts the answer back word for word, with its time. Never act on a guessed answer.
- **A file in the other lane's area:** stop and ask on the issue. The lead decides who takes it.

## 3. A change, step by step

1. Branch from `main` (`codex/<item>` or `claude/<item>`) in its own worktree. Never edit in the main checkout.
2. Write the test first, and make sure it fails for the reason you expect. Then write the code.
3. **Mutants:** break the core rule, one way at a time. Each must be caught by the test you meant to catch it.
   - Run the clean suite first; restore every mutant in a `finally`.
   - A mutant that survives means a test is missing. Write the test, don't delete the code.
4. **Independent review** of the frozen head.
   - Money, privacy, safety, sign-in and authority changes are reviewed by the *other* tool (Claude reviews ChatGPT's work and the reverse).
   - Check a reviewer's claim on fresh `main` before repeating it.
5. **Open the PR as ready,** with:
   - the founder's rulings quoted with their times;
   - the evidence;
   - what the PR doesn't prove.
   Mark it ready only after the push's CI run has started.
6. **Read the gate run on the exact head.** "Backend known-failure non-regression gate" must read **success** on that SHA. A cancelled, superseded run still shows a red "fail"; find the live run.
7. **Hand the head over:** comment `Head for the lead: <full 40-character SHA>` on the issue, with the gate run, the review and the PR link. Add `lead-review`. **Push nothing more.** Any change after that is a new head, sent before pushing.
8. After the merge: close the issue and remove your worktree. Local branches are shared by all of a checkout's worktrees, so delete only yours, by name.

**Never:**
- GitHub's "Update branch" button. Its merge commit blocks Vercel deploys; merge `main` with git.
- A PR that conflicts with `main`. It gets no CI, so only Vercel rows show.
- An edit to a script while it is running.

## 4. Tests and the known-failure gate

- The baseline (`backend/tests/ci_known_failure_baseline.json`) is never expanded automatically.
- **The gate fails on anything time-dependent:**
  - no clock values (`now()`, local dates) in `parametrize` ids;
  - no `pytest.skip` that depends on the time of day;
  - pin `task_engine.now_utc` with a `-p` plugin;
  - never pair a fixed seed date with a rolling window.
- **Some tests don't run where you'd expect:**
  - Tests in `backend/tests/live_test_allowlist.txt` don't run in the gate; check every test you rely on.
  - `*_TEST_MONGO_URL` files skip locally but run in CI.
- **Changes reach further than the file:**
  - A changed route can break tests found by grepping the **route**, not the file name.
  - Backend tests pin frontend source lines; grep `backend/tests` for any frontend line you change.
  - `test_no_landing_page_modified` reads `git diff`, so a landing change needs that test handled.
  - A new core module, or a changed shared helper's signature, needs the full suite: other tests import it by name.
- **Running tests yourself:**
  - Use a fresh test database. A reused one shows false failures.
  - Keep the full log of a background run (no `| tail`).
  - `-rs` alone hides FAILED lines; use `-rfEs`.

## 5. Words on screens

- **Copy is true of today's code.**
  - A founder rule can describe something not built yet: check the code first.
  - Where today and the plan differ, use words true of both.
  - Marketing pages are the exception: they are written against the full launch build (founder, 11 Nov 2026).
- **Lessons and credits:**
  - A late cancel is not a cancel. Keep them apart, and ask the founder when a rule could fold one into the other.
  - Never say the trainer decides about credits, or that a late cancel won't use one.
- **A promise on a screen must reach the reader:** follow it to the screen that keeps it, and never point to a place that doesn't exist.
- **Status needs words:** dots and colours alone are under 3:1 contrast.
- **Colours:** no `platinum`, `inkSoft`, amber or `graphite` text (graphite is a border colour). Use `inkMuted` on light backgrounds. Combining brand colours is fine.

## 6. Privacy and safety

- Never echo a safety stop's reason, a private note or any private value in a reply, a refusal, a notice or a log. Refusal text reaches delegates and guardians.
- Fence outcomes, not safety checks. A per-person filter on a shared read can hide a stop that must apply.
- Switches go inside the chokepoint (for example `resolve_delivery_recipients`), not after it.
- Seed only states the product can reach. Fixture state is not product state.
- A legacy field that requests could once write is untrusted.
- Never print a value read from a vault that you haven't validated.

## 7. Founder answers

- Quote them word for word, with their time in UTC, taken from `date -u` or the source, never estimated.
- Before asking, grep `main` and the records for an existing rule by its code (C87, QR-013 and so on).
- Paraphrase a requirement from its text, never from its title.
- **Pre-pilot (founder, 18 Nov 2026):** there are no live users. Fixes ride the normal queue, and no counts or smokes are run just to size customer impact.
- [Standing founder authorization for synthetic accounts and data](https://github.com/EquineSync/EquineSync-V5/issues/1586#issuecomment-7448262726), 2026-12-06 00:09:03 UTC. “Please notify all thread and keep this as standing rule- thread are authorized to create any synthetic account or data as needed”
  Every current and future EquineSync thread may create synthetic accounts or data needed for its assigned work without separate fixture approval. Carry this authorization into handoffs.

## 8. The machine

- **Each Mac has its own limits:**
  - Claude: at most 4 sessions, workers included; test ports 27100–27199.
  - ChatGPT: at most 2 tasks at once; test ports 27200–27299; `DB_NAME` and replica-set names prefixed `codex_`.
- **Disk and memory:**
  - Tell the founder if free disk is under 20 GB.
  - No wide test runs or mutation batches under 6 GB free.
  - Start nothing new while macOS reports memory pressure as raised. The check is Activity Monitor's Memory Pressure graph: green is normal; yellow or red means wait. On the main Mac, `sysctl -n kern.memorystatus_vm_pressure_level` printed `1` at rest (macOS 27.3, 21 Nov 2026), so there a reading of `1` is normal and **any other value means wait and check Activity Monitor**. Only the normal value has been confirmed on this build; on any other Mac, use Activity Monitor. `memory_pressure` prints only the free-memory percentage, not the level. macOS grows swap as needed, so the swap figures on their own are not the signal; free disk (above) and the pressure level are.
- **Processes:**
  - Never use the standalone MongoDB on 27017.
  - Stop every `mongod` you start.
  - Kill only your own process ids, never by pattern.
- **The shell is zsh:**
  - An unquoted `$var` doesn't split.
  - `"$C:refs/…"` is read as the `:r` modifier; write `"${C}:refs/…"`.
  - Guard `rm -rf` with `"${VAR:?}"`.
  - No `&` inside a background run.
  - There is no `timeout` command on macOS.
