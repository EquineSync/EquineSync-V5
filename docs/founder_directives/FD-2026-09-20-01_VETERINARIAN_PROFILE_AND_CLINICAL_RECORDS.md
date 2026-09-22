# EquineSync V5 — Veterinarian Profile and Clinical Records Implementation Directive

**Working document ID:** ES-V5-VET-2026-09-20  
**Issuance ID:** FD-2026-09-20-01 (number confirmed against the decisions workbook at VET-00)  
**Version:** 1.4 (issued), incorporating the Founder elections of 20 September 2026 (D-V9 exception elected; certificate carve-out; operational-note class dropped; multi-round review as the privacy and security review; D-V13 launch without a cohort veterinarian)  
**Prepared:** September 20, 2026  
**Status:** Issued by the Founder on September 20, 2026 (FD-2026-09-20-01). Approval of D-V1 through D-V13 recorded below; workbook entry to follow as the register of record.  
**Target:** EquineSync V5; verify the current integration baseline before changes; proposed engineering delivery by the Claude Code session and founder-side preparation by Cowork, with human accountability as set out in Section 5  
**Purpose:** Complete the veterinarian profile separation and the clinical-record capability defined by the accompanying review and build plan.

> Issued. This directive records the Founder's approval of its scope and of decisions D-V1 through D-V13 on September 20, 2026. It is not a record of completed implementation, deployment, pilot acceptance, or launch permission; those are the separate gates in Section 11 and require their own recorded authorization. Nothing here authorizes execution against production.

## 1. Directive and required outcome

Build and verify a veterinarian capability that separates provider identity from clinical authority; identifies the actual client and records custodian; protects clinical information across every access path; maintains signed records and attributed corrections; supports valid releases and lawful disclosures; and preserves authorized retrieval through credential, subscription, account, and practice changes.

Complete all ten packages in Section 8 and every mandatory acceptance scenario in Section 10. Do not describe the plan as complete because registration works, a clinical form exists, code has merged, or selected tests pass. Completion requires the specified functional, migration, security, retention, recovery, legal, privacy, and operational evidence.

Use the structured clinical-record scope selected in this directive. Do not silently substitute a free-text-only release or move required protections into a later enhancement. Build sequencing is permitted; reducing the approved scope requires a recorded scope change.

Clinical use must remain disabled until the first-clinical-record gate passes. A separately authorized operational pilot may occur earlier only when its intake restrictions are demonstrably enforced. Clinical-pilot acceptance and public-launch authorization remain separate decisions.

**Launch fit and D-V9 (elected 20 September 2026):** The Founder elects the exception. Veterinarians ship at hard launch as a credentialed, non-clinical provider class (Gate A scope made public under the public non-clinical release in Section 11), and the clinical record (VET-05 through VET-07, Gate B, Gate C) follows as a named post-launch phase. This is a recorded exception to the no-deferral rule in FD-2026-09-11-01 (launch shape, 11 September 2026), confirmed at VET-00 as an existing decision. Hard launch is not moved by this directive. Clinical intake stays closed until Gate B and public clinical availability until Gate C; the completion register keeps the clinical phase visible as open work. Removing clinical records from V5 would still require a distinct scope change.

## 2. Basis, precedence, and evidence limits

This directive is derived from:

1. **Veterinarian Profile Type — Review and Plan.pdf**, dated September 20, 2026, 14 pages.
2. The review corrections concerning client authority, record ownership, disclosure exceptions, credential expiry, attachments, retention, exports, and readiness, incorporated in this directive and summarized in Appendix D.
3. The ten-package build plan incorporated in Section 8.
4. EquineSync_V5_Veterinarian_Directive_REDLINE_v1.1.docx and the v1.4 redline, reconciled with those requirements; material dispositions are recorded in Appendix D and in the D-V9 to D-V13 rows of Section 3, so that no source outside this document is needed to read it.

The reviewed PDF's SHA-256 is `4482668cd75f6f2c99b38717da3e857c46202334f7f0a266fef1285cba90f87e`.

The PDF describes a review of EquineSync V5 at commit `f2bac32`. Its repository findings are historical source assertions until Package VET-00 verifies them against the implementation baseline. This directive does not claim that any proposed capability is already implemented or deployed.

The source PDF leaves D-V1 through D-V8 undecided. Section 3 retains their proposed dispositions and separately records D-V9, launch fit, and D-V10, credential-expiry behavior, introduced by the v1.1 redline. D-V4 selects structured records instead of the PDF's free-text-first recommendation. D-V10 removes the PDF's delay before read-only status after expiry. D-V9 is a substantive sequencing choice; the Founder elected the post-launch exception on 20 September 2026. D-V11 (externally issued certificates) and D-V12 (no operational-note class; privacy and security review by multi-round independent review) and D-V13 (launch readiness without a cohort veterinarian) record the same day's elections. Record all thirteen approval statuses accurately. The drafting and reconciliation requests are not approval to implement, merge, deploy, invite a pilot, or launch.

The additional implementation controls in this directive are proposed requirements derived from the review, not quotations of existing repository policy or universal statements of law. Counsel must verify the applicable requirements for the actual jurisdictions, provider activities, and clinical workflows selected for use. The reference sources in Appendix B are starting points for that verification.

Once issued, this directive supersedes conflicting scope and sequencing language in the source PDF for this initiative, subject to applicable law and any later explicitly approved change. It does not supersede unrelated EquineSync launch gates.

## 3. Founder scope baseline

All thirteen decisions have an explicit disposition. D-V9, D-V11, D-V12, and D-V13 were elected by the Founder on 20 September 2026 and are recorded here as elected pending entry in the decisions workbook; D-V1 to D-V8 and D-V10 remain proposed until the same entry is made. The workbook entry, not this document, is the approval record.

| ID | Required scope on issuance | Clarification |
|---|---|---|
| D-V1 | Use one `service_provider` role with a canonical provider classification model. | Classification is not sufficient to authorize clinical activity or record access. Retire inconsistent privilege paths while preserving legitimate relationships. |
| D-V2 | Separate Veterinarian and Equine Health Professional profiles. Retain dentist, chiropractor, acupuncturist, physical therapist, nutritionist, and other specified subtypes. | Distinguish licensure, specialty, advertised activity, jurisdiction, and required supervision. A selectable category must not establish eligibility to perform a service. |
| D-V3 | Use manual Admin verification against the relevant licensing authority for launch. | Record identity match, license status, restrictions, review date, reviewer, and evidence. Self-attestation must not unlock clinical authority. |
| D-V4 | Deliver the structured clinical record from source Section 5.2, with narrative sections and the additional identity, provenance, and completeness requirements below. | This selects option (a) instead of the PDF's recommended option (b). Record it as an explicit Founder scope election rather than an editorial acceptance. All integrity, confidentiality, disclosure, retention, and export controls ship with clinical use. |
| D-V5 | Exclude clinical records from ordinary horse-ledger sharing by default. | Permit access through verified client/representative authority, appropriately scoped practice authority, valid releases, or an independently validated legal basis. A barn grant is not a clinical release. |
| D-V6 | Use a seven-year default retention policy with applicable triggers and longer-retention overrides. | Seven years is not a universal maximum, a promise of national compliance, or an unconditional deletion date. Holds and applicable legal requirements take precedence. |
| D-V7 | Make complete authorized clinical-record export available without a Premium subscription. | Preserve access through downgrade and closure using an authenticated retrieval process. Keep analytical reporting commercially separate. |
| D-V8 | Complete provider consolidation and credentialed onboarding before inviting veterinarians. | Earlier operational use requires enforced nonclinical boundaries. Real clinical intake requires the complete clinical gate. |
| D-V9 | Elected: veterinarians ship at hard launch as a credentialed non-clinical class; the clinical record follows as a named post-launch phase. | A recorded exception to FD-2026-09-11-01. Hard launch keeps its date; the clinical phase gets its own milestone and evidence plan at VET-00. Gate A remains a pilot gate; the public non-clinical release in Section 11 is the launch gate for the non-clinical class. |
| D-V10 | Permit no automatic post-expiry grace period for disallowed new clinical care; preserve authorized retrieval of existing records. | Source Section 5.1 says access becomes read-only 30 days after expiry. This decision removes that delay for new-care actions; it does not impose a 30-day limit on historical retrieval. Record separately from D-V3. |
| D-V11 | Externally issued certificates (Coggins/EIA results, certificates of veterinary inspection, vaccination certificates) are horse documents owned by the horse owner, uploadable by the owner or by any provider on the owner's behalf into the horse's documents, from Gate A. Laboratory reports, imaging, and other clinical results stay behind Gate B as part of the veterinary record. | Elected 20 September 2026. Coggins and CVIs are shared routinely and are required for transport, boarding or training enrollment, and competition entry; they are not confidential veterinary records. Counsel confirms the line between certificate and clinical result in the jurisdiction matrix. |
| D-V12 | No operational-note class is built for veterinarians at Gate A. The privacy and security review is performed by the Founder's multi-round independent expert review process with a named human sign-off; outside hiring is limited to counsel and the clinical reviewer. | Elected 20 September 2026. Gate A veterinarians use scheduling, invoicing, messaging under the existing provider gate, and D-V11 uploads; no note surface exists for them until Gate B. |
| D-V13 | Gate A and the public non-clinical release do not require a cohort veterinarian. Evidence comes from synthetic Veterinarian, Equine Health Professional, and farrier accounts on staging with clearly synthetic licence records; the Founder rehearses the verification runbook against a real state board lookup without storing any real practitioner's data; a friendly walkthrough by a known veterinarian is optional and creates no account; the first real Veterinarian sign-up on production is a post-launch observed event within 14 days with a tripwire. | Elected 20 September 2026, mirroring FD-2026-09-19 (sandbox proof in place of a live cohort provider). Tripwire: verification not completable from board records within 3 business days, any note or clinical intake reaching a veterinarian account, or a certificate upload landing outside owner-document visibility returns the Veterinarian class to invite-only pending review. The clinical reviewer remains a Gate B input. |

