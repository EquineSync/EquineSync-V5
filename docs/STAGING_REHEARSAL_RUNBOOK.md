# Staging rehearsal and governed restore validation

Status: **Prospective operating runbook — not execution admission**. Source baseline `e19b538c7907c6d3d770d3162ea94e00f8db482b`, including the independent trainer scheduler in `43d35fa88960b3c4516e06f0a17f9d67e4691dba`; documentation updated 24 October 2026. This is a source-bound procedure, not a deployment or restore observation.

This runbook governs future separately admitted restore validation. It preserves the September rehearsal record and later isolated restore receipts at their original scope. Its steps describe future separately admitted work; it authorizes no new capture, decryption, restore, application start, provider action, settings change or cutover.

## 1. Scope, authority and owners

REL-P2 covers **FF-44-R003 / FF-44-AC003** (backup specification/evidence), **FF-44-R004 / FF-44-AC004** (restore reconciliation), and **XF-AC031** (restore leaves outbound effects disabled). It provides the compatibility handoff for **FF-44-R005 / FF-44-AC005**, whose release decision remains with REL-P3/G3. Primary fixtures are **FF-44-FX01** and **XF-FX01**, bound to exact synthetic values before execution. Retained stages remain G0/cutover for backup/restore and each related capability's existing approved stage.

Use the exact family definitions retained by Task1: feature specification SHA256 `5c9be5a2829a02adfacfb854fbe5b60ba06ba335949322b1fcc87ae352b0c0f9`; acceptance cases SHA256 `c414f5554cd0ce73e8abf1c649c0e0d41c6c4b987aeb7c9078a5614662eab03e`; cross-family cases SHA256 `a4fd91481a322aad76d81f553a088b527d7d7bfa1f6d2766f0a6b40cba6dfde6`. Documentary completion does not establish runtime acceptance.

Existing responsibilities remain:

- G3 coordinates the source composition, one writer per shared path, exact execution admission, integration and release. Implementation and independent review remain separate.
- Rian Ray holds operational backup/restore/cutover custody. The exact operator and reviewer for a new run must be named in that run's record; a historical operator is not a fresh assignment.
- Finance owns invoice/payee/payment truth; Communications owns dispatch truth; Care/access domain owners supply effective-date, relationship and held-file oracles. REL-P2 consumes their approved interfaces and evidence.
- Private recovery/key-custody evidence comes through R39 and integration effect contracts through I1. No second implementation of their queues, receipts, dispatch or private recovery is introduced.
- FF-44-P01 operating values come from the selected approved operating policy and its accountable lead with the implementation lead. The retained prerequisite does not require an automatic new Founder question.

The incident-response packet, API/bank/calendar additions and native/PWA scope remain deferred. A Finance profile denial is not retried through this runbook or another host/harness.

## 2. Required bindings before execution

Record the following in an exact run manifest. Unresolved values remain null with an owner and evidence request; they prevent governed readiness, rather than being filled with assumed defaults.

| Binding | Required evidence | Binding status for this source update |
| --- | --- | --- |
| Source and build | Exact source commit/tree, actual app/helper hashes, frontend build if used, immutable candidate review, configuration and schema versions | Source assessment pin above only; no new runtime candidate admitted |
| Policy and objectives | Approved policy reference/version; included/excluded stores; capture consistency boundary; backup cadence and retention; encryption/access/isolation rules; RPO/RTO values, measurement start/end and permitted evidence for assessing each | FF-44-P01 values not bound in this increment; do not invent numbers |
| Owners | Exact operating lead, run operator, independent reviewer, domain reconciliation owners and final cutover approver | Existing role ownership above; specific run assignment pending |
| Capture identity | Original capture window, source metadata separate from code attestation, cipher artifact/receipt/helper hashes, independent object/index manifest references and key-custody reference | Existing historical receipts available; new capture not requested |
| Target and effects | Exact isolated target, synthetic fixture identity, owned-resource custody, bounded startup/command expectations, all job/provider effective states, network/provider restrictions, permitted state changes | New target and effect contract not admitted |
| Compatibility | Source schema vs intended restored build and proposed previous build; migration/index differences; retained command/dispatch/provider receipts and key/config dependencies; explicit old-reader/old-writer behavior | Per-candidate evidence pending from G3/REL-P3 and domain owners |
| Recovery disposition | Stop authority, treatment of uncertain results, immutable evidence retention, authorized scoped cleanup and artifact custody | Must be bound before a run |

