# Service provider register, storage, and retention (FD-2026-09-09-20)

Status: `RECORDED` — founder decision, 9 Sep 2026, with the founder's clarification the same day: production object storage is **Cloudflare R2**; **Supabase is not used at this time** and is authorized only as an approved service provider if needed later; the system of record stays **MongoDB Atlas**. The retention table below is the decided one. Archival and deletion SLAs are recorded here, as the decision requires, before launch. This register is the operator reference the cutover plan (`docs/V5_PRODUCTION_CUTOVER_PLAN.md`, section 4.3) and the RF14 storage proof point to.

## 1. Approved service providers

| Provider | Role | Status at launch | Configured through | Data it holds |
| --- | --- | --- | --- | --- |
| MongoDB Atlas | system of record (`ESProduction`, `equinesync_production`) | in use | `MONGO_URL`, `DB_NAME` | every application record, audit log, billing ledger |
| Cloudflare R2 | object storage (owner uploads, document scans, media, generated files when a store is added) | in use, S3-compatible | `STORAGE_PROVIDER=r2`, `STORAGE_ENDPOINT_URL`, `STORAGE_REGION`, `STORAGE_ACCESS_KEY_ID`, `STORAGE_SECRET_ACCESS_KEY`, `STORAGE_BUCKET`, `STORAGE_PUBLIC_BASE_URL` (`backend/storage.py`); the AI extraction staging bucket through `AI_STORAGE_*` | files members upload; nothing else |
| Stripe | payments, subscriptions, Connect payouts, 1099-K filing | in use (live keys at cutover; live paths founder-gated) | `STRIPE_*` | customers, payment methods, Connected Account identity (KYC), payouts |
| Resend | transactional email | in use (staged automation) | `RESEND_API_KEY`, `RESEND_FROM` | recipient addresses and message bodies in transit |
| Twilio | SMS | off until A2P approval and the STOP/HELP proof (FD-2026-09-09-18) | `TWILIO_*`, `TWILIO_SMS_ENABLED=false` | phone numbers and message bodies in transit, once on |
| DocuSign | legal signatures | off until the DocuSign production gate closes (FD-2026-09-09-21) | `DOCUSIGN_*` | envelopes and signer identity, once on |
| OpenAI | draft-only AI extraction from staged private sources | in use for human-review drafts only | `OPENAI_API_KEY`, `OPENAI_EXTRACTION_MODEL` | the staged source content sent for extraction |
| Render | API hosting (`equine-sync-api`) | in use | Render dashboard | runtime logs |
| Vercel | web hosting | in use | Vercel project | request logs |
| Sentry | error monitoring | in use | `SENTRY_DSN`, `SENTRY_ENVIRONMENT`, `SENTRY_RELEASE` | stack traces and request context, scrubbed |
| PostHog | product analytics and pilot feature flags (FD-2026-10-02-42, `docs/founder_directives/FD-2026-10-02-42_POSTHOG.md`) | development and staging only; **not approved for production** without a separate founder approval and privacy review. Project: EquineSync Staging (PostHog US, EquineSync organization). A V4-era snippet sent production analytics to the app builder Emergent's own PostHog project from 31 Aug until its removal (finding F-PH-1); deletion is a request to Emergent | `REACT_APP_POSTHOG_KEY`, `REACT_APP_POSTHOG_ENVIRONMENT` (`development` or `staging`), optional `REACT_APP_POSTHOG_HOST`, on the Vercel Preview environment only; the code refuses production hosts | allowlisted operational events (page and dashboard views as route templates, login outcome, logout, error shown) with environment, release and role type; browser, OS and device type; an anonymous device id. No names, emails, ids, record content, URLs with query strings, autocapture, session replay or person profiles. Owner: the founder (sole member). Retention: events 1 year (plan-fixed), replay 30 days (replay off). GeoIP enrichment off |
| Firebase Cloud Messaging | push delivery for the native shell on iOS and Android (Google; FD-2026-09-11-02), through `@capacitor-firebase/messaging` in the shell and the FCM HTTP v1 API from the backend (`backend/core/fcm_push.py`) | when the founder's push proof passes on both platforms; delivery beyond the proof stays behind the notification gates | `FCM_PROJECT_ID`, `FCM_SERVICE_ACCOUNT_FILE` on the API service; the Firebase config files placed in the shell from the vault, never committed (`docs/MOBILE_BUILD_RUNBOOK.md` section 9) | device registration tokens and notification titles and bodies in transit; Firebase holds the app-instance identifiers behind those tokens under its own terms; no names, emails, or message history |
| GitHub | source, CI, deploy workflow | in use | repository settings | source code, CI logs |
| Apple App Store, Google Play | native shell distribution (TestFlight, Play internal testing) and, under FD-2026-09-11-03, subscription billing inside the apps (Apple In-App Purchase, Google Play Billing) | when RF16 ships; store billing in sandbox during the pilot (FD-2026-09-11-04), live at the public release | store consoles; subscription products per priced tier and period | store account data; purchase history and subscription state held by the store under its own terms |
| RevenueCat | store-billing layer for the shell (FD-2026-09-11-03): purchase API on both platforms, receipt validation, renewal tracking, one webhook to the backend | when the store-subscriptions slice lands; sandbox during the pilot | RevenueCat project `EquineSync`; `REVENUECAT_WEBHOOK_SECRET` and the public SDK key in the vault | app user id (the account id), store product ids, purchase and renewal events; no names, emails, or card data |
| Attio | external CRM for leads, demos and pilot progression (founder rows B9/B35, 27 Oct 2026; FF-45-R004): the website's demo-request form posts each lead to Attio as a person, a leads-list entry at its first pipeline stage (Lead, Demo, Pilot, Customer) and a note | dormant until `EXPERIENCE_FEATURES=lead_form` is set; the key is set on staging through the lead's env slot, production waits for the founder | `ATTIO_API_KEY` (vault), `ATTIO_LEADS_LIST`, optional `ATTIO_STAGE_ATTRIBUTE` (default `stage`) and `ATTIO_INITIAL_STAGE` (default `Lead`) (`backend/core/attio_leads.py`) | what the visitor submits: name, email, optional phone, barn or business, role, horse count and message. EquineSync keeps no lead record; only a post that failed is held in `lead_outbox` for retry, at most 7 days |
| **Supabase** | **approved, not used** | authorized as an approved service provider for later use; no integration is built or configured, no data is held | none | none |