## 4. Scope boundaries

### 4.1 Included

- Provider role consolidation, profile separation, stable signup identifiers, and migration of affected relationships.
- Jurisdiction-aware credential verification and provider service eligibility.
- Encounter clients, authorized representatives, practice permissions, legal records ownership, and custody.
- Structured encounters, drafts, signatures, addenda, and entered-in-error handling.
- Protected clinical attachments, provenance, and access auditing.
- Client-authorized releases and separately reviewed lawful disclosures.
- Retention, holds, complete Free-tier exports, closure, successor custody, and recovery.
- Terms, privacy assessment, support procedures, staging rehearsal, UAT, and activation evidence.
- Classification and safe handling of potentially clinical legacy notes and documents.

### 4.2 Excluded

Do not introduce controlled-substance inventory/logging, EPCS, prescription transmission, pharmacy dispensing workflows, CVI or EIA/Coggins issuance, or telemedicine consultation workflows under this directive. Recording medications administered or prescribed elsewhere does not authorize adding an ordering or dispensing service.

Copies of externally issued certificates are horse documents under D-V11 and are stored with provenance in the horse's documents; laboratory reports and other clinical results are stored only as clinical attachments after Gate B. Storage does not mean EquineSync issued, validated, or certified their contents.

Do not claim that account creation, credential verification, messaging, or creating a record establishes a VCPR. Do not prevent appropriate documentation of encounter facts merely because those facts may be relevant to a veterinarian's independent obligations.

Ordinary nonclinical notes from Equine Health Professionals, farriers, bodyworkers, and other providers remain provider visit notes rather than signed veterinary encounters. The author's class does not create a confidentiality exemption: copied veterinary records, clinical attachments, and misclassified content require the applicable protected handling. Where service eligibility depends on supervision or referral, record and verify the relevant relationship, activity, jurisdiction, status, and evidence. A profile entry alone does not establish eligibility.

No third-party license-verification vendor or unrelated provider-sector feature is required to complete this scope. Preserve an extensible classification design without adding unapproved product work.

## 5. Accountable roles and required registers

The proposed delivery arrangement uses the Claude Code session for engineering and evidence preparation and Cowork for founder-side drafting and coordination. Assign named human accountability during VET-00 for engineering acceptance, QA/UAT, privacy/security, verification, records operations, and release decisions. These responsibilities may be combined where competence permits; session or tool names do not replace accountable people. Counsel supplies legal determinations, and a practicing equine veterinarian supplies clinical review. Neither role is filled by an assistant's generated text.

| Role or delivery function | Responsibilities and limits |
|---|---|
| Founder and named accountable owners | Record D-V1 through D-V10, jurisdictions, cohort, operational ownership, PR approval under the issued workflow, clinical-pilot acceptance, and separate public-launch decisions. The Founder may perform manual verification and records operations under approved runbooks or assign qualified personnel. Do not self-certify unresolved law or conceal failed tests. |
| Claude Code session with named engineering and QA accountability | Revalidate the baseline; implement on isolated branches in separately reviewable PRs targeting the verified integration branch; maintain requirement/test evidence; prepare migration, acceptance, and restoration proof. Existing authorization governs execution; no merge or deployment without the applicable recorded authority. |
| Cowork with Founder oversight | Prepare decisions-workbook updates, claims/readiness material, legal drafts, PIA changes, and operational runbooks. Hand repository-bound content to the designated engineering publisher for reviewed integration; do not create an ownership gap between drafting and publishing. Store, RevenueCat, or Stripe changes are not automatically required or authorized by this directive; include only separately scoped necessary work with the applicable approval. |
| Counsel | Validate the jurisdiction matrix, legal bases, legal wording, and legal aspects of Appendix D. Counsel review does not certify software behavior. |
| Clinical reviewer who is a practicing equine veterinarian | Validate the structured schema, completeness prompts, correction process, and clinical UAT. A qualified pilot-cohort veterinarian may serve. Clinical review does not replace counsel, security review, or Founder authorization. |
| Named privacy and security reviewer | Review data flows, permissions, protected files, disclosure/revocation, logs, retention, recovery, and incident handling. Under D-V12 this review is the Founder's multi-round independent expert review process applied to the VET-04, VET-06, and VET-07 evidence, each round recorded, with the Founder as the named human sign-off; the record must show the rounds, the findings, and their closure. No outside hire is required. |

Prefer existing governed registers after verifying their identity, owner, currentness, and authority. The locations below were supplied by the redline and remain proposed mappings until VET-00 confirms them. If an artifact is absent or unsuitable, record the replacement location rather than silently claiming it exists or blocking necessary evidence creation.

- **Decision register:** proposed Workstream F decisions workbook; record ID, disposition, status, rationale, approver, date, and evidence. Verify the referenced FD-2026-09-11 series before relying on it.
- **Jurisdiction policy matrix:** proposed workbook tab, maintained by the document custodian with counsel owning legal validation; supported activity, authority, content, client/representative rules, disclosure bases, retention triggers, deadlines, closure duties, and review status.
- **Requirement and test register:** verified readiness-rubric location under `docs/`; maintained by engineering with requirement, package, implementation reference, scenario, evidence, result, defects, and closure.
- **Migration register:** proposed `docs/LAUNCH_MIGRATIONS.md`; source/target versions, affected populations, reconciliation, unresolved mappings, rehearsal, recovery, and actual execution status.
- **Operational readiness register:** proposed `docs/PILOT_SUPPORT_RUNBOOK.md` and Workstream A checklist; named owner, procedure, training/rehearsal evidence, response target, escalation, and dependencies. Cowork drafts and the designated engineering publisher integrates repository content.
- **Release record:** verify the pattern referenced by `docs/CUTOVER_DAY_RECORD_2026-09-18.md`; create an appropriately dated new release record. Preserve the historical September 18 record. Record build, environment, jurisdictions/cohort, policy/terms versions, evidence, approvals, monitoring, and stop procedure.

Verify the proposed `FD-2026-09-20-01` issuance identifier against the decisions workbook before allocation. The register locations above were confirmed present in `main` at f2bac32 on 20 September 2026 (`docs/LAUNCH_MIGRATIONS.md`, `docs/PILOT_SUPPORT_RUNBOOK.md`, `docs/CUTOVER_DAY_RECORD_2026-09-18.md`, `core/readiness_rubric.py`); VET-00 item 7 re-checks them against the working tree at execution. Keep the working ID and document lineage until issuance is actually recorded.

Legal or external dependencies must block only the work that depends on them. Continue authorized reversible engineering, contract design, fixtures, and documentation while those inputs are pending. Do not resolve an authority question by inventing consent, custody, credentials, or approval.

## 6. Mandatory system rules