Missing RPO/RTO measurements are not inferred from a tool's elapsed time. A live dump's start/end interval is not an atomic capture point. Provider databases, R2 objects, environment secrets, database users/roles and private-recovery keyrings are not included unless the exact manifest and custody evidence say so.

## 3. Existing evidence and its limits

| Evidence | What was recorded | What it does not establish |
| --- | --- | --- |
| September 17 rehearsal, `docs/STAGING_REHEARSAL_RECORD_2026-09-17.md`, source `e0a6e155976866b3d5890996e0668ff5f4bb64b0`; later docs-only `f6511be` | Ready/index/login observations and selected UAT; zero migration/retention candidates; later boot evidence for byte-identical code | Current-source acceptance; all RF19 rows; absent-data lesson/true-unrelated-horse cases; default-off restored-worker behavior |
| September 18 cutover backup, `docs/CUTOVER_DAY_RECORD_2026-09-18.md` | 93 collections, 852K gzip and integrity checks | Complete restore/invariant acceptance or current RPO |
| Item2 private recovery, `docs/EVERYDAY_ITEM2_IMPLEMENTATION_2026-10-14.md`, backend `5154799b93ad9bf87f7618c00116794828e9940a` | One 1,688-byte encrypted BSON row copied/restored; original/copy/file/restored hashes and AES-GCM decryption matched using independently custodied key | All keyring/object/device coverage or full-service recovery |
| October 19 family-pre-release-e438 restore, baseline `e438b8e5a73fc3befe081d5ab77dee1ef4df5241` | 131 collections, 4,043 documents, 317 indexes, zero failures; local process stopped; scoped plaintext-copy cleanup recorded | Point-in-time or business invariants; candidate is null, not an asserted release |
| October 19 pre-PR460 restore, baseline `35d539362b3dd25df2f5351ec5d1707b9d5a7ec7` | 131 collections, 4,056 documents, 317 indexes, zero failures; TTL disabled and local process stopped | Point-in-time capture, independent index equivalence, R2/provider/recovery-keyring recovery, domain invariants or current-source acceptance |

The last receipt is `/Users/rianray/EquineSync-ops/restore-tests/pr460-pre-release-35d-20261019/20261019T093343Z-64e32ea5/Restore_Receipt.json`, SHA256 `dedf1fce0674c67254d39a1db3bcfb5f54626c65be6441a65cb68716bcf01f71`. Its ciphertext hash is `cd0bdda35a2aa7288d8cc5c774bc54d76a03febe0480f9117ffe964013f5d2b9`; backup receipt hash is `704452203f4593dc0379a81cc3287a0dc136b2cb93df9822c1e63aa2a93faae3`. These identify a saved result, not authority to read/decrypt the archive. Its receipt reports private restored files retained pending cleanup; a later disposition must be evidenced separately.

Reuse the existing reviewed encrypted backup/isolated restore helper lineage. Do not build a new backup service or reinterpret the older `backend/scripts/rehearsal_restore.sh` gzip workflow as the encrypted October workflow.

## 4. Future controlled sequence

Each gate requires exact reviewed evidence before its dependent action. A completed gate permits only the next separately admitted step, never an automatic release.

### A. Freeze evidence and approve the synthetic fixture contract

