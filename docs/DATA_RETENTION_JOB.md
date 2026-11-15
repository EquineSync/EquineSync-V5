# Retention and deletion job (FD-2026-09-09-20)

Status: `BUILT` — the job the retention table in `docs/SERVICE_PROVIDER_REGISTER.md` section 2 specifies. Code: `backend/core/retention.py` (the job and legal holds), `backend/routes/retention.py` (the platform-admin surface), the daily loop in `backend/core/lifespan.py`. Tests: `backend/tests/test_retention_job.py`.

## 1. What the job does

One bounded pass, four windows, each measured from the record's own timestamp against the run's clock:

| Pass | Candidates | Window | What happens in apply mode |
| --- | --- | --- | --- |
| Soft-delete recovery expired | rows in the feature-module collections, owner updates, and provider document uploads (`provider_documents`) carrying `archived_at`, except clinical records (the clinical row below) | 30 days after `archived_at` | the row is removed; a row with a `storage_key` has its object removed from the storage provider (Cloudflare R2 in production) first, and stays if that fails |
| Deleted accounts | user rows with `account_status: deleted` and no `retention_purged_at` | 90 days after `deleted_at` | refresh tokens, notifications, and notification preferences keyed by that `user_id` are removed; the tombstoned user row is stamped `retention_purged_at` and kept, because horses, invoices, and the audit trail reference its id |
| Rider-health person records | the deleted person's `rider_health_consent_state` and `rider_health_consent_seq` rows (FF-48-R005, founder answer 18, 15 Nov 2026), candidates read from the counter collection | 90 days after `deleted_at`, only for an account still `deleted` | both rows are removed, the state first; the consent ledger stays a legal record (row below). An account whose rider-health removal is unfinished (still marked, given up with `rider_health_purge_failed_at`, or readings stored) waits and is counted `unfinished`. A hold on the account, its barn, the person or either collection keeps both rows; with 500 or more active holds (the read cap) the pass removes nothing |
| Legal records expired | the audit log (`ts`), `billing_actions`, `provider_billing_actions`, signed `digital_forms`, `expenses`, `payment_profiles`, `recurring_billing_rules`, `time_clock_entries` (`created_at`); the rider-health consent ledger `rider_health_consent_events` (`retention_from`: a revoke or deletion record from when it was made, a grant from when a later event replaced it and none of that type's readings remained; a grant still in force, or whose data is still stored, is never selected) | 7 years | the row is removed |
| Clinical records expired | archived dose records in `medication_administration_logs` (C59, #1345: an outcome status of administered, missed or held in any case, or a recorder, record time or correction stamped on the row), kept with their corrections and archive reason; an archived plan that never became a dose stays in the soft-delete row | 7 years after `archived_at` (the founder's clinical default, FD-2026-09-20-01 D-V6; counted from archive so the longer period holds; the founder may set a longer override) | the row is removed |

The collection lists are the constants `SOFT_DELETE_COLLECTIONS`, `DELETED_ACCOUNT_COLLECTIONS`, `RIDER_HEALTH_PERSON_COLLECTIONS` (collection to the field naming the person), `LEGAL_RECORD_COLLECTIONS` and `CLINICAL_RECORD_COLLECTIONS` in `core/retention.py`. Subscription rows sit outside every list: `subscriptions` holds the web Stripe rows and the store rows side by side (FD-2026-09-11-03), and `store_billing_events` holds the RevenueCat webhook claims beside Stripe's `billing_events`; both sources get the same treatment, kept with the account like invoices. When an account is deleted, its subscription rows are stamped `owner_deleted_at` and kept, the export it could have requested carries them redacted (`subscription_history`, never a Stripe identifier or a store transaction identifier), and for an account that held a store subscription support removes the RevenueCat customer (app user id = the user id) from the RevenueCat dashboard, because RevenueCat keeps the purchase history under that id; the deletion result says so with `revenuecat_customer_deletion_required`. `backend/tests/test_store_subscriptions_lifecycle.py` pins all of this. Every soft-delete collection is one the feature-module archive route (`DELETE /feature-modules/{module}/records/{id}`) or the owner-update archive writes `archived_at` on; the financial and signed collections from the same registry are legal records and sit in the seven-year list instead. A test pins both facts against `routes/backlog.py`.

Object deletes go only to a real store. If the configured R2/S3 store failed to initialise, the app runs on a local stub whose delete does nothing; then, and whenever the app runs as production or staging on the stub, a row holding a `storage_key` is kept and counted under `object_failures`, in a dry run as in apply, so a purge never orphans an object. Each pass reads at most `RETENTION_JOB_BATCH_SIZE` rows per collection per run (default 500), so a run is bounded and a backlog drains over successive runs. The rider-health person-records pass is the exception: it reads every counter id each run (only people who used rider health have one) and removes at most the batch size, counting removals, not accounts looked at. Rows under a legal hold are left out of that read by the query itself (`hold_clauses` in `core/retention.py`, the same rule as `hold_for`), so a hold over more rows than the batch size never stops the rest of a collection from purging. The rider-health person-records pass instead checks holds per person in code (`hold_for`), and with 500 or more active holds (the most `list_legal_holds` reads) it removes nothing, logs a warning and records `refused` in the run's audit entry.

**Abandoned uploads (FF-31-R011; `RETENTION_UPLOAD_SWEEP`, off by default).** An upload intent that was never confirmed leaves a row with status `upload_pending`, and possibly an object nobody can open. With the sweep on, a run also looks at such rows in `horse_documents`, `provider_documents`, `lease_agreement_copies` and `message_attachments` (unsent ones only). It takes only rows created more than 7 days ago (`ABANDONED_UPLOAD_DAYS`; the intent's link lives 15 minutes) whose bytes went to the object store. Protected (private recovery) rows and rows with no storage key are never touched, and AI draft sources have their own workflow cleanup. The sweep deletes only when the run applies **and** `RETENTION_JOB_APPLY=true`, whoever started the run. An admin apply run with that switch off only counts: its phase says `counted_only: true`, and its counts stay out of the run's totals and audit, which name only what was removed. Each row is claimed first (`upload_pending` → `upload_abandoned`), so a confirmation that lands mid-run keeps its file: every confirm route accepts only an `upload_pending` row, and the run counts the row under `confirmed_meanwhile`. Then the object is deleted and the row removed. If the object delete fails, the row goes back to `upload_pending` for the next run. A row left `upload_abandoned` by a run that stopped part way (a restart, a store or database error) is taken again by a later run once that claim is more than an hour old (`ABANDONED_CLAIM_LEASE_MINUTES`, counted from when the claim was made). The revert and the row delete name the run that holds the claim, so a slow run never undoes a claim another run took over, and a purge is counted and audited only by the run whose delete removed the row (otherwise it is counted under `claim_lost`). Until then the export manifest names it only to its uploader, as it does a pending upload. Holds, the stub-store rule above and the run record's counts apply as for the other passes, under the phase `abandoned_uploads`. Removals are audited as `retention.abandoned_uploads_purged`.

## 2. Dry run is the default

`run_retention_job(db)` reports what each pass would remove and removes nothing. Only `apply=True` removes anything. The two callers:

| Caller | Mode |
| --- | --- |
| Daily loop in `core/lifespan.py` | dry run unless `RETENTION_JOB_APPLY=true`; off entirely when `DISABLE_RETENTION_JOB=true` |
| `POST /admin/retention/run` with `{"apply": false}` | dry run; any platform role |
| `POST /admin/retention/run` with `{"apply": true}` | apply; `super_admin` or `platform_admin` only; does not depend on `RETENTION_JOB_APPLY` |

Every run, either mode, writes a `retention_runs` record with per-collection counts (`candidates`, the unheld rows read this run; `held`, every row a hold covers in the window; `purged`; `objects_deleted`, deletes the object store accepted, which is not proof the provider purged its own copies; `object_failures`) and one audit entry (`retention.dry_run_completed` or `retention.run_completed`). Apply mode additionally records `retention.purged` per collection with the removed record ids and `retention.account_purged` per account, and `retention.rider_health_person_records_purged` per person whose rider-health state and counter went, filed under the platform (`barn_id` `platform`), never the person's barn, because that a named rider used rider health is itself health data. Ids and counts only; content is never written back to the audit log.

## 3. Legal holds

A legal hold suspends every pass for the records it names. It is placed on written notice and recorded with the notice reference, and the register says it is lifted only by the founder, so lifting is the `super_admin` platform role alone.

| Route | Who |
| --- | --- |
| `GET /admin/retention/legal-holds?status=active` | any platform role |
| `POST /admin/retention/legal-holds` `{reference, reason, scope}` | `super_admin`, `platform_admin`, `support_admin` |
| `POST /admin/retention/legal-holds/{id}/lift` `{note}` | `super_admin` |

`scope` names at least one of `record_id`, `user_id`, or `barn_id`, optionally narrowed with `collection`. A user-id hold matches a row's `user_id`, `owner_user_id`, `uploaded_by_user_id`, `created_by`, `author_user_id`, `subject_user_id` (the person a rider-health consent ledger row is about), `provider_user_id` (who filed a provider document), `uploader_user_id` (who uploaded a file; today only message attachments and invoice attachments carry it, and this job purges neither yet) or `archived_by` (who archived the row), and the user row itself. In `audit_log` it also matches `actor_user_id` (what the person did) and a row whose `resource_type` is `user` with that `resource_id` (what was done to their account), whatever barn the row is filed under: rows written with no barn sit under the platform barn, which a barn hold does not cover. It does not match audit rows that name the person only by `actor_email`, such as `auth.login.failure` and `auth.login.locked`; a hold that needs those must name each row by `record_id`. Held rows are counted under `held` in every run report and are never touched. They are not listed: the hold itself names what it covers, and a list would grow with the hold. A dry run reports the same `candidates`, `held` and `purged` counts the apply that follows it carries out, unless an object delete fails during the apply; that row is kept for the next run and counted under `object_failures` instead. Placing and lifting are audited (`retention.legal_hold.placed`, `retention.legal_hold.lifted`).

## 4. Staged automation at cutover

`render.yaml` sets `DISABLE_RETENTION_JOB=false` and `RETENTION_JOB_APPLY=false`: the loop runs daily in dry run from cutover, so the first weeks of run records show exactly what the policy would remove against real data. Flipping `RETENTION_JOB_APPLY` to `true` is the founder's activation, recorded in the decisions log like every other row in the cutover plan's section 4.5 table. Until then the SLAs in the register's section 3 are met by `POST /admin/retention/run {"apply": true}` on request.

| Variable | Default | Meaning |
| --- | --- | --- |
| `DISABLE_RETENTION_JOB` | unset (loop on) | `true` keeps the loop off; the admin route still works |
| `RETENTION_JOB_APPLY` | unset (dry run) | `true` lets the loop remove records |
| `RETENTION_JOB_INTERVAL_SECONDS` | `86400` | loop period, floored at one hour |
| `RETENTION_JOB_BATCH_SIZE` | `500` | rows per collection per run |

## 5. What this does not do

- It does not delete the tombstoned user row, horses, invoices, or anything the audit trail references by id; the account-deletion path in `core/account_lifecycle.py` already scrubs the identifiers at deletion time.
- It does not touch backups; Atlas continuous backup and snapshots age out on the cluster's own policy (register section 2).
- It does not archive legal records to cold storage at the seven-year mark; the register's annual review decides that export, and the job only removes rows past the window.
- It does not implement the member-facing full-account export; that remains a support action through `docs/REPORT_EXPORTS.md` until a self-serve surface ships.


## Safeguarding evidence (FD-2026-09-20-02)

`minor_contact_restrictions` (a guardian's request that an adult, or the barn, not contact their minor electronically) is safeguarding evidence: `SAFEGUARDING_RECORD_COLLECTIONS` in `core/retention.py` names it, the job never reads or purges it, no route deletes a row, and withdrawal is a state change (`status: withdrawn`, `withdrawn_at`, `withdrawn_by`). A legal hold is unnecessary because nothing ever removes the row.