| ID | Requirement |
|---|---|
| R-01 | Keep current horse owner, encounter client, authorized representative, author, legal records owner, custodian, and practice member as distinct concepts. |
| R-02 | Deny clinical access where the relevant authority is absent, expired, revoked, disputed, or unresolved; provide an authorized resolution process. |
| R-03 | Apply the relevant clinical policy to every access path, including files and derivatives. UI hiding is insufficient. |
| R-04 | A provider class, horse grant, subscription, or self-reported credential must not independently confer clinical authority. |
| R-05 | Check applicable license eligibility when authoring and signing new clinical care. No automatic 30-day post-expiry allowance is permitted. |
| R-06 | Preserve authorized historical access separately from eligibility to provide new care. Historical corrections require their own approved workflow. |
| R-07 | Signed content is immutable in ordinary application use. Corrections are additive and attributable. Lawful final disposal uses a separate controlled retention process. |
| R-08 | Capture the authority for a release and the evidence of each actual disclosure separately. A legal hold alone is not permission to read. |
| R-09 | Revocation must stop future platform access under the defined contract. Already delivered copies must never be represented as recalled. |
| R-10 | Retention, holds, retrieval, and exports must survive relevant subscription, account, staff, and practice changes. |
| R-11 | Export of existing authorized clinical records must not depend on a Premium entitlement or payment reactivation. |
| R-12 | Prevent clinical intake until the clinical gate is satisfied across UI, API, imports, background jobs, and legacy routes. |
| R-13 | Preserve legacy source content and provenance. Do not fabricate historical verification, signatures, client authority, or custody evidence during migration. |
| R-14 | Scope permissions by action and record. Blanket access for every practice member and perpetual access based solely on authorship are prohibited. |
| R-15 | Protect audit integrity without creating unnecessary copies of clinical narrative, credentials, or sensitive documents in ordinary logs. |
| R-16 | Product claims must match verified, enabled behavior and approved jurisdiction/cohort scope. Source merges, passing CI, and deployment are not launch authorization. |

## 7. Required data and behavior contracts

Finalize these contracts before dependent packages implement divergent models. Names below describe logical entities; reuse appropriate existing structures after inspection. They do not require a separate collection for every row.

### 7.1 Identity and records

| Entity | Required meaning and information |
|---|---|
| Provider profile | Stable identity, canonical provider class, applicable subtypes/specialties, and controlled classification changes. |
| Credential | Provider identity match; issuing authority/jurisdiction; credential identifier; status/restrictions; validity dates where applicable; verification evidence, reviewer, and review timestamp; status history. |
| Practice membership | Individual, practice, permitted duties, effective dates, status, and the authority for membership changes. |
| Clinical client/representative | Encounter client identity, organization or individual context, representative relationship, scope, evidence, validity, and disputed/unresolved status. |
| Records ownership/custody | Legal records owner, operational custodian, basis, effective period, transfers, and source evidence. Keep this distinct from a practice container. |
| Clinical encounter | Stable horse/patient identity, client-at-encounter, actual country and state or equivalent jurisdiction where care occurred, author/contributors, practice/custody relationship, event/entry/signature times, content, status, and versions. Require the encounter jurisdiction independently of provider address; this schema does not expand the approved geographic scope. |
| Addendum | Linked signed record/version, author, timestamp, reason, corrected or supplemental content, and appropriate attestation. |
| Clinical attachment | Parent record or authorized record set, confidentiality classification, provenance, issuer if known, storage identifier, integrity metadata, and protected derivatives. |
| Release authorization | Verified issuer and authority, recipient, purpose, exact scope, effective/expiry dates, future-record/addendum treatment, consent evidence, status, and revocation history. |
| Disclosure event | Material actually disclosed, recipient, actor, delivery/access time, governing release or legal basis, and fulfillment outcome. |
| Retention assignment | Applicable policy/version, triggering event, computed eligibility for disposal, extensions, hold associations, custody, and disposition evidence. |
| Audit event | Actor, action, target, time, outcome, and authority reference sufficient to reconstruct access and changes without unnecessary clinical content in logs. |

Preserve sufficient historical identity and relationship information to interpret a record after profile edits or account closure. Minimize the retained information according to the approved policy. Do not rely on a live mutable horse-owner field to reconstruct historical client authority.

### 7.2 Clinical content and lifecycle

The structured record must capture encounter and patient/client identity, relevant history, presenting complaint, findings, assessment, treatment/plan, applicable medications and administration details, follow-up, attachments, and required communication or consent/refusal documentation. Counsel and the clinical reviewer must validate completeness for the supported jurisdictions and workflows. Do not force irrelevant clinical values; distinguish not applicable, not assessed, and missing where the approved schema requires it.

| State/action | Required behavior |
|---|---|
| Draft | Authorized, versioned editing; explicit contributor and signer rules; separate policy for client visibility; no presentation as a finalized medical record. |
| Sign | Recheck identity, license eligibility, authority, terms, and completeness; atomically establish one authoritative signed version. |
| Signed | Ordinary update/delete operations fail; the signed content and signature context remain reproducible. |
| Addendum/late entry | Record actual entry time and relevant encounter time separately; preserve the original; identify the contributor and reason. |
| Entered in error | Preserve the original and an attributed correction marker; handle wrong-patient information through a governed correction process without broadening disclosure. |
| Archived | Retain required access, export, and custody rights; do not silently substitute the narrower author-only rule from the original PDF. |
| Eligible for disposal | Use a separate authorized process only after the applicable policy, legal holds, and other restrictions permit it; record what was disposed of and why. |

Historic corrections after a clinician loses eligibility must not act as a back door to documenting new care. Counsel and operations must define the permissible correction route, the responsible signer/custodian, and the evidence retained.

Signing must bind the exact record version and its attachment manifest. Use immutable object versions and content hashes, or a reviewed equivalent, so replacing an attachment or changing its metadata cannot silently alter the signed bundle. Preserve the original file and provenance; a replacement becomes an explicitly attributable correction. Define stale-draft conflict handling so an edit racing with signature cannot overwrite the signed version. Product wording must accurately describe the attestation and integrity mechanism without implying independent notarization or certification.

### 7.3 Access and disclosure

Specify rules separately for creation, draft editing, signing, historical correction, reading, export, release issuance, lawful disclosure, custody administration, and disposal. Authorization must bind actor, action, record scope, current applicable relationship, and authority basis.

Removing a general horse grant must not erase an existing record or universally eliminate lawful historical custody. Conversely, retained authorship must not grant continuing access to someone whose practice or legal authority has ended. Resolve these outcomes in an explicit action matrix and test both directions.

Do not disclose protected titles, attachment names, previews, snippets, or record existence where the approved policy requires them to be confidential. Apply policy at query and object boundaries, not only when rendering the final page.

For releases, default to the selected existing records and explicit recipients. Future records, future addenda, or recipient-practice membership changes must not silently expand access. Record any authorized broader scope visibly. Notify the responsible practice of releases as specified by the approved workflow, without making notification a substitute for authority verification.

External delivery must use verified recipients and a controlled delivery mechanism. Define download-link validity and revocation behavior before selecting the implementation. A link issued before revocation must not silently remain a route to a new download afterward; use an authorization-checked delivery path where necessary. Existing delivered copies remain outside the recall guarantee.

## 8. Work packages and mandatory deliverables

**Delivery responsibility:** Engineering references below mean the designated engineering delivery session plus its named human accountable owner. Operations and records references mean the named Founder/delegate with Cowork support. Cowork-prepared repository content must have a designated engineering publisher. Clinical review and privacy/security review remain explicitly assigned; no assistant supplies its own human approval.

### VET-00 — Baseline, decisions, and contracts

**Accountable:** Engineering lead; Founder and counsel supply their respective decisions.  
**Dependency:** None.  
**Purpose:** Establish an accurate implementation baseline and one coherent specification.

**Required work**

1. Verify repository, branch, exact commit, working-tree status, applicable repository instructions, and existing relevant PRs. Use V5 as the active target.
2. Revalidate source findings F1–F11. Inventory role paths, provider enums, signup IDs, grants, memberships, seats/subscriptions, clinical-capable notes/messages/uploads, exports, and deletion jobs.
3. Record D-V1–D-V10 dispositions and approval status without converting recommendations into historical approvals.
4. Assign named owners and define the proposed jurisdiction/cohort scope. Build the counsel policy matrix and identify dependent activation blockers.
5. Finalize Sections 6–7 contracts, including the early-pilot intake boundary and legacy-content handling.
6. Establish the requirement/test register, evidence format, package dependencies, and PR sequence. Produce implementation estimates after this inventory; do not treat an unvalidated date as a release commitment.
7. Verify the proposed directive number, ES-GPS and FD-2026-09-11-01 references, workbook/register locations, and delivery responsibilities before treating them as governing facts. Record D-V9, D-V11, D-V12, and D-V13 as elected on 20 September 2026 and enter them in the decisions workbook; set the clinical-phase milestone and evidence plan separately from hard launch. Preserve historical release records.

**Deliverables:** Baseline report; decision register; policy matrix draft; data/access/lifecycle contracts; migration inventory; delivery and evidence plan.