1. Pin current source/helper/policy and immutable input manifests. Preserve original captures, dates and all prior failures.
2. Bind the approved operating objective, exact synthetic fixture rows/objects and independently authored expected results below. Domain owners approve their semantics.
3. Reuse existing reviewable receipts where applicable, explicitly retaining exclusions. Determine whether additional capture is needed; do not take a new backup by default.
4. Name the run owner and reviewer, the permitted environment, exact resources and stop/recovery disposition. Prior review of another source or attempt is not portable admission.

### B. Establish isolated restore without application replay

1. Use only the already reviewed restore helper selected by the existing owner. It must bind exact artifact/receipt/helper identities and a fresh approved isolated target before use. No unrestricted destination substitution.
2. Restore no application workers or provider connection. Do not import or boot the application merely to inspect the copy.
3. Keep TTL/destructive retention inactive while preserving original expiry/history values. TTL suppression does not make expired grants current and does not authorize held-file deletion.
4. Record restore completion separately from invariant validation: tool exit, document failures, actual counts, index comparison against an independent manifest, object hashes/presence, exact target and closure facts.
5. Any unknown or partial result is retained for inspection; no overwrite, new run ID, reseed or automatic retry.

### C. Reconcile records, objects and authority

Use read-only validation or separately approved synthetic domain calls; do not infer domain truth from aggregate counts.

- Object and reference integrity: independent manifest vs actual object hash/presence, record references, held-file retention and access. Missing or mismatched objects remain explicit readiness failures.
- Current authority: compare relationship/grant validity to the bound current evaluation clock, preserving original effective dates and source clock. A once-valid snapshot is not a present grant.
- Financial and legal history: domain-owned invoice/payee states, agreement versions, completed-provider references, audits and stable operation identities retain their meanings. A restored earlier database cannot erase an external payment.
- Private recovery: custody references and supported decryptability must be proven for the selected synthetic record without logging keys/content. One historical row proof cannot certify every key version.
- Queued effects: enumerate selected queued/unknown/completed notice/payment receipts with the responsible domain owner. Never bulk mark them successful, delete receipts or make stale work eligible solely because it was restored.

### D. Admit any application validation separately

The old September instruction to leave `DISABLE_*` flags unset does not apply to future governed restore validation. All restored jobs and provider effects start disabled. The expected effective states must be verified against the exact candidate and actual run, not merely listed in a plan.

At this source pin, `lifespan.py` has explicit controls for task materialization, notifications, owner digest/weekly recap, nudges, care reminders, provider and barn invoice automation, subscription-email dispatch, dunning, community escalation and retention. The trainer's independent global opt-in remains disabled, and `RETENTION_JOB_APPLY` remains false. The AI workflow cleanup consumer uses its own `enabled()` function; its effective state must be resolved in the current source contract. This list is an inspection inventory, not a complete ready-to-apply environment file. The inventory includes the independent trainer loop introduced by REL-P1; refresh it for any later source change.

Before any process starts against restored data, run `python backend/scripts/restore_preflight.py --env-file <target env>`. It reads only the switch names declared in `backend/core/background_jobs.py` (every loop `lifespan.py` starts, kept in step by `backend/tests/test_background_jobs_registry.py`, plus `RETENTION_JOB_APPLY`, `TWILIO_SMS_ENABLED` and `PROVIDER_KYC_EXTERNAL_NOTIFICATIONS_ENABLED`), and the provider credentials that let startup or a request reach a provider (`STRIPE_API_KEY`, `RESEND_API_KEY`, Twilio secrets, `FCM_SERVICE_ACCOUNT_FILE`, `OPENAI_API_KEY`, `ATTIO_API_KEY`). It reads the file with python-dotenv as `server.py` does, lets the process environment win as `load_dotenv` does, counts an unusual opt-in value as on, prints on/off or present per name and exits non-zero if anything would start or any credential is present. `--allow-credential NAME` admits a credential the run manifest names; `--print-disabled-env` prints the all-off switch settings. It never prints a value and starts nothing. A passing preflight covers background loops, effect switches and credential presence only. With `STRIPE_API_KEY` set outside production, startup's catalog check (`billing_provisioning.ensure_stripe_catalog`) can create Stripe Products and Prices, and startup also runs one `materialize_all()` whatever `DISABLE_TASK_MATERIALIZER` says. Those and the other startup mutations are covered by the next two paragraphs. At boot, the `background jobs:` log line records the same per-job states. One job can run while that line says off: with `ATTIO_API_KEY` set and barns already sent to Attio, `attio_barn_sync` starts to take back what it sent, and logs a line of its own. Keep the key out of a restored copy.

