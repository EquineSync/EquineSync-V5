# Gate D storage proof (Cloudflare R2)

The readiness rubric holds two items open on the same fact: `object_storage_r2` (gated) and `premium_document_uploads` (not ready). Both close when one real upload, signed read and delete are proved against the bucket the service is configured for, and the provider-document routes are exercised through the app on Gate D or staging. Decisions: FD-2026-09-09-20 (R2 is the object store), FD-2026-09-09-28 (owner visibility of provider documents), the 8 September Premium constraint (no capability is granted until verified).

## 1. Founder prerequisites

- The R2 bucket exists and its S3-compatible credentials are in the vault as `STORAGE_PROVIDER=r2`, `STORAGE_ENDPOINT_URL`, `STORAGE_REGION=auto`, `STORAGE_ACCESS_KEY_ID`, `STORAGE_SECRET_ACCESS_KEY`, `STORAGE_BUCKET`, `STORAGE_PUBLIC_BASE_URL` (cutover plan 4.3, Storage row). Values never appear in chat, in the sheet, or in this document.
- The same seven variables are set on the service the app half runs against (Gate D or staging). Production already carries the names (Directive 9 names run, row R10).

## 2. Bucket half (Cowork or founder, on the Mac)

```bash
cd ~/EquineSync-V5/backend && op run --env-file ~/EquineSync-ops/storage.env -- ../.venv/bin/python scripts/storage_proof.py
```

`storage.env` maps the seven `STORAGE_*` names to their vault references (`op://EquineSync Development/<item>/credential`), the same pattern as `prod.env`. The script performs a presigned PUT, a signed read that must return the same bytes, an unsigned read of the public URL (a 4xx is the expected posture: documents are never durable public links), and a delete, then writes `outputs/storage-proof-<stamp>.json`. It prints provider, bucket, endpoint host, key, sizes, HTTP codes and timings only. Paste the JSON onto the evidence sheet. A `refusing:` line means the variables were not in the environment; a `FAILED:` line names the step.

## 3. App half (Cowork on the Mac, against staging running a build with the capability verified)

`backend/scripts/storage_app_proof.py` performs the section-3 steps end to end and writes `outputs/storage-app-proof-<stamp>.json` with document id, HTTP codes, byte sizes, digest matches, audit counts and timings. It prints no password, token, signed URL or storage key. Two commands, both through `op run --env-file ~/EquineSync-ops/storage-app.env` whose lines are vault references only:

1. `seed` (needs `MONGO_URL` and `DB_NAME` of the **staging** database, `PROOF_PROVIDER_EMAIL`, `PROOF_PROVIDER_PASSWORD`, `PROOF_FACILITY_EMAIL`): creates or refreshes the proof provider (`veterinarian`, active, password from the vault item), a Premium `subscriptions` row for it, and an active grant on the facility's first horse. Refuses a `DB_NAME` containing `prod`. Prints ids only; export the printed `horse_id` as `PROOF_HORSE_ID`.
2. `run` (needs `API_BASE_URL`, the two logins, `PROOF_HORSE_ID`; optionally `PROOF_OTHER_PROVIDER_EMAIL`/`_PASSWORD` for the 404 step): provider list (a 403 here means the service is not running a build with `document_uploads` verified; the file records `PRE_ACTIVATION`), upload intent, PUT, confirm, provider signed read with digest check, facility list and signed read, the ungranted provider's 404 if a second login is given, archive, then the audit rows for the document read through `/api/audit-logs` as the facility account (if that account cannot read audit logs, count the four actions with a read-only mongosh query and add them to the sheet).

Paste the JSON on the evidence sheet and commit it under `docs/evidence/`. `PASS` with `audit_complete: true` closes the app half; the next promotion carries the capability to production, which already holds the seven `STORAGE_*` names.

## 4. Do not

- Do not run the bucket half against a bucket that holds real documents with `--keep`; the default deletes the proof object.
- Do not print, paste or screenshot a signed URL; each one is a bearer credential for the object while it lasts.

## 5. Results

| Half | Date | Where | Result | Evidence |
| --- | --- | --- | --- | --- |
| Bucket | 19 Sep 2026 11:24Z | Mac, `op run`, bucket `equinesync-media` | **PASS**: presigned PUT 200; signed read 200, SHA-256 match; unsigned public URL 403 (intended); 404 after delete; no credential or signed URL recorded | `docs/evidence/storage-proof-20260919T112426Z.json`; Directive 12 tab row 1.3 |
| Staging variables | 19 Sep 2026 | Render `equine-sync-financial-assurance-staging`, Render API | seven `STORAGE_*` names set, each HTTP 200; deploy state unchanged before and after (auto-deploy off); production untouched | Directive 12 tab row 1.4 |
| App | 20 Sep 2026 03:20Z | staging (`main` at f2bac32, deploy dep-dankjfjm8hqs73bkpong), Cowork via `storage_app_proof.py`, DB `equinesync_rehearsal_2026_09_17` | **PASS**: provider list 200; upload intent 201; signed PUT 200; confirm 200; provider signed read 200 with SHA-256 match (TTL 15 min); facility list 200 with the document listed; facility signed read 200 with match; archive 200; audit rows 5 (upload_intent 1, uploaded 1, read 2, archived 1), `audit_complete: true`. Ungranted-provider 404 step skipped: staging holds one provider login. | `docs/evidence/storage-app-proof-20260920T032056Z.json`; Directive 13 tab rows A6 and A7 |