**Exit:** Every source finding is confirmed, corrected, or explicitly unresolved with an owner. No dependent package invents missing authority. Unresolved external inputs are identified without unnecessarily blocking independent engineering.

### VET-01 — Provider consolidation and migration

**Accountable:** Backend engineering.  
**Dependency:** VET-00 contracts.  
**Purpose:** Remove inconsistent provider role and privilege paths.

**Required work**

1. Establish one canonical provider classification source. Reconcile all existing provider-type values, including values present in only one legacy catalog.
2. Map legacy veterinarian/farrier identities and existing service-provider types into the consolidated model. Migrated veterinary credentials start unverified unless defensible existing verification evidence is explicitly accepted.
3. Update invites, memberships, billing seats, subscriptions, practice categories, and role-dependent workflows. Preserve billing history and avoid unintended charges, cancellations, or seat changes.
4. Remove implicit barn-wide provider health access. Review ambiguous assignments individually; do not fabricate broad grants to make regression tests pass.
5. Preserve stable profile identifiers or implement explicit versioned compatibility mappings. Display renumbering must not reinterpret persisted signup choices.
6. Build dry-run, repeat-run, reconciliation, and recovery support. Ensure old invitations, cached permissions, and existing sessions cannot restore retired privileges.

**Deliverables:** Reviewed migration; reconciliation report; affected-path changes; compatibility/deprecation record; recovery procedure; test evidence.

**Exit:** Every affected identity and relationship is accounted for; repeat execution is safe; expected access changes are proven; billing and memberships reconcile; unresolved mappings cannot receive broader access.

### VET-02 — Clients, representatives, practice permissions, and custody

**Accountable:** Backend engineering, with product/counsel review.  
**Dependency:** VET-00 contracts and the VET-01 identity interface.  
**Purpose:** Make authority explicit before implementing clinical reads and releases.

**Required work**

1. Implement encounter clients and scoped representatives independently of current horse ownership.
2. Implement records ownership/custody and evidence of its basis, including transfers and successors. Do not infer legal ownership from an automatically created practice row.
3. Implement action-specific practice permissions, onboarding/offboarding, and membership history.
4. Define co-owner, organizational-client, lease, guardian, dispute, locum, departure, merger, and closure cases relevant to supported workflows.
5. Preserve historical attribution and necessary relationship evidence after account changes. Leave unresolved historical client/custody mappings explicit rather than guessing.

**Deliverables:** Authority model; relationship workflows; authorized resolution interface; transfer/offboarding rules; positive and negative tests.

**Exit:** Horse transfer does not automatically convey historic access or release power. Former-client rights remain governed by their actual authority. Practice membership alone is not blanket access, and authorship alone is not perpetual access.

### VET-03 — Profile separation and credential operations

**Accountable:** Backend/frontend engineering and verification operations.  
**Dependency:** VET-01 classification interface and VET-02 identity contracts.  
**Purpose:** Establish reviewable provider eligibility.

**Required work**

1. Implement separate profiles, required subtypes, jurisdiction fields, and appropriate credential forms. Use licensure-based language instead of treating one degree abbreviation as the exclusive eligibility rule.
2. Model each license independently, including status, restrictions, applicable jurisdiction, expiry where relevant, and verification history.
3. Deliver the Admin review queue, evidence capture, identity matching, renewal reminders, recheck procedure, and escalation for uncertain or adverse status. Under D-V13 the Founder rehearses the runbook on staging against a real state board lookup page using a synthetic credential record; no real practitioner's licence data is entered or stored, and the evidence is the rehearsal record, not a verified person.
4. Check clinical eligibility at authoring and signing. Apply no automatic post-expiry grace period. Handle suspension, revocation, and restrictions explicitly.
5. Prevent classification edits from elevating privileges. Provide a controlled upgrade path when a provider legitimately acquires a qualifying credential.
6. Keep any optional self-reported USDA accreditation clearly identified as self-reported and disconnected from unverified capability claims.
7. For any enabled supervision-dependent service, verify the relationship, scope, jurisdiction, and current status; define expiry, withdrawal, restrictions, review, and enforcement. Evidence recorded on a profile must not substitute for checking service eligibility.

**Deliverables:** Onboarding and verification UI/API; credential lifecycle; service-eligibility rules; operations runbook; tests and review evidence.

**Exit:** Manual verification is reproducible and audited. Wrong-jurisdiction, expired, suspended, revoked, restricted, or unverified credentials cannot enable disallowed new clinical activity. Authorized retrieval is not accidentally coupled to active licensure.

### VET-04 — Shared clinical authorization, protected files, and legacy boundaries

**Accountable:** Backend/platform engineering and privacy/security reviewer.  
**Dependency:** VET-02 and VET-03 contracts and interfaces.  
**Purpose:** Close alternate disclosure and intake paths before clinical use.

**Required work**

1. Implement the shared action/record authorization policy across routes, ledger views, query composition, exports, jobs, and privileged tools.
2. Protect attachment metadata, originals, thumbnails/previews, generated derivatives, storage access, and download issuance. Reusing an existing upload module must not preserve incompatible facility visibility.
3. Separate provenance tags from confidentiality. An external certificate or lab report does not become broadly visible because of its document type.
4. Rename the barn health log with explicit compatibility behavior. Old aliases must apply the same policy and must not create duplicate or more privileged paths.
5. Inventory potentially clinical legacy notes/documents. Establish restricted handling pending classification, preserving originals and lawful access. Do not automatically sign or reclassify every historical note as a clinical record.
6. Do not build a note surface for veterinarians before Gate B (D-V12). Gate A veterinarians have scheduling, invoicing, messaging under the existing provider gate, and D-V11 certificate uploads; every note route, import, and job refuses a veterinarian author, verified or unverified, and AT-16 proves the refusal.
7. Admit externally issued certificates (Coggins/EIA results, CVIs, vaccination certificates) from Gate A as horse documents under D-V11: uploaded by the owner, or by a provider on the owner's behalf, into the horse's documents under the existing owner-document visibility rules, with provenance (issuer, issue date, uploader) recorded and the document type constrained to the certificate list. Keep laboratory reports, imaging, and other clinical results behind Gate B as clinical attachments; a certificate upload route refuses them by type and AT-48 proves it. Legacy documents require governed retention and access handling even while clinical intake is closed. Provider messaging may be reused only after every exposed channel is proven to satisfy the operational-only boundary.
8. Define privileged-access approval and audit handling. Legal hold, operational support, and disclosure authority must remain separate.
9. Include integrations and support intake in the surface inventory. Define containment if clinical material is nevertheless submitted: restrict further disclosure, preserve potential records and provenance, and route the incident to the responsible reviewer. Do not automatically delete potential clinical evidence or silently publish it to the horse ledger.

**Deliverables:** Access matrix and policy implementation; file-path inventory; legacy-content disposition plan; intake restrictions; adversarial access evidence.

**Exit:** No ordinary horse grant, direct identifier, preview, legacy route, or file delivery path bypasses clinical policy. Required intake restrictions are enforced beyond the UI.

### VET-05 — Structured clinical records, signatures, and corrections

**Accountable:** Clinical reviewer and application engineering.  
**Dependency:** VET-04 protections and approved clinical-content contract.  
**Purpose:** Deliver the complete D-V4 record workflow.

**Required work**

1. Build the structured encounter and narrative sections required by Section 7 and the jurisdiction matrix. Include reliable patient identification and the encounter's actual client/custody context. Obtain the practicing-equine-veterinarian reviewer's documented assessment of completeness, workflow usability, and correction handling before clinical activation.
2. Support controlled contributors and an accountable signing clinician. Record authorship for each contribution where the workflow allows multiple contributors.
3. Implement versioned drafts, atomic signing, duplicate-request handling, immutable signed content, attributed addenda, late entries, entered-in-error handling, and consistent archive access.
4. Recheck credentials, authority, required fields, terms, and activation prerequisites at signing. Define safe behavior if eligibility changes while a draft is open.
5. Preserve actual encounter, entry, and signature times. Do not backdate signatures or imply that a later correction was part of the original signed content.
6. Ensure client/practice views clearly distinguish drafts, signed records, corrections, and externally issued attachments.

**Deliverables:** Clinical UI/API; lifecycle implementation; completeness validation; signature/correction evidence; concurrency and failure tests.

**Exit:** Structured scope is complete; one authoritative signature outcome survives concurrent requests; signed content cannot be overwritten through any supported route; corrections and archive behavior preserve the intended rights.

### VET-06 — Releases, recipient delivery, and lawful disclosures

**Accountable:** Application engineering and records/privacy operations.  
**Dependency:** VET-02 authority model, VET-04 enforcement, and VET-05 record interfaces.  
**Purpose:** Make each disclosure authorized, scoped, and reconstructable.

