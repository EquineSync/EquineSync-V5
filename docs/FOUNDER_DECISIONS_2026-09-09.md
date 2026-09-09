# Founder decisions, 9 September 2026

Status: `RECORDED` — the founder's written response to the open-decision register compiled on 9 Sep 2026. Every item below is a decision, not a proposal. The RF proof modules' `FOUNDER_DECISIONS` rows that these answer now read `decided 2026-09-09` with the reference `FD-2026-09-09-NN`; the founder's own workbook assigns FD-OPS numbers.

Decision posture (verbatim): approve the product, legal, migration, billing, communications, storage, native, and canonical-system choices now. Do not defer scope decisions. The only deferred action is public launch/cutover, which remains gated until the required build, UAT, restored-data rehearsal, credential, redaction, provider, native, and evidence items are complete and verified.

Two engineering notes are recorded alongside, without changing any decision:

- **FD-2026-09-09-20 and Supabase.** Founder clarification, 9 Sep 2026: Supabase will not be used at this time, but is authorized as an approved service provider if needed at a later date. The V5 system of record stays MongoDB Atlas (`ESProduction`, `equinesync_production`); no Supabase integration is built or configured. Cloudflare R2 is the object store through the existing S3-compatible variables (`AI_STORAGE_*`, `STORAGE_*`).
- **Excel and PDF exports (FD-2026-09-09-14)** are new build scope; today's advanced reports are manifest downloads only (RF12). Customer-facing export claims stay at manifest wording until the generators ship.

## Launch and cutover

| ID | Decision | Build or action it generates |
| --- | --- | --- |
| FD-2026-09-09-01 | Public launch is **no-go today**. The official UAT environment is the production-shaped staging/UAT environment using a restored copy of production data. Launch becomes go only after the rehearsal run passes, the UAT roster is reset and authenticates online, redaction rules are confirmed, and all launch-scope rows are built and evidence-backed. | Staging rehearsal (cutover plan §3); UAT roster reset; redaction rules written into the pilot evidence privacy protocol; RF18/RF19 rows executed. |
| FD-2026-09-09-02 | Migration and backfill scope is **approved for launch** for every listed category: historical staff task assignments, supply inventory items, owner media updates, name-only staff rows, leasee access, and limited-trial enforcement. Production row counts from the read-only audit script size and sequence the work; they do not defer the decision. | Six migration/backfill work items (G1), sized from the audit script. |
| FD-2026-09-09-03 | Email verification is **enforced in production at cutover**. | `ENFORCE_EMAIL_VERIFICATION=true` on the production service (cutover plan §4.3). |
| FD-2026-09-09-04 | Stead is authorized as V5 scope. The V0.3.1 component must be accessioned by exact bytes if used; otherwise it is explicitly superseded by the V5 implementation record before any launch claim references Stead. | Recorded: `docs/STEAD_DECISION_NOTE.md` (no Stead component exists in the repository; supersession by the V5 implementation record is in effect) plus `backend/scripts/stead_accession.py` for a byte-exact accession record when the founder supplies the V0.3.1 artifact. |
| FD-2026-09-09-05 | PIA v0.4 must be read, ratified, and signed off before G8 launch acceptance. Not optional: guardian/minor, messaging, storage, and document policies depend on it. | PIA ratification record (G8). |

## Enrollment

| ID | Decision | Build or action it generates |
| --- | --- | --- |
| FD-2026-09-09-06 | Required sign-up fields, by path. **Horse owner:** name, email, phone, password, stable or facility association if applicable, horse name, horse relationship/authority, country/state, consent to terms and privacy. **Trainer:** name, email, phone, password, business or individual display name, facility affiliation, service area, role type, country/state, consent. **Barn owner/facility:** owner/admin name, email, phone, password, facility legal/display name, physical address, country/state, facility role authority, consent. **Service provider:** name, email, phone, password, provider type, business or individual billing identity, service area, country/state, credential/license field when applicable, consent. | Server-side validation per path on `/auth/signup` and the matching `Signup.jsx` steps (G1). |
| FD-2026-09-09-07 | Trainer, barn owner, and service provider sign-ups **remain pending-review at launch**; auto-approve is not approved. Founder/admin review owns the queue with a one-business-day SLA for the first cohort. Launch cannot claim self-serve provider onboarding until the approvals queue is staffed and tested. | Approvals-queue staffing and test (G2); no code change to the gate. |
| FD-2026-09-09-08 | Leasee grant and revocation model is **launch scope** for any leasee-access claim. Owner or trainer invites remain allowed, owner oversight is retained, and revocation/audit history must be built before leasee access is marketed or piloted. | Leasee grant/revocation data model with audit history (G1). |