Adding a provider to this list is a founder decision; adding an integration to the code without a row here is a vault-policy breach (FD-OPS-036). Secrets for every row live only in the runtime environment, never in the repository (`backend/.env.example` carries placeholders only).

## 2. Retention table (decided)

| Record class | Retained | Then |
| --- | --- | --- |
| Active customer records (accounts, horses, care, tasks, messages, documents, media) | while the account is active | the deletion path below when the account closes |
| Deleted-user private-draft export | 30 days after closure, if the account closes within 30 days of preparing the export (otherwise 30 days after preparing it) | only the frozen private drafts the member prepared before closing, read with their recovery code (`core/recovery_custody_operations.py`), and only where input recovery is switched on (`INPUT_RECOVERY_ENABLED`). Account records are not exported after deletion: the member downloads them first from Settings, Your data, and afterwards emails support (founder 31-2, 14 Nov 2026, replacing FD-2026-09-09-20's 30-day export window) |
| Soft-delete recovery | 30 days | a soft-deleted record (`archived_at`, `deleted_at`) can be restored by an admin during the window; after it, it enters irreversible deletion |
| Routine backups | 30 days, unless the provider's default is longer (Atlas continuous backup and snapshots follow the cluster's policy) | rotated by the provider |
| Legal and audit records (audit log, billing ledgers, `billing_actions`, `provider_billing_actions`, consent and attestation records, signed documents, KYC reviews) | 7 years | irreversible deletion, unless a legal hold applies |
| Clinical dose records (archived dose records in the Health Care Logs store, with their corrections) | 7 years from archive (FD-2026-09-20-01 D-V6 default; a longer override may be set) | irreversible deletion, unless a legal hold applies |
| Irreversible deletion | completed within 90 days of the request, unless a legal hold applies | object storage keys and database rows removed; backups age out on the schedule above |