**Required work**

1. Implement release issuance by verified clients or authorized representatives. Validate authority at issuance and at subsequent access as required by the approved policy.
2. Capture record set, recipient, purpose, dates, consent text/version, and identity evidence. Make future-record/addendum scope explicit; default to selected existing content.
3. Implement independently reviewed legal-disclosure bases applicable to supported jurisdictions, including required equine-specific exceptions where relevant. Do not turn an exception into general trainer/barn access.
4. Verify external recipients and use controlled delivery. Separate authorizing a disclosure from recording successful delivery or access.
5. Enforce expiry and revocation, including existing links and background export jobs. Revalidate authorization before making queued outputs available.
6. Provide scope previews and accurate warnings about already delivered copies. Capture practice notifications without disclosing unnecessary content.

**Deliverables:** Release and legal-basis workflows; recipient delivery; disclosure ledger; revocation contract; operations procedures; end-to-end tests.

**Exit:** Barn grants cannot create releases; recipients see only authorized content; exceptional access has a validated basis; revocation prevents future platform access and does not falsely claim to recall copies.

### VET-07 — Retention, Free export, closure, and recovery

**Accountable:** Backend/platform engineering and records operations.  
**Dependency:** VET-02 custody, VET-04 storage policy, and VET-05/VET-06 record contracts.  
**Purpose:** Preserve complete, retrievable records for the required period.

**Required work**

1. Implement versioned retention policies with applicable triggers, jurisdiction overrides, later-contact effects, closure rules, extensions, and legal-hold precedence. Use the seven-year default without assuming every clock starts at creation.
2. Exempt retained clinical bundles from incompatible general account/horse deletion paths. Include dependent objects, necessary identity references, keys, releases, disclosures, and audit evidence.
3. Implement complete authorized exports as readable PDF plus manifest and relevant attachments. Identify signed versions, addenda, authorship, provenance, and the release/legal basis when applicable. Do not expose unrelated client or practice data.
4. Remove Premium dependency for this retrieval path. Provide authenticated fulfillment after downgrade, account closure, and practice closure without forcing paid reactivation.
5. Implement custodian assignment, successor verification, notices, request tracking, approved response deadlines, and escalation. Define retrieval when the original author is unavailable.
6. Test backup/restore and the interaction between holds, policy updates, deletion eligibility, object storage, derivatives, and restored data. Prevent stale restored authority from reopening revoked access.
7. Define authorized final disposal and backup lifecycle treatment. Do not describe retained backup material as already deleted or permit disposal while a hold applies.

**Deliverables:** Retention engine changes; export bundle; closure/custody process; request service procedure; restore evidence; disposal controls.

**Exit:** Account events cannot prematurely delete required records. Holds work. Complete Free-tier retrieval works for authorized requesters. Restored records, files, keys, and policy remain usable and appropriately restricted.

### VET-08 — Legal, privacy, claims, and operational readiness

**Accountable:** Counsel, privacy lead, product, and operations.  
**Dependency:** Starts with VET-00; final review uses implemented VET-02 through VET-07 behavior.  
**Purpose:** Align the product's operation, obligations, and public description.

**Required work**

1. Complete the jurisdiction matrix, including record content, service eligibility, client/representative authority, records ownership/custody, disclosure exceptions, retention clocks, copy deadlines, and closure duties.
2. Finalize the veterinary terms addendum, privacy changes, processing responsibilities, exclusions, release language, retention/closure disclosures, and client-facing explanations.
3. Update the PIA for actual data flows, recipients, storage, operators, retention, and incident handling. Do not treat the new clinical data category as automatically covered by an unchanged assessment.
4. Implement required terms/version acceptance before clinical actions, including existing sessions, APIs, and background paths. General terms acceptance is not a clinical release authorization.
5. Review all applicable claims and surfaces: onboarding, dashboards, legal pages, marketing, help text, and store copy. State precisely which workflows and jurisdictions are enabled. Do not make an unsupported national-compliance claim.
6. Complete and rehearse procedures for verification, identity/authority disputes, historical corrections, misclassified content, record requests, disclosures, holds, closure/succession, incidents, recovery, and stopping intake.

**Deliverables:** Recorded counsel/privacy reviews; final legal text; enforced acceptance; updated claims register; approved procedures with named owners and training/rehearsal evidence.

**Exit:** The implementation and published terms agree. Every operational obligation has an owner and working procedure. No required review is represented as complete while it remains pending.

### VET-09 — Integrated rehearsal, UAT, and release evidence

**Accountable:** QA/UAT lead and engineering lead; operations and Founder review their respective evidence.  
**Dependency:** All relevant preceding packages.  
**Purpose:** Demonstrate the complete workflow and enforce staged activation.

**Required work**

1. Verify the designated staging environment and its current configuration before using it. The PDF names `equine-sync-financial-assurance-staging`; that name alone is not proof of readiness or authority to use its data.
2. Rehearse migration and recovery against an authorized representative dataset. Use synthetic data unless an approved rehearsal requires protected production-derived data with appropriate controls.
3. Execute every scenario in Section 10 against the candidate build and configuration. Test integrations as well as isolated functions.
4. Complete role-based UAT with authorized practice staff, clients/representatives, restricted parties, and administrators as applicable; for the Veterinarian role at Gate A, use synthetic accounts under D-V13, with an optional friendly walkthrough by a known veterinarian recorded as comments only (no account, no obligation); veterinarian UAT with a practising clinician is a Gate B requirement. Verify persistence after reload and actual exported artifacts.
5. Record failures, fix them, and retest the failed behavior plus affected regressions. Do not substitute a risk-acceptance note for a failed mandatory confidentiality, integrity, authority, retention, or retrieval requirement.
6. Complete a pre-activation readiness dossier and present the applicable gate decision with its evidence. This readiness phase must be complete before clinical activation.
7. After the applicable authorization is recorded, perform that authorized rollout and capture runtime verification. Keep this post-authorization phase separate from the pre-activation readiness phase; it must not be treated as a prerequisite requiring deployment before deployment authority exists.

**Deliverables:** Migration rehearsal report; complete scenario evidence; UAT record; resolved defect register; restore/stop rehearsal; gate records; rollout/runtime evidence where authorized.

**Readiness exit:** Mandatory scenarios pass on the candidate build and the pre-activation dossier is complete. This establishes readiness for a gate decision, not permission to activate.

**Rollout exit:** The specifically authorized rollout is verified and recorded. If release authorization is pending, report readiness complete and rollout pending; do not claim rollout occurred or classify the finished engineering work as unimplemented.

## 9. Sequencing, PRs, and change control

| Stage | Work permitted in parallel | Condition to proceed |
|---|---|---|
| Establish baseline | VET-00 and initial VET-08 research/operations preparation | Shared contracts and source findings are reconciled. |
| Consolidate identity | VET-01; VET-02/VET-03 design against agreed interfaces | No contradictory identity or privilege mapping. |
| Implement authority and credentials | VET-02 and VET-03 | Required identity interfaces are stable and reviewed. |
| Enforce protected access | VET-04, with integration of VET-02/VET-03 | Authority and credential rules are implementable and tested. |
| Build clinical capabilities | VET-05, VET-06, and VET-07 against versioned contracts; VET-08 continues | Protected storage/access is available; incomplete features remain disabled. |
| Prove readiness | Final VET-08 and VET-09 | Full implementation is available in the controlled rehearsal environment. |
| Activate | Applicable gate in Section 11 | Evidence and required authority exist for that specific gate. |

Use separately reviewable PRs for role migration, authority/custody, credentials, clinical access/files, record lifecycle, releases, retention/export, and legal/UI changes. Follow repository policy for branch, review, and merge handling. Do not make unreviewed direct changes to production or treat this draft as merge authority.

Prefer additive, backward-compatible schema changes before retiring legacy behavior. Define compatibility duration and removal conditions. Do not restore an old vulnerable permission path as a rollback shortcut.

Each PR must identify package/requirements covered, material behavioral changes, migration/configuration impact, validation performed, unresolved dependencies, and activation state. Update the authoritative specification when scope changes rather than leaving conflicting instructions in different documents.

## 10. Mandatory acceptance matrix

Execute the following scenarios at minimum. A shared evidence item may support several rows if it explicitly demonstrates each expected result. Permission tests must exercise backend/direct access, not just hidden buttons. Use role-separated accounts and redacted evidence.