Worker switches do not suppress all startup effects: current startup includes email verification and membership/barn backfills, initial task materialization and catalog writes before background loops. A fresh application validation therefore needs an exact startup mutation manifest, independent expected state and an approved isolated fixture. Do not restart a retained or spent fixture as “read-only.”

The current `/api/health/ready` makes no provider call: beside a database ping it reads settings only, and its Stripe block is configuration only, `configured` and a test or live mode taken from the key's prefix (`_stripe_configuration` in `backend/routes/system.py`). The legacy collector optionally POSTs `/api/auth/login`, which is not assumed to be free of authentication effects; bind the permitted actions before invocation. A test-mode key alone does not prove provider identity, safe replay or denied external effects.

For zero-provider synthetic cases, use the existing owner's admitted finite effect-observation mechanism and fixtures. Do not copy a previously denied Finance profile, substitute hosts, relax restrictions or create an alternate harness. If the required environment capability is unavailable, retain the case as Not run and report the exact blocker.

For a dormant calendar restore target, omit both `calendar_import` and `calendar_private_links` from `TRAINING_FEATURES`, leave `CALENDAR_LINK_RETENTION_ENABLED` unset or false, and set `DISABLE_CALENDAR_LINK_EXPIRY=true` before preflight and startup. Verify the first two settings separately. The restore preflight checks the explicit worker shutdown switch. Live rollback keeps retention running until saved credentials and owed notices clear. [Calendar operations](CALENDAR_PRIVATE_LINKS.md)

### E. Execute only the bound acceptance assertions

The stored half of each planted fixture is checked with `python backend/scripts/restore_invariants.py` (FF-44-R004 Run 2). It takes a JSON spec of the fixtures as bound with each domain owner, reads only rows pinned to an `rr-` id and only the fields a check names, connects to a local host unless `--allow-host` names the one target, refuses a user holding anything beyond read roles, and writes nothing. Run `--stage before` on the copy after planting and `--stage after --before <record>` on the restored target. Behaviour only the running application shows is declared as `app_check` and reported "not checked here", never as a pass.

| Controlled variant | Exact requirement/case | Expected evidence and pass condition |
| --- | --- | --- |
| Missing object plus approved synthetic objective | R003 / AC003, XF-AC031 | Manifest names the absent object; mismatch remains visible; backup not labelled fully verified. Objective result is measured against its policy reference. Missing policy yields “not assessed,” not a pass. |
| Queued invoice email plus expired grant | R004 / AC004 | Restore preserves timestamps/history; grant denied at current clock. A bounded attempt to process selected queued work produces zero automatic outbound/payment effects and a truthful held state. |
| Queued payment/notice, completed provider receipt, held file | XF-AC031 | Missing object and stale authority visibly block readiness; held file unchanged; existing provider completion reconciled, never repeated or pretended reversed; queued/unknown work held. |
| Key unavailable, wrong key or corrupt archive control | R003/R004 supporting failure coverage | Existing reviewed tooling stops before making a target eligible; no “restore verified” result and no lost original artifact. These controls supplement, not replace, AC003/004. |
| Restore succeeds but old build cannot read a new field | R005 / AC005 handoff to REL-P3 | Compatibility hold before cutback; selected completed payment stays completed; no unapproved capability activation. Exact previous/current builds and data-schema evidence attached. |
| Correction to a missing object or resolved outcome | Same originating case | Revalidate a specifically admitted delta against the same durable operation identity/history. Preserve original failed/unknown observation and per-variant effect counts; no silent fixture reset. |

