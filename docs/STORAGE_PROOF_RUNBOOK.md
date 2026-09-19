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

## 3. App half (founder, on Gate D or staging, with two accounts)

With a service-provider account that holds a Premium subscription in that environment and an active grant on one horse, and a facility staff account with `health:read` in the same barn:

1. Provider: `POST /api/service-provider/documents/upload-intent` for that horse (any small PDF or image; the response is the presigned PUT and a document id). PUT the file to the URL. `POST /api/service-provider/documents/{id}/confirm`. Evidence: the document id, the HTTP codes, no URL.
2. Provider: `GET /api/service-provider/documents/{id}/download` returns a short-lived signed URL; opening it returns the file. Evidence: HTTP 200 and the byte size.
3. Facility: the same document is listed for the horse and readable through the facility per-horse view; a provider account without a grant on that horse gets 404. Evidence: the two HTTP codes.
4. Audit: `audit_log` carries the upload-intent, confirm, download and facility-read rows for that document id (read-only mongosh count). Evidence: the count per action.

Until `document_uploads` is added to `VERIFIED_CAPABILITIES`, step 1 answers 403 `premium_required` for every plan by design; for the proof, run it on a branch or environment where the capability is temporarily in the set, or record the 403 as the pre-activation state and repeat step 1 after activation. The activation itself is the founder's: the same PR that adds `document_uploads` to `VERIFIED_CAPABILITIES` moves the two pins in `test_service_provider_document_uploads.py`, records the evidence file and sheet rows on the `premium_document_uploads` and `object_storage_r2` rubric items, and makes owner visibility per FD-28 the next build.

## 4. Do not

- Do not run the bucket half against a bucket that holds real documents with `--keep`; the default deletes the proof object.
- Do not print, paste or screenshot a signed URL; each one is a bearer credential for the object while it lasts.