**Gate applicability:** Gate A requires the operational variants of AT-01 through AT-12, AT-14 through AT-17, AT-36 through AT-42, AT-45, AT-47 through AT-50, and AT-51 (AT-46 is withdrawn with the operational-note class); AT-52 runs after the public non-clinical release. Under D-V13 the Gate A evidence is produced with synthetic accounts on staging; a named cohort veterinarian is not required. Tests of inaccessible clinical functionality at Gate A must demonstrate denial, not acceptance of clinical data. Transfer/offboarding, failure handling, protected legacy information, actual encounter jurisdiction where relevant, and unexpected clinical intake must not be omitted merely because the pilot is called nonclinical. Review every other scenario for prerequisites of any enabled route and add it to Gate A when applicable. Record exact fixtures and expected outcomes for the gate being evaluated.

Gate B requires every applicable scenario AT-01 through AT-50 for the full clinical scope, including clinical variants of tests previously performed for Gate A. Gate C requires the clinical-pilot evaluation and revalidation of affected controls/configuration, and a new AT-42 public-claims check. A test may be scheduled for a later gate only when the related feature and all access paths are actually disabled and no enabled behavior depends on the control. Record that deferral explicitly; it is not evidence that the whole plan is complete. The not-applicable rules in Section 10.1 still apply.


| ID | Scenario | Required result | Package |
|---|---|---|---|
| AT-01 | Compare source findings to current baseline | Each F1–F11 finding is confirmed, corrected, or explicitly unresolved with evidence and owner. | 00 |
| AT-02 | Migrate invited and public-signup providers | Both use the intended access model; grants, assignments, memberships, and billing reconcile. | 01 |
| AT-03 | Repeat migration and recover from interruption | No duplicate identities/relationships or privilege expansion; recovery preserves source integrity. | 01 |
| AT-04 | Use old signup IDs, invitations, sessions, and permission caches | Compatibility does not reinterpret identities or restore retired privileges. | 01 |
| AT-05 | Exercise an ambiguous legacy assignment | No fabricated clinical authority; resolution is controlled and recorded. | 01–02 |
| AT-06 | Transfer ownership of a horse | New ownership does not automatically grant historical clinical access or release power; prior-client rights follow verified authority. | 02 |
| AT-07 | Use a representative, guardian, organization, or co-owner | Only documented scope is honored; unresolved or disputed authority fails safely. | 02 |
| AT-08 | Remove staff, transfer custody, and test cross-practice access | Attribution survives; former/foreign members cannot access records without a continuing valid basis. | 02–04 |
| AT-09 | Change provider class or self-report credentials | No clinical privilege escalation; controlled review is required. | 03 |
| AT-10 | Manually verify a license | Identity, source, status/restrictions, verifier, and timestamp are retained and reviewable. | 03 |
| AT-11 | Expire, suspend, revoke, or restrict a credential | Disallowed new clinical actions stop without a blanket grace period; authorized retrieval remains available. | 03–05 |
| AT-12 | Use multiple licenses in different jurisdictions | Eligibility follows the applicable encounter jurisdiction and restrictions, not a global verified flag. | 03 |
| AT-13 | Lose eligibility while a draft is open | Signing rechecks eligibility; the draft cannot bypass the new restriction. | 03–05 |
| AT-14 | Attempt access with only a barn/trainer/buyer horse grant | Clinical content and protected metadata remain unavailable without an independent valid basis. | 04 |
| AT-15 | Request attachments, previews, search results, and exports directly | All paths enforce clinical policy; document labels and facility permissions do not bypass it. | 04 |
| AT-16 | Use ordinary notes, messages, uploads, APIs, imports, or jobs during early pilot | Prohibited clinical intake is blocked by enforceable controls rather than warning text alone. | 04, 09 |
| AT-17 | Review/migrate legacy veterinary notes | Originals and provenance survive; confidentiality handling is controlled; no fabricated signatures or authority. | 04 |
| AT-18 | Submit an incomplete structured encounter | Required content and identity/provenance validation work; irrelevant fields are handled according to policy. | 05 |
| AT-19 | Edit drafts and sign concurrently/repeatedly | Version history is coherent; one authoritative signed version is produced; retries do not duplicate encounters/signatures. | 05 |
| AT-20 | Update/delete signed content through alternate routes | Ordinary mutation fails; original signed content remains unchanged. | 05 |
| AT-21 | Add a correction, late entry, or entered-in-error marker | Original content, actual entry time, author, and reason remain attributable; exports represent the correction accurately. | 05 |
| AT-22 | Archive a record | Intended client/practice/custodian access and export remain governed by policy. | 05–07 |
| AT-23 | Issue a release without valid client/representative authority | Request fails without disclosing protected content or creating usable authorization. | 06 |
| AT-24 | Release a limited record/date range and later add records | Only authorized scope is delivered; future records/addenda do not silently expand it. | 06 |
| AT-25 | Deliver to an external recipient or recipient practice | Identity and membership rules apply; unauthorized recipients cannot redeem delivery or broaden scope. | 06 |
| AT-26 | Revoke/expire a release with an existing link or queued export | Future access/download availability stops under the contract; already delivered copies are not represented as recalled. | 06 |
| AT-27 | Use a lawful-disclosure exception | Applicable basis, recipient, scope, reviewer, and actual disclosure are recorded; no blanket role privilege results. | 06 |
| AT-28 | Place a legal hold | Retention is protected; content access is not automatically granted. | 04, 07 |
| AT-29 | Exercise later contact, policy changes, and closure retention triggers | Disposal eligibility follows the approved rules; no universal creation-date assumption shortens retention. | 07 |
| AT-30 | Close owner, barn, clinician, and practice accounts | Required bundles survive; named custody and authorized retrieval continue. | 02, 07 |
| AT-31 | Downgrade to Free and request records after closure | Complete authorized retrieval works without a Premium purchase or paid reactivation. | 07 |
| AT-32 | Inspect an exported record bundle | PDF, manifest, addenda, signatures, provenance, and relevant attachments are usable and consistent; unrelated data is excluded. | 07 |
| AT-33 | Restore records and storage after simulated failure | Required content, files, keys, attribution, custody, and policy work; revoked access is not reopened. | 07 |
| AT-34 | Attempt disposal under a hold or before eligibility | Disposal fails; eligible final disposal follows approved rules and produces disposition evidence. | 07 |
| AT-35 | Exercise a record-request deadline and custodian succession | Identity checks, routing, notices, escalation, and fulfillment meet the approved operational policy. | 07–08 |
| AT-36 | Use stale terms acceptance or bypass the UI | Required clinical actions remain gated; ordinary terms acceptance cannot be reused as release consent. | 08 |
| AT-37 | Audit reads, writes, downloads, exports, and privileged actions | Relevant actor/authority/outcome evidence is retained; routine logs do not unnecessarily expose clinical content. | 04–08 |
| AT-38 | Make required audit or policy services unavailable | Sensitive actions follow documented failure behavior; no silent unaudited or unauthorized fallback occurs. | 04–08 |
| AT-39 | Disable one first-record prerequisite | All clinical intake paths reject use until the prerequisite is restored and validated. | 09 |
| AT-40 | Stop intake after clinical records exist | New intake/signing is controlled; signed records, authorized retrieval, export, retention, and holds remain intact. | 09 |
| AT-41 | Complete user journeys and reload | Correct identities, status, visibility, and persisted content remain consistent for each tested role. | 09 |
| AT-42 | Review product claims against enabled runtime behavior | Claims reflect the actual feature, jurisdiction, and cohort scope; no build/deployment status is presented as launch approval. | 08–09 |
| AT-43 | Replace an attachment or edit metadata after signature; race a draft edit with signing | The signed bundle remains bound to the original version and file content; unauthorized mutation fails; an authorized replacement/correction is attributable. | 04–05 |
| AT-44 | Request a historical correction after the author loses clinical eligibility or leaves a practice | The approved correction process preserves custody and attribution without allowing new care or unauthorized author access. | 02–05, 08 |
| AT-45 | Submit clinical material through an unexpected pilot/support/integration path | Further disclosure is contained; potential records and provenance are preserved; the case is reviewed and resolved through the incident procedure. | 04, 08–09 |
| AT-46 | Withdrawn under D-V12 (no operational-note class exists); veterinarian note intake denial is proven by AT-16 | Not run. | 04, 09 |
| AT-47 | Copy clinical material into a non-veterinarian provider note or upload | Role/classification does not exempt the information from applicable confidentiality and containment controls; source and provenance remain intact. | 02–04, 08 |
| AT-48 | Upload a Coggins/EIA result or CVI as a horse document at Gate A; attempt to upload a laboratory report or imaging through the same route | The certificate is stored as a horse document with provenance under owner-document visibility (D-V11); the laboratory report or image is refused by type before storage, with governed handling if clinical material nevertheless arrives. | 04, 09 |
| AT-49 | Enable a service dependent on supervision or referral and change that relationship | Required evidence, jurisdiction, scope, restrictions, and current status are enforced; a profile label or stale relationship cannot preserve eligibility. | 03, 08 |
| AT-50 | Attempt to treat Gate A, or the D-V9 public non-clinical release, as clinical or public-clinical authority | The elected exception opens only the non-clinical class to the public; clinical intake remains closed until Gate B and public clinical availability until Gate C. | 00, 08–09 |
| AT-51 | Run the Gate A set with synthetic Veterinarian, Equine Health Professional, and farrier accounts on staging (D-V13) | Every Gate A scenario passes on synthetic accounts whose licence records are flagged synthetic; no real practitioner data is present; the verification runbook rehearsal is recorded with the board lookup step performed and nothing stored. | 03, 09 |
| AT-52 | Observe the first real Veterinarian sign-up on production after the public non-clinical release (D-V13) | Within 14 days of the first sign-up: verification completed from board records within 3 business days, no note or clinical intake reached the account, every certificate upload sits under owner-document visibility; any miss trips the class back to invite-only pending review and is recorded. | 09, post-release |