Earlier on 9 Sep the founder also confirmed: any member type can join and subscribe via website or mobile at any time; the invite-only accounts are individual horse-owner accounts created under an established relationship with a boarding facility, trainer, or barn owner; riders, guardians, and staff stay invite-first. That closes RF5 row 4 and RF7 row 2.

## Money and KYC

| ID | Decision | Build or action it generates |
| --- | --- | --- |
| FD-2026-09-09-09 | Practice flag is launch scope. If the first cohort includes any clinic, farrier group, or multi-practitioner business, `PROVIDER_PRACTICE_ACCOUNTS_ENABLED` is on and **KYC-3 is in launch scope**. If not, the flag may stay hidden operationally, but the decision is approved and the model must be ready. | KYC-3 (practice as payee) built: `core/provider_payee.py`, the invoice, checkout, and refund paths, the practice fee tier, `docs/PROVIDER_KYC_PRACTICE_ARCHITECTURE.md` §3.5. Cohort list decides the flag. |
| FD-2026-09-09-10 | Practice members may invoice **either individually or through the practice**, with the choice captured, auditable, and visible to admins. | Built with KYC-3: `payee` on `POST /service-provider/invoices` (individual, or a practice the member may invoice through), the choice stored as `payee_choice`, audited on `provider_invoice.created`, listed for admins at `GET /admin/billing/provider-invoices`. |
| FD-2026-09-09-11 | Step-up reminder cadence is confirmed as **7 days and 1 day** before the Stripe deadline. | None; built as such in `core/provider_kyc.py`. |
| FD-2026-09-09-12 | Premium maps to the **standard** fee tier when mapped. It never maps to pro. | Optional mapping rule when Premium-to-tier mapping is built. |
| FD-2026-09-09-13 | App-store billing posture is **web Stripe only** for launch. Native shells may distribute through TestFlight/Play internal testing, but paid purchases and subscription management remain web Stripe until a separate store-billing release is approved. | RF16 native shell carries no in-app purchase; copy must not imply store billing. |
| FD-2026-09-09-14 | Export formats for launch are **manifest download, native Excel, and PDF** for customer-facing finance, provider, horse, task, inventory, and compliance reports. CSV may remain a support/admin utility; customer-facing export claims should be Excel/PDF where reports are sold as business records. | Excel and PDF generators for the six report families (G1/G2); claims stay manifest-only until shipped. |

## Communications

| ID | Decision | Build or action it generates |
| --- | --- | --- |
| FD-2026-09-09-15 | Group Messaging "sent" means **locally logged and held** until a live delivery provider is active. It must not imply external delivery until provider proof exists. | Built: the Group Messaging page labels sent as logged locally, held; a sent record carries `delivery_state: logged_and_held` (`docs/MINOR_MESSAGING_RULES.md`). |
| FD-2026-09-09-16 | Guardian and minor messaging: **guardian-only under 13, guardian-copy for 13 to 17**. Direct minor messaging is not approved for launch without legal sign-off and PIA ratification. | Built: recipient rules in `core/minor_communication.py` applied on `POST /messages` and Group Messaging custom audiences, recorded on the row and audited (`docs/MINOR_MESSAGING_RULES.md`). |
| FD-2026-09-09-17 | Provider and trainer messaging scope is confirmed as **grant- and ID-scoped** for pilot and launch claims. | None beyond the existing RF13 posture. |
| FD-2026-09-09-18 | SMS activates only after A2P approval and a founder-controlled proof verifying STOP and HELP. SMS stays off before that proof except approved urgent-only pilot use. | `TWILIO_SMS_ENABLED` stays false; urgent-only pilot use needs an explicit approval record. |

## Documents and storage

| ID | Decision | Build or action it generates |
| --- | --- | --- |
| FD-2026-09-09-19 | Guardian and minor signer policy: **guardian signer only under 13**. For 13 to 17, guardian signer is required and minor acknowledgement may be collected only if legal approves the exact flow. | Signer rules in the document-signature workflows (RF14). |
| FD-2026-09-09-20 | Production storage: **Cloudflare R2** for object storage. Supabase is not used at this time; it is authorized as an approved service provider if needed later (clarified 9 Sep, see the note above); records stay on MongoDB Atlas. Retention: active customer records retained while the account is active; deleted-user export window 30 days; soft-delete recovery 30 days; routine backups retained 30 days unless provider defaults require longer; legal/audit records retained 7 years; irreversible deletion completed within 90 days unless legal hold applies. Archival and deletion SLAs must be documented in the service register before launch. | Recorded: `docs/SERVICE_PROVIDER_REGISTER.md` (every approved provider, Supabase approved but unused, the retention table, the archival and deletion SLAs); R2 through the S3-compatible `STORAGE_*` variables in `backend/storage.py`. The retention job the table specifies is not built yet. |
| FD-2026-09-09-21 | Live DocuSign is launch scope only after production credentials, legal approval, signer policy, and native/web posture are verified. No live DocuSign claim before those proofs. | DocuSign production gate stays closed until the four proofs exist. |