**Founder decision PV-1 (24 Nov 2026, saved 05:27:43Z; board #1708), recorded beside the 9 September table, whose rows are unchanged:** "PV-1 keep it for 7 years after deletion, then remove it". The option the Founder chose reads: "Kept: the licence number, the issuing body, the decision, who decided and when, and the status history. Everything else on the record is removed. Only platform credential reviewers can read it, and the privacy policy says so". So a deleted provider's licence checks (`provider_credentials`) are cut at deletion to that sentence and kept seven years from the account's deletion, then removed unless a legal hold applies. Kept: the licence number, the issuing body, the status, and the history of every event on the record (what it was, when, who, from which status to which, and a decision's reason). Three additions, each for a reason (the lead, 24 Nov 2026): the credential's kind, which says which credential it was; and the jurisdiction with the normalised licence key, because a licence number is only unique within a jurisdiction and together they are what another account's claim is matched on. The record's id, the deleted account's id, its revision, timestamps and the two deletion stamps make it a record. Removed: restrictions, expiry, the verification evidence, and what the provider typed beyond the licence number, the issuing body and the jurisdiction (the credential's label, an answer's evidence, a withdrawal's reason). Only platform and super admins read it. PV-1 ends "and the privacy policy says so": `PROVIDER_FEATURES=credentials` stays off in production until the privacy policy describes the kept record and who can read it.

## 3. Archival and deletion SLAs

| Service level | Target | How it is met |
| --- | --- | --- |
| Account deletion request acknowledged | within 5 business days | support runbook; the request is logged in the audit trail |
| Export available to the member | while the account is open, at once | Settings, Your data (`GET /account/export`) downloads the member's own records; after deletion, the member emails support (founder 31-2) |
| Soft-delete recovery | any time within 30 days of deletion | admin restore |
| Irreversible deletion complete | within 90 days of the request (legal hold excepted) | database rows removed; R2 objects deleted by key; the deletion recorded in the audit log without the deleted content |
| Legal hold | applied on written notice; suspends deletion for the named records | recorded in the audit log with the hold reference; lifted only by the founder |
| Archival of legal and audit records | retained in place for 7 years; exported to cold storage on Cloudflare R2 when the primary store is pruned | annual review |
| Provider offboarding | data deleted or returned per the provider's contract when a provider is retired from this register | founder decision, recorded here |

## 4. Where the code stands today

- `backend/storage.py` is provider-neutral and targets Cloudflare R2 through the S3-compatible variables above; document-scan preparation returns an upload-intent manifest and does not mutate external storage (RF14).
- The retention job the table specifies is built: `backend/core/retention.py`, run daily from `backend/core/lifespan.py` and on demand through `POST /admin/retention/run`, with legal holds through `/admin/retention/legal-holds` (`docs/DATA_RETENTION_JOB.md`). The loop runs in dry run until the founder sets `RETENTION_JOB_APPLY=true`; until then the irreversible-deletion SLA is met by an admin apply run on request. No archival-to-cold-storage job exists; the seven-year export is the annual review's decision.
- The retention table and this register are part of the PIA v0.4 ratification package (FD-2026-09-09-05).

## What this register does not do

- It does not enable any provider: Twilio, DocuSign, and store billing stay behind their own gates.
- It does not claim Supabase is configured anywhere; it is not.
- It does not replace the PIA or legal review; it records the operating decisions they depend on.