### 10.1 Evidence and defect rules

For each scenario record: scenario ID, exact build/commit, environment and relevant configuration, execution time, actor roles, preconditions, expected versus actual behavior, result, redacted evidence location, defect links, and retest result. Preserve server-side evidence where a UI screenshot cannot prove authorization, persistence, retention, or audit behavior.

All mandatory scenarios must pass for the applicable clinical scope. A scenario may be marked not applicable only with a documented factual reason and reviewer acceptance showing that the behavior is genuinely absent from the approved scope; it must not be used to excuse unfinished required functionality.

Every failure must be fixed and retested, including affected integration paths. Reuse existing evidence only when it remains applicable to the exact candidate behavior/configuration and that applicability is documented. Do not claim prior green CI proves a changed permission, migration, or retention path.

## 11. Activation gates and stop conditions

### Gate A — Operational veterinarian pilot

**Required:** VET-00 through VET-04 requirements relevant to operational use; appropriate pilot terms/notices and operational support; migration reconciliation; credential onboarding; and demonstrated restrictions on clinical-capable notes, messages, uploads, imports, and legacy entry paths. Under D-V13 the named cohort may contain no veterinarian; the gate's evidence is AT-51 on synthetic accounts, and the optional friendly walkthrough is recorded if it occurred and recorded as not done if it did not.

**Permitted:** The specifically authorized scheduling, invoicing, and operational coordination workflows for the named cohort; messaging under the existing provider gate once it satisfies VET-04 and the applicable Gate A tests; and D-V11 certificate uploads (Coggins/EIA results, CVIs, vaccination certificates) as horse documents. No veterinarian note surface exists at Gate A. Laboratory reports, imaging, and other clinical results are not admitted before Gate B.

**Not permitted:** Real clinical intake or any claim that the clinical record capability is available. If nonclinical boundaries cannot be enforced, do not start this earlier pilot. Complete the clinical protections first.

### Gate B — First clinical record and clinical pilot

**Required:** Completed clinical scope from VET-00 through VET-08 and the pre-activation readiness phase of VET-09; supported jurisdiction/activity matrix; verified cohort eligibility; counsel/privacy readiness; terms enforcement; protected records/files; releases/legal disclosures; retention/export/closure; restore and stop rehearsal; passing mandatory acceptance evidence; operational owners; and recorded Founder clinical-pilot acceptance. VET-09 rollout/runtime verification follows this authorization and does not precede it.

Enforce gate conditions on the backend and in deployment configuration. A UI flag or a single enabled setting is not sufficient evidence that dependencies are complete. Scope activation to the approved jurisdictions and cohort. Recheck record-specific identity, authority, and credential conditions during use.

### Gate C — Public clinical availability

**Required:** Gate B evidence plus completed pilot evaluation, resolution of required defects, verified operating capacity, accurate user/store/marketing claims, and separate Founder public-launch authorization. Satisfy any other applicable EquineSync release gates independently.

Production deployment, runtime health, provider verification, pilot permission, and public-launch authority must be recorded separately. Do not convert one into another.

### D-V9 — Public non-clinical release of the Veterinarian class (elected)

Elected on 20 September 2026. The public non-clinical release of the Veterinarian class at hard launch is a separate gate from Gate A and from Gates B and C: before it, confirm FD-2026-09-11-01 and this exception in the decisions workbook, record the clinical-phase milestone, identify the publicly enabled routes and jurisdictions, complete the applicable public-launch, privacy, terms, support, and entitlement checks, run the Gate A scenario set against the public configuration, obtain the Founder's public-launch authorization, and open the D-V13 observation window (the first real Veterinarian sign-up is observed for 14 days under AT-52, and the tripwire returns the class to invite-only pending review). Keep the disabled clinical work visible in the completion register. Do not present the non-clinical public release as completion of this directive. Removing clinical records from V5 requires its own explicit scope change.

### Stop and recovery requirements

Before clinical intake, rehearse stopping new clinical activity without destroying or stranding existing records. The stop procedure must preserve authorized reading/export, retention/holds, custody, and incident investigation unless a specific security incident requires a separately controlled access restriction.

Define actionable monitoring and responsible responders for authorization failures, credential-status enforcement, audit gaps, export/request failures, deletion/hold conflicts, and storage/recovery failures. Avoid monitoring that copies unnecessary clinical content into logs or alerts.

If a critical authority, confidentiality, integrity, retention, or retrieval control fails, restrict the affected activity, preserve evidence, invoke the runbook, remediate, and reverify before reopening. Rollback must never remove signed records, erase disclosure history, or restore the old broad-access model.

## 12. Completion, handoff, and status reporting

The implementation handoff must contain:

1. Revalidated baseline and reconciled specification.
2. Accurate D-V1–D-V10 decision/approval record and supported jurisdiction/cohort record.
3. Requirement-to-package-to-PR-to-test traceability.
4. Migration scripts/procedures, rehearsals, reconciliation, unresolved-data disposition, and recovery evidence.
5. Final access, credential, clinical lifecycle, release, retention, export, and custody policies.
6. Complete acceptance/UAT evidence and a defect register showing fix-and-retest closure.
7. Counsel and privacy review records, legal text versions, and evidence of required consent enforcement.
8. Named operational owners, completed runbooks, training/rehearsal evidence, and request/escalation procedures.
9. Restoration, intake-stop, and rollback evidence.
10. Exact release configuration/build and separate records of deployment, runtime verification, pilot acceptance, and public-launch decisions as applicable.

Use these status terms consistently:

| Status | Meaning |
|---|---|
| Specified | Requirement and expected behavior are documented. |
| Implemented | The behavior exists in identified source changes; this alone does not prove runtime readiness. |
| Verified | Applicable checks passed for an identified build and configuration, with evidence. |
| Pilot-limited | Explicitly enabled only for the recorded cohort/jurisdictions and permitted workflow. |
| External dependency | A named legal, operational, credential, or authority input is required; owner and impact are recorded. |
| Release-authorized | The relevant decision-maker approved the specific gate and scope. |

Report each package's actual status, evidence, remaining dependency, and next action. Do not describe scope as complete while a mandatory requirement is unfinished or a required test has failed. Equally, distinguish completed engineering from a separate pending launch decision rather than obscuring both under one status.

### Founder issuance and release record

The following fields are intentionally unfilled; they must be completed by the responsible parties rather than inferred from this draft.

| Field | Recorded value |
|---|---|
| Directive issued by / date | Rian Ray, Founder — September 20, 2026 |
| D-V1–D-V13 approval record, including D-V4 and D-V10 dispositions and the D-V9, D-V11, D-V12, and D-V13 elections of 20 September 2026 | Approved by the Founder, September 20, 2026; to be entered in the Workstream F decisions workbook |
| Initial jurisdictions, activities, and cohort | To be named and validated |
| Named engineering, QA, counsel, clinical reviewer, multi-round review sign-off, and operations owners | To be assigned |
| Candidate build and deployment environment | To be recorded after baseline verification |
| Gate A decision | Not granted by this document |
| Gate B decision | Not granted by this document |
| Gate C decision | Not granted by this document |

## Appendix A — Source-to-requirement traceability