## Field, mobile, and canonical systems

| ID | Decision | Build or action it generates |
| --- | --- | --- |
| FD-2026-09-09-22 | Offline posture: **narrow field core** for launch, online-first with limited field recovery. Medical, incident, owner-request, provider, billing, and admin workflows are online-only at launch. A cached-read phase is required before any field-heavy rollout claim. | RF15 acceptance rows closed; cached-read phase logged as a pre-condition for field-heavy claims. |
| FD-2026-09-09-23 | Native shell: **Capacitor**, app name EquineSync, identity `com.equinesync.app`, TestFlight first, Play internal testing after the G4 window is ready. Store listing and public native release wait for launch-readiness evidence. | G4 sequence; RF16 rows closed. |
| FD-2026-09-09-24 | Map visibility is owner-visible and rider-visible only where granted by stable/facility permissions. The stall card may claim real QR encoding only after the encoded payload, scan route, permission behaviour, and redaction behaviour are implemented and tested; otherwise it is an internal QR placeholder. | Map visibility grants (G3); QR stall card stays a placeholder until the four behaviours ship. |
| FD-2026-09-09-25 | Canonical systems: Task Engine supersedes Staff Tasks; Inventory supersedes Supply Inventory; Owner Updates supersedes feature-module media updates; integration readiness is status only; legacy staff rows are backfilled into the canonical staff model; the payroll staff-name filter is retired after backfill verification; readiness pages stay visible only when labelled as readiness/status pages, and pages implying live launch, active integration, or completed certification without proof are hidden. | Three migrations, one backfill, one filter retirement, one page-visibility sweep (G1/G2). |
| FD-2026-09-09-26 | Trainer workflow order after lesson packages: **training logs and plans, then haul-ins, then school horses, then multi-facility trainer context**. | RF9 backlog order. |

## Founder-side actions (execution items, not decisions)

- Install the GitHub production environment secrets and health URL (cutover plan §4.1).
- Create the live Stripe Service Provider Premium product and its two prices, the four live webhook endpoints, and the production environment variable set in the vault (cutover plan §4.2, §4.3).
- Reset the UAT roster and execute the first UAT provider type; the recorded recommendation remains farrier or vet, using the provider type decided on 4 Sep.

## Proof rows closed on 9 Sep by proceeding with the recommended defaults

These `FOUNDER_DECISIONS` rows were not on the 9 Sep register. The founder instructed engineering to proceed with the listed next steps on 9 Sep 2026, and the recommended default recorded on each row was taken as the decision. Each is small and reversible: change the row here and in the proof module, and the proof reports follow.

| ID | Decision | Build or action it generates |
| --- | --- | --- |
| FD-2026-09-09-27 | Provider grant authority (RF10): the **barn admin or manager** grants a provider access to a horse through Care Ledger provider assignment rows. Leasee access stays owner/trainer-controlled under FD-08. | RF10 row updated; no new grant surface. |
| FD-2026-09-09-28 | Provider and trainer document scope (RF14): a provider uploads and reads **their own documents on horses they hold a grant for**; facility staff see them under `health:read`; no owner, guardian, or other-provider visibility; no signer grants. | Built as the Premium `document_uploads` capability (`core/provider_documents.py`), disabled until the Gate D storage proof (`docs/SERVICE_PROVIDER_PREMIUM_READINESS.md`). |
| FD-2026-09-09-29 | RF4 feature classifications are accepted as the current feature truth for review; later completion claims need their own evidence. | RF4 row updated. |
| FD-2026-09-09-30 | Public enrollment path order and labels: **Individual Horse Owner, Barn Owner / Manager, Service Provider, Trainer**. | RF5 row updated; the selector is unchanged. |
| FD-2026-09-09-31 | The admin account-health inventory is RF5 opening evidence only; no new admin analytics, billing intervention mutations, or content inspection. | RF5 row updated. |
| FD-2026-09-09-32 | Staff and admin preview users keep the legacy concierge service-request workflow; owners submit through owner-care-ledger requests; concierge billing truth stays RF12. | RF7 row updated. |
| FD-2026-09-09-33 | First-client trainer UAT scenarios (RF9): assigned-horse training update, lesson schedule, owner-visible training summary, unrelated-horse denial. | Run in the staging rehearsal UAT (`docs/STAGING_REHEARSAL_RUNBOOK.md`). |

Still open by design: RF19 (accept, fail, defer, or rerun each UAT row) waits for the evidence the rehearsal captures (FD-2026-09-09-01).