Zero effects requires witnessed attempted dispatch and resulting state under the admitted controls; an idle disabled worker or empty database alone does not execute AC004. A failure control may pass because it correctly holds readiness; this does not make the restored system ready.

This documentation update executes none of these rows. Full canonical statuses remain Not run until their complete procedure is independently reviewed at the actual build/environment.

### F. Compatibility and release handoff

REL-P3/G3 receives the immutable restore record plus:

- capture/helper/current/previous build identities and source/schema/config/key-reference differences;
- migration/index compatibility and the behavior of old readers and old writers on restored data;
- no-double-effect evidence for completed provider actions, durable receipts and unknown outcomes;
- exact flags and activation authorizations, held unresolved work and rollback/forward-recovery decision;
- per-case expected/observed results, tested delta, reviewer and closure/cleanup disposition.

Restore completion, dependency health, CI, family acceptance, cutover approval and provider activation are separate fields. The cutover plan §5 remains the release decision path. A source change after review requires review of the relevant delta and a new applicability decision.

## 5. Stop and recovery rules

Stop the affected sequence for wrong source/hash/target, unresolved policy/owner, failed independent manifest comparison, missing object, unreadable required key, unexpected startup command, revived authority, failed index, unapproved provider/worker state, ambiguous effect, or incompatible previous build.

Record the exact operation and target, completed observations, denied/pending/unknown status and reason. Do not convert a timeout to “not executed.” Reconcile against the original effect identity and authoritative receipts before proposing any retry. Do not restore to production, overwrite a retained attempt, reset budgets, erase failure evidence or assume rollback undoes external effects.

The admitted owner retains exact resource custody and records shutdown/closure. Plaintext cleanup is a separately scoped disposition after evidence review; preserve encrypted artifact, required keys and original receipts. No process inspection or cleanup operation is authorized by this document.

## 6. Historical September collector and compatibility appendix

The September staging target was the **Financial Assurance Atlas project**, **not `ESProd1`**. Never point staging at the production cluster. Those historical identities and the September source's `APP_ENV=production` rehearsal requirements remain in the saved decision/record; they are not fresh endpoint or credential bindings.

`backend/scripts/rehearsal_evidence.py` and `backend/core/rehearsal_evidence.py` retain policy `cutover-plan-3-2026-09-09`. They collect one readiness response, optionally one login and `/auth/me`, sanitize selected output, and leave manual work open. `--release-head` and `--operator` are supplied labels, not independent runtime attestation. A skipped login may leave the historical automated subset passed; it cannot satisfy current identity/restore assertions. The helper never takes credentials as flags; historical optional inputs are `REHEARSAL_UAT_EMAIL` and `REHEARSAL_UAT_PASSWORD`.

Preserve the six historical open steps and their original scope:

| Historical key | Existing reference | Limits |
| --- | --- | --- |
| `boot_log` | Actual saved startup/Stripe validation lines | Correct process/commit still needs separate binding |
| `barn_id_audit` | `scripts/barn_id_null_vs_missing_audit.js` | Selected counts, not all relationship/authority invariants |
| `launch_migrations_dry_run` | `scripts/launch_migrations.py` | A script/flag label alone is not an effect budget |
| `retention_dry_run` | Historical `{"apply": false}` route result | No purge does not establish zero database/audit writes |
| `trainer_uat_scenarios` | FD-2026-09-09-33 | Preserve viewed, substituted and not-exercised qualifications |
| `rf19_rows` | Original RF19 and deferral decisions | Do not silently treat a deferral as an executed pass |

No retrospective rewriting of `docs/STAGING_REHEARSAL_RECORD_2026-09-17.md` or successful October receipts is needed. New governed restore evidence must use a separately versioned record that cannot turn the September collector's automated result into FF-44 acceptance.