| Source concern | PDF reference | Required response in this directive |
|---|---|---|
| Conflicting provider roles and enums | F1–F2, p. 3; role model, pp. 5–6 | VET-00/01, D-V1, AT-01–05 |
| Inadequate credentials and proposed expiry behavior | F3, p. 3; Section 5.1, pp. 6–7 | VET-03, D-V2, D-V3 and D-V10, R-04–06, AT-09–13/49 |
| Barn log versus clinician records | F4, p. 3; Sections 5.2–5.3, pp. 7–8 | VET-04/05, D-V4, AT-17–22 |
| Premium-gated records/export | F5, p. 4; Section 5.5, p. 9 | VET-07, D-V7, AT-30–32 |
| Ordinary ledger sharing versus confidentiality | F6, p. 4; Section 5.3, p. 8 | VET-02/04/06, D-V5, AT-06–08/14–16/23–27 |
| Account deletion and record survival | F7, p. 4; Section 5.5, p. 9 | VET-07, D-V6, AT-28–35 |
| Release artifact absent | F8, p. 4; Section 5.4, p. 9 | VET-06, AT-23–27 |
| Provider document visibility and provenance | F9, p. 4; Section 5.2, p. 7 | VET-04/06, AT-15/25–26 |
| Terms and product exclusions | F10, p. 4; Section 5.6, p. 9; WP4, p. 11 | VET-08, AT-36/42 |
| Practice entity and record ownership | F11, p. 4; Sections 5.2–5.5, pp. 7–9 | VET-02/07, R-01/14, AT-08/30/35 |
| Pilot sequence and first-record gate | Work packages, pp. 10–11; D-V8, p. 13 | VET-04/09, Gates A–C, AT-16/39–40 |
| Structured scope versus free-text recommendation | Section 5.2, p. 7; D-V4, p. 12 | Structured D-V4 baseline, VET-05, AT-18–22 |
| Post-launch exception, elected 20 Sep 2026 | v1.1 redline Sections 1 and 3; no source-PDF D-V9 | D-V9, VET-00/08/09, Section 11, AT-50 |
| Certificate carve-out, no note class, role-classification boundaries, and launch without a cohort veterinarian (Founder elections 20 Sep 2026) | v1.1 redline Section 4.2 and VET-04 item 6 | D-V11, D-V12, D-V13, revised VET-03/04/09, AT-47–52 |

The encounter-client model, qualified legal ownership/custody model, lawful-disclosure path, protected attachment requirements, revised credential controls, precise retention clocks, operational-pilot restrictions, and expanded evidence matrix are corrections and implementation requirements developed in the review/build plan. They are not represented as pre-existing behavior in the source PDF.

## Appendix B — Primary-source verification starting points

Counsel must verify current applicable requirements, effective dates, jurisdiction coverage, and any later changes before clinical activation. These are sources examined or cited in the review, not an exhaustive legal matrix or a declaration that every rule applies to every EquineSync workflow.

- [California veterinary practice provisions, including client definitions](https://leginfo.legislature.ca.gov/faces/codes_displayText.xhtml?article=2.&chapter=11.&division=2.&lawCode=BPC&part=&title=)
- [California BPC §4857: confidentiality and disclosure circumstances](https://leginfo.legislature.ca.gov/faces/codes_displaySection.xhtml?lawCode=BPC&sectionNum=4857.)
- [California Veterinary Medical Board: licensing/renewal guidance](https://vmb.ca.gov/licensees/mcefaq_1.shtml)
- [California Veterinary Medical Board: delegated tasks and animal rehabilitation](https://www.vmb.ca.gov/laws_regs/rvttasks.shtml)
- [Florida §474.2165: records ownership, copies, and closure](https://www.flsenate.gov/Laws/Statutes/2025/474.2165)
- [Pennsylvania §31.22: veterinary recordkeeping](https://www.pacodeandbulletin.gov/secure/pacode/data/049/chapter31/s31.22.html)
- [Vermont veterinary administrative rules](https://sos.vermont.gov/media/5xshc2yy/veterinary-medicine-revised-administrative-rules-clean-copy-4-11-22.pdf)
- [FDA: VCPR, prescribing/dispensing animal drugs, and telemedicine](https://www.fda.gov/animal-veterinary/product-safety-information/veterinarian-client-patient-relationships-prescribingdispensing-animal-drugs-and-telemedicine)

### Supplementary research starting points

- [AVMA confidentiality state summary](https://www.avma.org/Advocacy/StateAndLocal/Pages/sr-confidentiality-patient-records.aspx) is a professional summary for locating issues; verify controlling statutes and board rules directly.
- [Texas Board of Veterinary Medical Examiners](https://www.veterinary.texas.gov/) is a research entry point. Locate the current specific patient-record and retention provisions in 22 TAC Chapter 573 and record their effective version in the jurisdiction matrix. A board homepage is not an exact rule citation. The seven-year default is a product policy, not a conclusion derived merely from a shorter state minimum.

## Appendix C — Implementation instruction

Proceed package by package against the verified V5 baseline within the authorization actually issued. Keep the registers and evidence current. Complete all authorized work that does not depend on an unresolved external input. Surface the exact missing authority or legal fact when it blocks dependent work, with an owner and a concrete resolution request.

Do not weaken record confidentiality, invent approvals, silently defer mandatory scope, or present planning as implementation. Deliver the full handoff package and the precise release state reached.


## Appendix D — Corrections and clarifications to the source plan

This appendix makes the handoff self-contained. The source column describes the 14-page PDF, not independently verified repository behavior. The response column states the directive's proposed requirement. Counsel validates legal propositions; the clinical reviewer validates clinical workflow; engineering and QA verify implementation.

| ID | Source position or gap | Requirement in this directive | Reference |
|---|---|---|---|
| C1 | The reader/release model equates the horse owner of record with the veterinary client (pp. 8–9). | Preserve the encounter client and verified representation separately from current ownership. Avoid deriving historic authority solely from a live owner field. | R-01; VET-02; AT-06/07 |
| C2 | The practice is treated categorically as records owner, including an automatically created sole-practice row (pp. 4, 7). | Record legal ownership and operational custody with their basis; a practice container alone is not evidence of ownership. | Section 7.1; VET-02 |
| C3 | The owner-release workflow and reader table do not fully specify a separate lawful-disclosure process (pp. 8–9). | Verify legal exceptions and actual disclosure events separately, including relevant treatment and equine-specific circumstances; a barn grant is never a clinical release. | R-08; VET-06; AT-27 |
| C4 | Clinical access becomes read-only 30 days after license expiry (p. 7). | No automatic allowance for disallowed new care after expiry. Preserve authorized historical retrieval and separately govern corrections. | D-V10; R-05/06; AT-11/44 |
| C5 | Clinical attachments reuse provider uploads and regulatory-document tags (pp. 4, 7). | Separate confidentiality from provenance and bind signed attachments to the authoritative record. Do not inherit incompatible facility visibility. | Section 7.2; VET-04; AT-15/43 |
| C6 | A seven-year class and practice-closure archive are specified, without a sufficiently defined trigger (p. 9). | Calculate retention using verified jurisdiction, later-contact, closure, and hold rules. Do not infer a universal creation-date clock. | D-V6; VET-07; AT-29 |
| C7 | Free-tier export and some post-closure requests are described, but operational fulfillment is incomplete (pp. 8–9). | Deliver complete exports and independently usable authenticated retrieval after downgrade/closure, with custody, notices, deadlines, and recovery. | R-10/11; VET-07; AT-30–35 |
| C8 | Four packages and a clinical feature flag are proposed (pp. 10–11). | Use ten packages, separate readiness/rollout exits, enforced gate prerequisites, and an intake-stop/recovery procedure. A flag alone is insufficient. | Sections 8–11; AT-39/40 |
| C9 | The decision table recommends free-text encounters first although Section 5.2 lists structured content (pp. 7, 12). | Explicitly record D-V4's structured-at-clinical-launch election and reconcile all acceptance requirements to it. | D-V4; VET-05; AT-18–22 |
| C10 | Unverified veterinarians retain ordinary notes, and existing notes remain under broader ledger rules (pp. 7–8). | No veterinarian note surface before Gate B (D-V12); protect sensitive legacy/misclassified material regardless of author class. | VET-04; AT-16/17/45–48 |
| C11 | Draft, signed, and archive language does not fully resolve editing and continuing access (pp. 7–9). | Version drafts, make signed content immutable, preserve attributed corrections, and apply explicit archive access rules. | Section 7.2; AT-19–22/43/44 |
| C12 | Non-veterinarian subtypes require credentials where applicable, without a complete service-eligibility lifecycle (p. 5). | Validate activity, jurisdiction, credentials, and required supervision/referral; classification alone grants no service authority. | D-V2; VET-03; AT-49 |

D-V9 and the delivery and register arrangements originate in the v1.1 redline, not the PDF; D-V11, D-V12, and D-V13 originate in the v1.4 redline. D-V9, D-V11, D-V12, and D-V13 were elected by the Founder on 20 September 2026 and become approved on entry in the decisions workbook, not by inclusion here.
