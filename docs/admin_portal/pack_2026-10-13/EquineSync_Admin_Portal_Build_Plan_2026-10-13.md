# EquineSync Admin — functionality and build plan

Prepared 13 October 2026 · Revision 3: Gated Founder-led AI build and section reviews · Initial operator: Founder only; employee access follows later

Revision basis: the Founder builds all parts with AI assistance; employee access follows later. This revision replaces broad delivery milestones with ten explicit APG gates, adds review guidance for every numbered specification section and all nine portal areas, and maps all 52 backlog tasks to gates. Original functionality is retained. Dated source-review findings remain a planning baseline; no application source, live provider, deployment or customer workflow was re-audited for this document transformation.

**How to use:** Section 8 controls gate entry, evidence, review and advancement. Section 12 contains the section-specific review checklists. Section 13 supplies copyable review, evidence and gate-decision templates. The Gate Register CSV tracks the ten gates; the Build Backlog CSV tracks their 52 tasks. All gates start NOT_STARTED; no implementation gate was passed by writing this plan. APG identifiers belong to this admin build plan and do not replace EquineSync's existing product/launch governance gates.

## 1. Recommendation

**Section review:** RV-01 in Section 12; apply at the gates listed there.

Extend the existing V5 **EquineSync Admin** portal into the Founder’s operating console. It should answer five questions: Is the business healthy? Who needs help? Is the product working? What requires intervention? Who changed what?

The first read-only release should give the Founder safe, accurate customer investigation. The next support release adds bounded recovery, case workflows and an overview limited to verified data. Actionable health monitoring follows APG-04; operational repair follows APG-05; full business metric assurance follows APG-06. Design employee permissions now, then enable employee access only after the Founder workflow and its controls have been demonstrated.

The Founder is the accountable builder, product owner, reviewer of demonstrated behavior, and release decision-maker. AI assists with investigation, implementation, tests, technical review and documentation. No engineering or QA hire is assumed. Functional owner labels elsewhere in this specification describe responsibilities the Founder initially carries, not staffing requirements.

This is a completion and hardening project. V5 already includes `/admin/portal`, platform roles, customer and facility views, billing, support, integrations, reports, audits, Assist, and feature activity. Reuse these foundations. A page’s existence does not establish that its data is complete, its workflow is usable, or its production integration works.

**Deliverables:** this gated specification, the gate-mapped build backlog CSV and the gate register CSV. No application code, customer data, provider configuration, employee access, or deployment was changed during this planning task.

## 2. Evidence and current state

**Section review:** RV-02 in Section 12; apply at the gates listed there.

Reviewed local V5 source at `65c11dce52cd09252d8fc6bee8ea3dc2d9cea755`, on `main`. A read-only remote check returned the same `main` SHA. The remote `release/production` ref was `1d51ca4bf67106a0373839efa614eef61acd73b7`. Those are repository identities, not independent verification of deployed behavior. Existing unrelated working-directory changes were left alone.

This review inspected selected relevant code and documentation, not every endpoint, deployment, or customer journey. Tests were not executed; live customer records, current financial totals, Sentry/PostHog dashboards, and provider consoles were not queried. “Present” below means present in the reviewed source. “Proposed” means work recommended by this plan. Absence from the reviewed material is a gap to verify, not proof that no implementation exists anywhere.

| Area | Present in reviewed V5 source | Work to prioritize |
|---|---|---|
| Employee portal and role separation | Portal shell and five platform roles; Barn Admin is separate from EquineSync Admin. [S1, S2] | Keep this boundary; Founder-only initial access; implement the permissions page and test every API, record, action, and export boundary. |
| Assisted customer access | Reason-required cross-account views with read auditing, account/horse/facility context, and secret scrubbing. [S1, S3] | Explicit field projections, complete joins, bounded sensitive access, and an understandable account timeline. |
| Sensitive account serialization | Assist reads the full user document and uses a secret denylist; that list omits fields identified as secret by the shared user serializer. [S3, S4] | First engineering priority: verify and repair this mismatch before expanding assisted access. This is a source-level exposure concern, not a confirmed live incident. |
| Customer support | Ticket creation, queues, notes, assignment/status foundations. The Assist account lookup uses different requester fields from ticket creation’s `submitter_user_id`. [S3, S5] | Correct linkage; ensure tickets created through all supported channels appear on the right account. Add response history, priorities, targets, incident linkage, and resolution verification. |
| Business overview | Counts of users, facilities, horses, subscriptions, approvals, and an MRR card. [S6] | One metric definition service; distinguish customer accounts from people and facilities; show unknown/partial data accurately. |
| Revenue calculations | Portal MRR sums active `amount_cents`; another billing surface contains monthly-equivalent logic. [S6, S7] | Reconcile billing intervals, plan fallback, discounts, currency, collection status, and test exclusions before presenting trusted revenue. |
| Integration health | Configuration and limited event/queue summaries. Some “healthy” labels follow key presence or scheduler enablement. [S8] | Separate configured, enabled, recently successful, degraded, failed, stale, and unknown. Add timestamps and end-to-end evidence. |
| Feature monitoring | Feature activity, denied/failed outcomes, and related tickets drawn from a capped audit sample. [S1, S3] | A feature registry linked to outcome metrics, synthetic tests, defects, releases, and affected accounts. Expected authorization denial is not a product failure. |
| Authentication | Shared MFA/session mechanisms exist. AuthContext returns an MFA challenge, but the dedicated AdminLogin treats the response as a user and has no challenge step. [S9] | Complete this login path and require MFA for privileged access; prove enrollment, recovery, step-up, expiry, and revocation. |
| Audit durability | The shared audit writer explicitly fails open on storage errors. [S12] | Sensitive access/actions need a durable audit or outbox record and a defined failure policy; an attempted audit call is not proof of a persisted record. |
| Subscription reports | Tier distribution groups by `tier`, while reviewed billing/subscription logic uses `plan_tier_code`. [S13] | Map canonical fields before relying on plan distribution or exported totals; test legacy rows explicitly. |
| Analytics | PostHog client code exists with development/staging gates, event/property restrictions, and replay off. [S10] | Use governed first-party operational records for account-specific metrics. Treat expanded telemetry and production PostHog as separate approved work. |
| Release evidence | CI includes a known-failure non-regression mechanism and excludes designated live tests. [S11] | Show raw test outcomes, accepted baseline failures, new failures, live-test coverage, and deployed SHA separately. |

Earlier planning context informed care and access requirements; current source supersedes older implementation notes, particularly older notes describing PostHog as directive-only. Prior care specifications remain requirements to preserve and validate, not proof that every care workflow is implemented.

## 3. Portal structure and required capabilities

Use nine top-level destinations. Existing pages can become tabs or linked detail views so the Founder does not have to navigate seventeen separate sections to resolve one issue.

### A. Overview — the Founder’s daily starting point

**Section review:** RV-A in Section 12; gate closure requires the checks applicable to this section's implemented scope.

- A priority queue: active incidents, customers blocked from working, payment/access mismatches, failed deliveries or jobs, sensitive requests, and approvals.
- Three primary business outcomes: retained active customer accounts, normalized recurring revenue, and critical workflow success. Each links to the customers or workflows explaining the movement.
- Supporting cards: new and activated accounts, paid accounts, trial conversion, overdue subscriptions, open/aging support tickets, unresolved sync conflicts, and integration exceptions.
- Compare a selected period with the previous equivalent period; filter by customer segment, plan, environment, app release, and platform where supported.
- Every card shows its definition, period, data-through timestamp, environment, coverage, and a link to detail. “No observations,” “not connected,” “partially available,” and zero are distinct.
- Provide a compact daily digest and weekly operating review. Avoid duplicating alerts already acknowledged; delivery destinations are configured later, not assumed.

### B. Customers — a complete account workspace

**Section review:** RV-B in Section 12; gate closure requires the checks applicable to this section's implemented scope.

Search people, customer accounts, facilities, provider practices, and horses using authorized identifiers. Search results must make clear which entity is being opened and whether it is a real customer, internal/test account, or archived record.

The customer workspace should contain:

1. Identity, verification, account status, customer segment, contact preferences, and authorized contact person.
2. Memberships across barns/practices, role and grant history, horse relationships, guardian/leasee context where relevant, invitations, and removed access.
3. Subscription channel, plan/version, limits, seat usage, entitlements, trial and renewal dates, payment/access mismatches, and provider source references.
4. Onboarding/import progress, last successful meaningful activity, app version/device category, recent errors, pending offline changes, and sync exceptions.
5. Tickets, communications, incidents, administrative actions, and customer-visible changes in one timestamped timeline.
6. A “Why can’t this customer do this?” diagnostic: selected actor, account, facility/horse, feature and action → allow/deny, governing role/grant, entitlement, suspension, flag, and relevant expiry. Evaluate the same policy code used by the product.
7. A record-completeness indicator: pagination, result counts, truncation, sources unavailable, and data-through time. Never silently turn a capped list into “all records.”

**Initial support actions:** send an existing verification/reset/invitation workflow to the verified destination; revoke sessions; correct permitted non-clinical metadata; reopen a support case; rerun an eligible failed import/job; request an entitlement reconciliation; issue an approved account credit/refund through the correct provider workflow. Each action is individually authorized and audited.

Identity changes, MFA recovery, ownership/custodianship changes, grants, suspensions, refunds, exports and deletion require distinct workflows. A free-text reason is context, not identity verification or authorization. Do not provide a generic “edit any database field” box.

Start with a read-only “view effective experience” diagnostic. If customer-session impersonation is later justified, require a time-limited support session, visible operator banner, ticket/purpose, explicit scope, preserved operator identity, and enforced prohibitions on payments, signing, clinical actions, and permission escalation. It is not necessary for the Founder MVP.

### C. Support and customer success

**Section review:** RV-C in Section 12; gate closure requires the checks applicable to this section's implemented scope.

- One ticket queue with category, severity, account/feature/platform, owner, state, opened/updated timestamps, due time, and escalation.
- Suggested states: new → triaged → investigating → waiting on customer/provider → resolved → closed; support reopen and duplicate linking.
- Separate internal notes from customer messages. Record recipient, channel, template/version, sender, delivery outcome, and replies. Use an existing helpdesk if one is already in use; synchronize its case ID instead of building a second inbox.
- Link related errors, request IDs, incidents, releases and feature flags to a ticket. Group several affected customers under one incident without copying their private records into it.
- Runbooks for login/MFA, missing horse or facility access, invitation failure, incorrect entitlement, duplicate charge, failed payout, missing notification, import problems, offline conflict, and document access.
- Structured resolution codes, reproducible steps, time-to-first-human-response, time-to-resolution, reopen rate, and optional satisfaction feedback.
- Onboarding checklist, import validation, training/help content, customer follow-up dates, cancellation reasons, and account-risk reasons. Risk signals must show their evidence and permit human correction.

The portal supports customer communication but this planning work sends no messages. Alert and support response targets must match actual staffing; Founder-only access is not a promise of 24/7 support.

### D. Revenue, subscriptions, and entitlements

**Section review:** RV-D in Section 12; gate closure requires the checks applicable to this section's implemented scope.

- Maintain three separate views: **EquineSync subscription revenue**, **EquineSync earned platform/service fees**, and **customer/provider transaction volume and settlement**. A provider invoice is not automatically EquineSync revenue.
- Normalize monthly, six-month and annual subscriptions; handle trials, discounts, proration, cancellation dates, refunds, credits, chargebacks, collections, and multiple currencies explicitly.
- Show billing source/channel and last reconciliation for web and app-store subscriptions. Respect each provider’s supported cancellation/refund workflow.
- Reconcile provider subscription/payment status, local subscription state, and effective product access. Queue inconsistencies such as “paid but locked out,” “cancelled but still entitled,” and “duplicate active plans.”
- Show connected-account onboarding, practice relationship, outstanding KYC requirements, payout restrictions, payment/refund/dispute status, fee calculations and exceptions, using safe provider references rather than raw identity documents or bank details.
- Add renewal/failure recovery and cancellation review with reason and outcome. Distinguish expected dunning from an application failure.
- Show revenue bridge, recurring revenue at risk, collection recovery and plan movement. Record financial exports and reconciliation sign-off.
- Financial statements, recognized revenue, tax treatment, payroll and general ledger remain with the accounting system; the portal can link or import reconciled summaries. It is not a replacement accounting package.

### E. Product health and incidents

**Section review:** RV-E in Section 12; gate closure requires the checks applicable to this section's implemented scope.

This area should detect failures before customers report them and explain impact when they do. It needs four complementary sources: real workflow outcomes; errors/logs/traces; controlled synthetic journeys; and human support reports. None alone proves the entire product works.

- Errors grouped by release, workflow, platform, severity and sanitized fingerprint; affected account count with restricted drill-down.
- API availability, latency, traffic, unexpected error rate, capacity and database/storage health.
- Critical workflow attempts, success, failure, pending state, duration and abandoned/unknown outcomes; distinguish expected validation/permission denial.
- Background-job heartbeats, last start/success, duration, processed/failed items, retry count, oldest queued item, missed schedules and dead-letter queues.
- Webhook processing lag, signature failures, duplicate suppression, out-of-order handling, retry exhaustion, reconciliation discrepancies and safe replay.
- Email/SMS/push state separately: requested, queued, provider accepted, delivered when supported, bounced/failed, opted out, and unknown. Accepted does not prove receipt or reading.
- Offline queue size, oldest unsynced item, conflict volume, reconciliation outcomes, unsupported client versions and failed retries.

Offline indicators show the last state reported by the device. The server cannot observe a local-only write on a device that has not reconnected; show the last contact time and this uncertainty rather than presenting a complete live queue. Likewise, software notification failures are distinct from a customer’s actual missed-care event; platform support must not become the customer’s care decision-maker.
- Incidents with severity, owner, affected features/accounts, onset and detection times, mitigation, communication status, verification, resolution and follow-up actions.
- Independent availability alerts and a fallback runbook outside the portal, so an outage of EquineSync does not hide its own incident tools.

### F. Features, releases, and quality

**Section review:** RV-F in Section 12; gate closure requires the checks applicable to this section's implemented scope.

Create one operational feature registry covering all V5 product modules and linking proposed/unbuilt capabilities without suggesting they are active. For each feature record:

- Stable feature ID, description, product owner and engineering owner.
- Customer roles/segments, required entitlements, dependencies and supported web/native/offline surfaces.
- Lifecycle: proposed, building, test-only, pilot, released, disabled or retired.
- Current flag/cohort state, authorized release scope and change history.
- Required journeys and permission-denial tests; last run, environment, build SHA, expected/actual outcome and evidence.
- Observed runtime status and freshness, separately from lifecycle, configuration and testing.
- Open defects, affected customers, support trend, performance/reliability objective and recovery/runbook link.

Every release should show code SHA, deployed version by environment/surface, migrations, feature flag changes, test results, known failures, rollout cohort and rollback plan. Add a release checklist and a post-release watch window. A green non-regression CI result must not hide baseline failures or missing live-provider/native tests.

Flags are scoped operational controls. They must not bypass permissions, paid entitlements, care authority, or rollout approvals. Changes require a preview of affected accounts, a reason, expiry where appropriate, and a rollback path.

### G. Integrations and data operations

**Section review:** RV-G in Section 12; gate closure requires the checks applicable to this section's implemented scope.

- Service inventory: purpose, accountable owner, environment, configuration, observed connectivity/success, last check, dependent features, usage/cost, quota, renewal/expiry, incidents and provider links.
- Cover the providers actually used by the approved feature set: payment/store billing, email, SMS, push, object storage, database/hosting, error reporting, analytics, signatures and AI where applicable. Do not assume a vendor is active merely because it appears in a source register.
- Imports: validation preview, per-row issues, duplicate detection, progress, cancellation where safe, retry and reconciliation. Identify the import batch responsible for each change.
- Data integrity: orphaned memberships, invalid grants, duplicate identities, inconsistent horse ownership, incorrect subscription linkage, incomplete document references and failed retention jobs.
- Backups: last successful backup, coverage, age, recovery point/objective, restore test and exceptions. A successful backup job does not prove recoverability.
- Safe recovery: dry run, bounded selection, snapshot/reference, approved execution, before/after evidence and reconciliation. Never restore production wholesale from a portal button without an explicit recovery procedure.
- Exports: business purpose, scoped permission, redaction, expiry, download audit and protection against spreadsheet formula injection.

### H. Trust, sensitive requests, and audit

**Section review:** RV-H in Section 12; gate closure requires the checks applicable to this section's implemented scope.

- Privacy/access/export/deletion requests with identity verification, scope, dependencies, retention/hold exceptions, due date, execution evidence and closure.
- Dedicated restricted queues for safeguarding, minor/guardian issues, abuse reports, account compromise and veterinary/clinical confidentiality concerns.
- Provider credential verification/expiry and disputed access/ownership cases, with restricted evidence and specialist escalation where appropriate.
- Append-only administrative activity: who, platform role, scope, purpose/ticket, object, time, action, permitted before/after diff, result, approval and request ID. Sensitive reads and exports are audited too.
- Audit retention, integrity verification, access reviews and export controls. Never log passwords, tokens, MFA material, bank data, private message bodies or full clinical records.
- Catalog all policy/configuration changes and retain version history. A system administrator does not acquire authority to prescribe treatment, attest medication administration, sign as a customer, or fabricate actual care completion.

### I. Administration and employee access

**Section review:** RV-I in Section 12; gate closure requires the checks applicable to this section's implemented scope.

For the Founder release, use a named Founder account and keep the role model intact. Enforce MFA, short privileged sessions, reauthentication for sensitive actions, recoverability and session revocation. Show environment and support context prominently.

Later add approved employee onboarding, named accounts, role/scope assignment, expiry, access reviews, immediate offboarding, session revocation, and access-change audit. Employee sign-up must never be inferred from an email domain or ordinary customer role.

Expose the permissions matrix from the same backend policy used to authorize requests. Add narrowly scoped operations/engineering and reporting capabilities if needed rather than giving everyone broad platform administration.

## 4. Roles and action controls

**Section review:** RV-04 in Section 12; apply at the gates listed there.

| Role/capability | Intended access | Key limits |
|---|---|---|
| Founder / `super_admin` | Business overview, sensitive decisions, access administration and all authorized operations | Named account, MFA, audited purpose, reauthentication, explicit confirmation for irreversible actions; customer domain rules still apply. |
| `platform_admin` | Platform operations, incident/configuration workflows and approved account support | No automatic permission to change employee roles, clinical records or financial limits. |
| `support_admin` | Assigned cases, customer diagnostics and individually permitted recovery actions | Minimum necessary record access, ticket-linked purpose, no unrestricted bulk export or finance writes. |
| `billing_admin` | Subscriptions, reconciliation, approved credits/refunds, payment/provider exceptions | No private clinical/message content; monetary limits and high-risk approvals. |
| `read_only_auditor` | Approved audit/reports and review evidence | Read-only is still scoped; not universal permission to view every customer record or download raw data. |
| Future engineering capability | Sanitized errors, incidents, deployments, jobs and feature health | No default customer-content access; temporary incident-scoped access when needed. |
| Future business reporting capability | Aggregated approved metrics | No direct identity or sensitive case access. |

The first five names reflect current platform roles; the exact matrix above is a proposed target policy, not a claim that current permissions already match. Engineering/reporting may be capability bundles rather than new role strings.

**All mutations need a common contract:** actor; active role/scope; ticket/purpose; target; expected record version; preview; idempotency key; permission and policy evaluation at execution; before/after diff with redaction; outcome; and verification. Long-running actions return an action/job ID and expose pending/failed/partially completed states. Retry must not duplicate money movement, messages, entitlement grants, or care records.

Proposed risk tiers:

- Routine: approved resend and permitted metadata repair, within policy, with audit and throttling.
- Sensitive: session revocation, access correction, suspension, bounded refund/credit or replay; reauthentication, effect preview, explicit confirmation and verification.
- Critical: employee privilege escalation, mass changes, ownership transfer, destructive deletion/export, large refunds, or production recovery. Require independent approval once there are two authorized people.

For Founder-only operation, do not pretend that self-approval is two-person review. Either block the critical action until a second approver is available, or use a specifically approved sole-operator procedure with strong reauthentication, recorded justification, preconditions, recovery evidence, and later review. Sensitive dollar limits, deletion policy and critical-action exceptions are decisions to settle before implementing those write actions; read-only planning and diagnostics can proceed.

Prefer explicit minimum-necessary projections over full-document serialization. Preserve the documented ability to assist across accounts while separating routine metadata from restricted content. Proposed access refinements must be reconciled with current Founder directives during implementation.

This design applies least privilege, default denial and server-side authorization on every request, consistent with [OWASP’s authorization guidance](https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html). A hidden navigation item is never an authorization control.

## 5. Business metric specification

**Section review:** RV-05 in Section 12; apply at the gates listed there.

### Shared calculation contract

Store a versioned definition for each metric: business question; grain; numerator/denominator; qualifying statuses/events; source; event-time basis; reporting window/timezone; exclusions; dimensions; currency; freshness target; owner; quality checks and permitted drill-down. Store timestamps in UTC and display an explicit reporting timezone. Evaluate subscription access as of the reporting instant, not the time a dashboard happens to refresh.

Use a canonical `customer_account_id` mapping, not “number of users” or “number of barns” as a proxy for customers. A single person may belong to several facilities; one paying organization may own several facilities; standalone trainers/providers/owners may be separate customers. Keep user, account, facility, practice, horse, subscription and payer IDs distinct.

Exclude staff, Founder, demos, synthetic tenants and test transactions from customer/business totals by explicit flags. Background jobs, bots, admin-assist reads and replayed events do not independently count as customer value events. Preserve them in labeled operational/QA views. Show counts and denominator sizes with rates; a zero denominator is N/A, and low-volume cohorts should not trigger misleading percentage alerts. Suppress small sensitive segments under a defined reporting policy.

No measured baselines or numeric business growth targets were established in this task. Collect an initial clean baseline, then choose targets by segment and staffing/cost model. Proposed freshness values below are engineering requirements to validate, not claims of current performance.

### Three primary outcomes

| Metric | Definition and decision | Source / owner / freshness |
|---|---|---|
| Retained active customer accounts | Count and share of eligible accounts active in both the previous and current complete 28-day periods. Active means at least one approved, successful value-producing workflow in that account’s segment, not a page view. Denominator: accounts active in the previous period; cancelled accounts remain in it. Segment alongside cohort retention. Reveals whether customers return for real value; low-frequency services need longer companion windows. | Governed first-party domain events + account mapping; Product/Founder; daily. |
| Normalized subscription MRR | Sum the contracted recurring amount after recurring discounts for in-scope current paid subscriptions, divided by months in the billing period. Monthly = /1; six-month = /6; annual = /12. Show active and past-due recurring value separately under a versioned policy; exclude trial/free/test, taxes, one-time charges and provider transaction volume. Report by currency until approved FX rules exist. Reveals subscription scale and movement; it is not cash collected or recognized revenue. | Canonical subscription ledger reconciled to billing providers; Finance/Founder; daily, preliminary until reconciled. |
| Critical workflow success | Among eligible logical attempts whose deadlines have elapsed, the share that reached verified terminal success within the workflow-specific deadline. The numerator and denominator use the same matured-attempt cohort. Retries share one logical attempt ID. Keep pending within deadline separate; timeout/unknown after deadline cannot silently count as success. Report each critical workflow and platform; do not average away a failing payment or care workflow. | First-party outcome events, traces and reconciliation; Engineering/Founder; proposed 5-minute refresh. |

### Required diagnostic metrics

| Group | Metric and definition | Action / owner |
|---|---|---|
| Acquisition | New real accounts by segment/source; qualified demo-to-account conversion only if lead/CRM identifiers are connected | Find useful acquisition channels; Founder/Growth. |
| Activation | Accounts completing the segment’s onboarding and first successful value event within 14 days / eligible new accounts with a full 14-day observation window | Fix onboarding friction; Product. Barn, trainer and provider activation criteria must differ. |
| Time to value | Median and p90 time from account creation to first qualifying success, alongside the share still unactivated | Avoid a fast-success metric that hides unsuccessful customers; Product. |
| Engagement | Weekly/monthly active users and accounts; successful workflow adoption / accounts eligible for that workflow | Prioritize useful features; Product. Multi-role people deduplicate within the defined grain. |
| Retention | 28/56/84-day activation-cohort retention; cancellation rate; cancellation reasons | Diagnose retention by segment and cohort; Founder/Product. |
| Trial conversion | Trial accounts becoming paid within an agreed post-trial window / trials that have completed that window | Tune enrollment; Founder/Finance. Do not include still-open trials. |
| Recurring revenue movement | Opening MRR + new + expansion + reactivation − contraction − churn = closing MRR | Explain growth; Finance. Show corrections/FX separately so the bridge reconciles. |
| NRR / GRR | NRR = (opening cohort MRR + expansion − contraction − churn) / opening cohort MRR. GRR excludes expansion. Exclude new accounts from both. | Monitor account economics; Finance. Consistent currency and dates required. |
| Collections | Cash collected, failed invoices, aging balance, recovered overdue invoices, refunds/credits/disputes | Work collection and payment exceptions; Finance. Distinguish invoice count from value. |
| Platform fees and volume | Eligible successful customer transaction volume; platform fees charged/earned; reversals; payouts and payout failures | Monitor payment operations; Finance. These are separate from subscription MRR. |
| Unit economics | Direct provider/hosting/storage/AI/message costs by month and, where allocation is valid, per active account; contribution estimate with cost coverage | Control operating costs; Founder. Unallocated expenses remain visible. |
| Growth economics | Attributed acquisition spend / new paying accounts; payback from contribution margin; coverage of attribution | Add when CRM/spend inputs and adequate cohorts exist. Do not fabricate LTV from immature retention. |
| Support demand | New tickets per 100 active accounts; open backlog; oldest unowned ticket; tickets by feature/severity | Staff and prioritize recurring defects; Support. |
| Support performance | Median/p90 first human response and resolution; target breach rate; reopen rate; satisfaction with response count | Improve support quality; Support. Define business-hours clock and paused waiting states. |
| Reliability | Availability and latency per critical journey; unexpected failure rate; error-budget use where objectives exist | Mitigate customer impact; Engineering. Expected denials remain a separate security/usability signal. |
| Delivery and sync | Delivery failures/unknowns, webhook lag, oldest job, missed schedules, conflict count and age, unsynced operations | Resolve lost/stuck work; Operations. |
| Security and access | Privileged changes, unusual sensitive reads/exports, expired access, MFA coverage and unresolved high-risk cases | Review access or escalate; Founder/Security. These are alerts/guardrails, not growth goals. |
| Data quality | Missing/late/duplicate events, unmapped accounts, source reconciliation difference, stale views | Mark affected metrics incomplete and repair instrumentation; Engineering/Data owner. |

Adoption events may include persisted care records, confirmed moves, lesson scheduling, authorized owner updates, completed document workflows and provider work—only where that product feature is implemented and verified. Clinical treatment outcomes are not a platform engagement score.

Use internal operational IDs only in governed first-party storage. Do not send identities, account contents, private notes, clinical details, minor data or unrestricted IDs into PostHog to make these metrics easier. Existing PostHog controls must remain intact until a named change is reviewed and approved. Raw customer-account drill-down belongs in the authenticated portal.

## 6. How to establish that features work

**Section review:** RV-06 in Section 12; apply at the gates listed there.

Register every feature against the matrix below; apply the common checks to each eligible role, entitlement, platform and environment. A successful unit test or provider ping is only one layer of evidence.

| Product family | Success journey | Required failure/authorization proof | Operational signal |
|---|---|---|---|
| Authentication and enrollment | Register/invite → verify → MFA/login → correct role landing | Expired/reused tokens; suspended user; customer denied portal; admin recovery | Completion, failure, token/MFA problems, time to value |
| Account/facility membership | Accept invitation → correct barn/practice and permissions | Unrelated barn, revoked member, expired grant, multi-barn context switch | Invite backlog, denial reasons, membership integrity |
| Horse ledger and access | Authorized person opens/updates the correct horse record | Unrelated horse and removed custodian denied across UI/API/export | Unexpected denials, missing links, persistence failures |
| Care/feed/medication | Authorized preparation and separately recorded actual execution persist correctly | Preparation does not imply administration; duplicate retry does not repeat completion; unauthorized edits denied | Failed/stuck writes, contradictory states, attribution gaps |
| Turnout and horse moves | Authorized plan plus separately confirmed per-horse move/gear/exception | Plan edit does not change actual location; executor cannot rewrite plan without authority | Unconfirmed moves, conflicts, missing actual-state evidence |
| Trainer/lessons/workforce | Book/update lesson or assignment → authorized participant sees persistent state | Overlap, cancellation, seat/role constraints, unrelated student denied | Scheduling failures, duplicate jobs, owner visibility |
| Provider/practice and clinical | Authorized provider/practice work and permitted document/record delivery | Practice boundary, expired consent/access and clinical confidentiality | Missing linkage, delivery failure, restricted-access exceptions |
| Guardians/minors and communications | Approved guardian and communication route receives correct permitted content | Restricted adult/minor contact blocked; no content leakage in notifications | Policy denials separately from failures; restricted incident queue |
| Community help/delegation | Scoped task offered/assigned → acknowledged → truthful completion/escalation | Sharing does not grant treatment or instruction-edit authority; revoked helper denied | Unacknowledged and overdue work, invalid authority transitions |
| Billing/entitlements | Verified purchase/renewal → reconciled plan → correct limits/access | Duplicate/out-of-order webhook, refund/cancel, failed payment, app-store restore | Payment/access mismatch, processing lag, reconciliation error |
| Messaging/notifications | Product event → allowed recipient/channel → tracked delivery state | Opt-out, duplicate event, bad recipient, expired push token, provider rejection | Accepted versus delivered, backlog, failure and unknown state |
| Documents/signatures/imports | Authorized upload/import → correct object → authorized read/sign/export | Cross-account access, expired URL, bad file, duplicates, partial import | Storage/write failures, completion, retry, missing references |
| Reports/exports | Filters and permissions → complete reproducible result with date basis | Unrelated rows excluded; invalid source/stale data labeled; export access expires | Generation failures, truncation, reconciliation, download audit |
| Offline/native | Offline change → reconnect → reconcile once → verified persisted result | Conflict, out-of-order replay, old app, revoked permission while offline | Oldest pending item, conflict age, failed replay, crash-free sessions |
| AI assistance, if enabled | Authorized draft/suggestion → human review → valid permitted action | Sensitive input restrictions, no autonomous clinical/payment/permission action, failure fallback | Latency, errors, cost, review/acceptance, policy violations |

Synthetic tests use isolated marked tenants, non-sensitive fixtures and controlled recipient sinks. Payment tests use supported test environments; never create real charges, customer messages, care attestations or signatures just to make a health indicator green. Production checks should be safe reads or explicitly designed reversible synthetic actions with isolation and cleanup. Production-native/provider paths still need appropriate real-environment evidence; a sandbox pass does not replace it.

The monitoring approach combines customer-visible checks with internal diagnostics, following the distinction in [Google SRE’s monitoring guidance](https://sre.google/sre-book/monitoring-distributed-systems/). It is intended to reduce time to detect and recover, not to guarantee that every defect will be found.

### Status and alert contract

Keep three separate fields: **lifecycle** (e.g. pilot/released), **verification** (tested/failed/not run/stale, with build/environment), and **runtime** (healthy/degraded/failed/unknown, with evidence time). Configuration is an additional fact. No data or a failed monitoring query must never become green.

Each alert needs severity, qualifying rule, observation window, denominator/sample minimum, freshness, affected scope, owner, runbook, deduplication key and resolution rule. Route only actionable conditions. Group related errors into one incident; distinguish a provider outage from hundreds of identical downstream symptoms.

Provisional policy: suspected data exposure, incorrect financial mutation, lost/corrupted care records, and broad critical-workflow outage require immediate review/escalation. Lesser isolated failures enter the work queue. Set numeric thresholds after baseline collection and a recovery drill; define an explicitly staffed urgent escalation path even while the Founder is the only portal user.

## 7. Technical build approach

**Section review:** RV-07 in Section 12; apply at the gates listed there.

Retain the current React portal and FastAPI service. Use the existing policy and domain services rather than copying business rules into a second application. A separate admin hostname can later improve deployment and session isolation, but the initial security boundary is enforced API authorization—not the URL.

```mermaid
flowchart LR
  F[Founder now / employees later] --> A[EquineSync Admin UI]
  A --> G[Admin API: authentication, policy, audit]
  G --> R[Customer and operational read models]
  G --> C[Controlled domain commands]
  C --> D[Existing product services and providers]
  D --> E[Outcome events and reconciliation]
  E --> R
  E --> H[Health checks, incidents and alerts]
  H --> R
```

Recommended components:

1. **Read models:** indexed customer context, subscription/entitlement reconciliation, support timelines, feature health and metric snapshots. Cache safe aggregates with explicit data-through time. Avoid expensive dashboard scans over production collections on every refresh.
2. **Admin action service:** explicit action schemas and permission checks; dry run/preview, idempotency, concurrency/version control, approvals, domain-service execution and audit. No browser-to-database or browser-to-provider secret access.
3. **Reliable outcome events:** version, logical attempt/event ID, event time, ingestion time, account context in restricted storage, feature, action, outcome category, platform/build, duration and correlation ID. Persist the business write and its event reliably through an outbox or an equivalent mechanism; deduplicate consumers and handle late events.
4. **Monitoring adapters:** existing Sentry/logs plus job/webhook/storage/provider signals and controlled synthetics. Add trace correlation where it helps diagnosis. [OpenTelemetry’s signal model](https://opentelemetry.io/docs/concepts/signals/) provides the distinction between metrics, traces and logs; vendor choice can follow the existing stack.
5. **Metric definitions and rollups:** one versioned calculation layer for dashboards and exports; validation fixtures and provider reconciliation; corrections/backfills with provenance and restated-period labels.
6. **Operational records:** cases, incidents, action requests, approvals, feature checks, access reviews, data requests and recovery evidence. These must have owners and state transitions, not just dashboard counts.

Suggested new or consolidated collections: `admin_action_requests`, `admin_approvals`, `support_sessions` (only if implemented), `incidents`, `feature_registry`, `feature_check_results`, `integration_observations`, `job_runs`, `metric_definitions`, `metric_snapshots`, `reconciliation_runs`, `data_requests`, and durable `domain_events`/outbox. Reuse compatible existing collections; map schemas before introducing duplicates.

Useful API shapes, all proposed unless already provided: customer overview/timeline; effective-access explanation; action preview/execute/status; case triage; incident impact; feature verification; integration observation; metric definition/value; reconciliation queue; audit/access review. Update existing portal route locks and tests deliberately when adding endpoints—do not bypass them.

Provider events require verified signatures, durable processing, deduplication and reconciliation; a retry or out-of-order event must not undo a newer state or perform an action twice. This requirement is supported by [Stripe’s webhook documentation](https://docs.stripe.com/webhooks). Reuse each provider’s console for rare specialized actions, with scoped access and an audit link; build frequent cross-system workflows into the portal.

## 8. Gated delivery for a Founder building with AI

**Section review:** RV-08 in Section 12; apply at the gates listed there.

### What changes and what remains required

The Founder builds and operates the initial portal with AI assistance. Preserve the nine-area destination, metric contracts, account boundaries, safe-action requirements and acceptance criteria. Change the unit of delivery from a team workstream to a small, independently verifiable workflow. Build the first usable customer-support slice before completing every dashboard and specialized administrative screen.

The earlier 3–5, 6–8 and 9–12 week milestones, and the additional 2–4 week employee estimate, are **superseded**. They assumed two engineers and part-time QA. No reliable AI productivity multiplier or new calendar commitment can be inferred from that staffing model. The main planning constraint is the rate at which the Founder can clarify requirements, resolve integration issues, inspect evidence and accept working changes.

### Responsibilities

| Responsibility | Founder | AI assistance |
|---|---|---|
| Product scope and business rules | Decide expected behavior, priority, financial definitions and acceptable permissions | Inspect current sources, expose conflicts, draft choices and acceptance examples |
| Implementation | Direct one bounded task, provide appropriate access, understand the delivered behavior | Modify code, update schemas/interfaces, write focused tests, diagnose failures and document the result |
| Technical review | Resolve material findings and assess whether evidence is sufficient | Use a separate review session to inspect the diff, authorization, failure behavior, tests and stated limitations |
| Acceptance | Walk through the actual Founder/customer workflow and confirm the expected result | Run reproducible checks, prepare fixtures, capture sanitized evidence and explain discrepancies |
| Deployment and operations | Own environment/provider decisions, standing authorization, rollout, incident response and recovery | Prepare/run authorized checks and deployment steps, verify resulting state, draft runbooks and surface failures |

Codex can implement and Claude Code can review, or the roles can be reversed. This is a proposed working arrangement, not a claim that either product is always better at one role. A second AI session provides another technical review but is not an independent human approver and cannot satisfy a two-person financial, access or deletion policy. The sole-operator procedures in section 4 still apply.

### Gate rules and evidence states

Each gate is a reviewable unit with prerequisites, task scope, evidence, section checks and pass criteria. The Founder remains accountable. One AI session builds; a separate session challenges the result. A second AI is not an independent human approver.

Task-level dependencies control the order within a gate; numeric task IDs do not. In APG-03, complete ADM-016 before ADM-014 because case-state changes need the common controlled-action contract. APG-07 closes only after ADM-044 and ADM-045 are also accounted for; ADM-046 now explicitly depends on them. ADM-022 no longer requires later-stage billing reconciliation or the full revenue bridge.

| Gate state | Meaning | Permitted next step |
|---|---|---|
| NOT_STARTED | No implementation/evidence review has begun | Inspect prerequisites and prepare a bounded packet |
| IN_PROGRESS | Dependency-ready work is underway | Continue authorized implementation, tests and fixes |
| REVIEW_READY | Required deliverables and raw evidence are assembled | Separate reviewer evaluates applicable Section 12 checks |
| REWORK | A required check failed or material review finding remains | Repair affected work and retest; do not close gate |
| BLOCKED | A necessary decision, access, dependency or external condition is missing | Record blocker/owner and continue independent authorized work |
| PASSED | Required task criteria/checks pass for recorded build/scope, technical findings are resolved, and Founder acceptance is recorded | Begin gates whose prerequisites are now satisfied; release remains a separate decision |
| REOPENED | A prior pass has materially invalidated evidence | Identify affected checks/downstream scope and verify again |

Keep **test result**, **technical review**, **Founder acceptance**, **release authorization**, **deployment result**, and **post-deployment verification** in separate fields. A gate pass is not public-launch permission, proof of a deployed provider integration, or employee activation. An accepted design gate needs design evidence; it must not imply runtime tests were run.

No automatic pass through a deadline, silence, a polished UI, an AI success statement or a green non-regression badge. Unrun/stale required checks block passage. Cosmetic findings outside required acceptance may remain with an owner and follow-up; confidentiality, authorization, money, care-state integrity and required durable audit failures cannot be waived into a pass. There is no ambiguous “conditional pass.” If a smaller safe slice is accepted, record that slice and prevent excluded capabilities from being used; keep the larger gate/parent task open until its full requirements pass.

Routine fixes and dependency-ready work proceed under existing authorization. Do not request the same approved decision again or require a Founder click for every test or edit. At the gate checkpoint, present a concrete review packet and unresolved decisions only. Founder gate acceptance can use an explicit standing delegation within its stated bounds, but neither silence nor another AI's agreement supplies missing authority.

### Dependency map and canonical order

The numerical order below is a convenient default for one Founder. APG-04 follows APG-03 because incident-state changes must use the accepted common action contract (ADM-016); ADM-030 explicitly depends on it. Read-only monitoring research can proceed while APG-03 is underway, without enabling incident mutations. APG-05 and APG-06 may be developed independently after both APG-03 and APG-04 pass. Isolated investigation/implementation must not contend for the same files, schema, provider fixtures or staging tenant. An unmet gate does not block unrelated design or research; it does block dependent capability completion/use.

```mermaid
flowchart LR
  G0[APG-00 Baseline] --> G1[APG-01 Foundations]
  G1 --> G2[APG-02 Investigation]
  G2 --> G3[APG-03 Support]
  G3 --> G4[APG-04 Detection]
  G3 --> G5[APG-05 Intervention]
  G4 --> G5
  G3 --> G6[APG-06 Metrics]
  G4 --> G6
  G5 --> G7[APG-07 Founder operations]
  G6 --> G7
  G7 --> G8[APG-08 Employee controls]
  G8 --> G9[APG-09 Employee rollout]
```

| Gate | Focus | Tasks | Requires |
|---|---|---|---|
| APG-00 | Baseline, scope and decisions | ADM-001, ADM-006, ADM-007, ADM-010 | None |
| APG-01 | Secure and truthful foundations | ADM-002, ADM-003, ADM-004, ADM-005, ADM-008, ADM-009 | APG-00 |
| APG-02 | Read-only customer investigation | ADM-011, ADM-012, ADM-013, ADM-018, ADM-019 | APG-01 |
| APG-03 | Controlled support and first daily console | ADM-014, ADM-015, ADM-016, ADM-017, ADM-020, ADM-021, ADM-022 | APG-02 |
| APG-04 | Detection, monitoring and operational evidence | ADM-023, ADM-024, ADM-025, ADM-026, ADM-027, ADM-028, ADM-029, ADM-030 | APG-03 |
| APG-05 | Safe intervention and recovery | ADM-031, ADM-032, ADM-033 | APG-03, APG-04 |
| APG-06 | Business metric assurance | ADM-034, ADM-035, ADM-036, ADM-037, ADM-038 | APG-03, APG-04 |
| APG-07 | Complete Founder operations and section coverage | ADM-039, ADM-040, ADM-041, ADM-042, ADM-043, ADM-044, ADM-045, ADM-046 | APG-05, APG-06 |
| APG-08 | Employee access controls | ADM-047, ADM-048, ADM-049, ADM-050, ADM-051 | APG-07 |
| APG-09 | Employee rollout and handoff | ADM-052 | APG-08 |

The original phase column remains a coarse roadmap grouping. Gate prerequisites and task dependencies are the authoritative execution order. All 52 rows remain in scope; split large rows into bounded packets and close a parent only after every acceptance criterion is satisfied.

### Gate-by-gate build and review instructions

#### APG-00 — Baseline, scope and decisions

**Entry:** None; begin with the current approved scope. Confirm prerequisite gate evidence remains valid for the selected build/scope. Before starting each task, satisfy that task's dependencies, including any earlier work inside this gate. Required policy decisions for that work must be recorded.

**Tasks:** ADM-001, ADM-006, ADM-007, ADM-010.

**Build:** Pin source and environments; map entities and permissions; record acceptance fixtures, decision owners and the first bounded workflow.

**AI review guidance:** Compare actual repository/environment identities with the dated source register. Review the user/account/barn/practice/subscription distinctions. Check that unresolved policy choices are attached only to dependent tasks. Apply Section 12 checklists RV-01, RV-02, RV-04, RV-05, RV-07, RV-10, RV-11 and RV-08 to the affected scope.

**Founder walkthrough:** Walk the intended first support scenario and confirm its expected result, permitted scope, and unavailable capabilities.

**Required evidence:** Baseline manifest; route/role/entity matrix; task dependencies; fixture definitions; decision log with owner and needed-by gate.

**Pass only when:** Baseline is reproducible, the first slice is unambiguous, and all decisions required for the next work are resolved or that dependent capability remains disabled. Source findings are revalidated before repair. All assigned task criteria and applicable checks are satisfied; no required check is failed, not run or stale; the Founder acceptance is recorded.

**Stop/rework:** Wrong checkout or environment; undocumented customer-data use; conflicting entity/permission definitions; unresolved decision required by the selected packet.

**Reopen when:** Change to the base branch, environment, account model, approved scope or controlling decision.

#### APG-01 — Secure and truthful foundations

**Entry:** APG-00. Confirm prerequisite gate evidence remains valid for the selected build/scope. Before starting each task, satisfy that task's dependencies, including any earlier work inside this gate. Required policy decisions for that work must be recorded.

**Tasks:** ADM-002, ADM-003, ADM-004, ADM-005, ADM-008, ADM-009.

**Build:** Repair safe serialization, privileged MFA, ticket joins and audit durability; establish canonical initial revenue and missing/stale/unknown data behavior.

**AI review guidance:** Exercise direct API denials, secret sentinel fixtures, MFA challenge/recovery/revocation, a new ticket joined to its requester, audit-store failure, billing period/currency fixtures and failed monitoring queries. Apply Section 12 checklists RV-02, RV-B, RV-D, RV-H, RV-I, RV-04, RV-05, RV-07 and RV-08 to the affected scope.

**Founder walkthrough:** Sign in through the actual admin route; open a controlled account and its ticket; inspect an unavailable metric; confirm no access without the required role/MFA.

**Required evidence:** Focused regression results; redacted response/audit specimens; MFA/session result; independent billing expected-values table; unknown/stale UI and API examples.

**Pass only when:** Required secret/access/audit checks pass; requester linkage is correct; initial financial calculations agree; absent observations never appear as healthy zero. This is foundation proof, not approval of broad customer access. All assigned task criteria and applicable checks are satisfied; no required check is failed, not run or stale; the Founder acceptance is recorded.

**Stop/rework:** Secret exposure; unauthorized access; required audit missing; MFA bypass/broken recovery; unexplained money totals; monitoring failure displayed healthy.

**Reopen when:** Serializer, authentication/session policy, audit persistence, subscription schema or data-state logic changes.

#### APG-02 — Read-only customer investigation

**Entry:** APG-01. Confirm prerequisite gate evidence remains valid for the selected build/scope. Before starting each task, satisfy that task's dependencies, including any earlier work inside this gate. Required policy decisions for that work must be recorded.

**Tasks:** ADM-011, ADM-012, ADM-013, ADM-018, ADM-019.

**Build:** Unify account lookup, timeline, effective-access explanation and billing/entitlement exception visibility. Keep case/account/financial write controls unavailable in this slice.

**AI review guidance:** Use same-named users, multi-barn accounts, removed grants, archived/test accounts and known billing mismatches. Compare explanations with the product policy. Test pagination, direct API/export limits and mutation denial. Apply Section 12 checklists RV-B, RV-D, RV-H, RV-04, RV-07 and RV-08 to the affected scope.

**Founder walkthrough:** Find the intended customer, explain why access fails, locate the right ticket and identify a payment/access discrepancy without editing data.

**Required evidence:** Account fixture map; sanitized API/UI/policy comparisons; persisted read audits; incomplete-data examples; evidence that write controls and write APIs are denied for the released scope.

**Pass only when:** Founder can diagnose the scoped problem with correct and complete-enough context; truncation is visible; unauthorized reads and all out-of-slice writes are denied. Optional read-only release requires its separate release record. All assigned task criteria and applicable checks are satisfied; no required check is failed, not run or stale; the Founder acceptance is recorded.

**Stop/rework:** Wrong-account join; explanation contradicts enforcement; hidden truncation; unexpected financial/customer mutation; cross-account disclosure.

**Reopen when:** Account joins, grants, entitlement logic, timeline sources, read projections or scope enforcement changes.

#### APG-03 — Controlled support and first daily console

**Entry:** APG-02. Confirm prerequisite gate evidence remains valid for the selected build/scope. Before starting each task, satisfy that task's dependencies, including any earlier work inside this gate. Required policy decisions for that work must be recorded.

**Tasks:** ADM-014, ADM-015, ADM-016, ADM-017, ADM-020, ADM-021, ADM-022.

**Build:** Build the common action contract before case-state/recovery mutations; finish support reply/notes, bounded account recovery, overview and runbooks.

**AI review guidance:** Test wrong/stale targets, revoked permission between preview and execution, duplicate retry and uncertain timeout. Verify internal-note/reply separation, recipient identity, waiting/reopen states and source-backed overview cards. Apply Section 12 checklists RV-A, RV-B, RV-C, RV-I, RV-04, RV-09, RV-10 and RV-08 to the affected scope.

**Founder walkthrough:** Resolve one login/invitation/access-support scenario with a permitted recovery action, then inspect its durable history. Use controlled recipients and test accounts.

**Required evidence:** Action preview/version/idempotency proof; ticket and delivery timeline; focused overview reconciliation; operator walkthrough; runbook; scope-specific acceptance record.

**Pass only when:** Scoped support workflow works with bounded audited effects. Initial billing fixture checks pass; full entitlement reconciliation remains at APG-05 and full revenue bridge at APG-06. No complete scenarios 1–5 claim at this gate. All assigned task criteria and applicable checks are satisfied; no required check is failed, not run or stale; the Founder acceptance is recorded.

**Stop/rework:** Unintended recipient; internal note leaked; duplicate side effect; unauthorized/stale action succeeds; overview misstates coverage; recovery advertised without proof.

**Reopen when:** Support state machine, recipients, action policy, preview/version rules, recovery flow or overview source changes.

#### APG-04 — Detection, monitoring and operational evidence

**Entry:** APG-03. Confirm prerequisite gate evidence remains valid for the selected build/scope. Before starting each task, satisfy that task's dependencies, including any earlier work inside this gate. Required policy decisions for that work must be recorded.

**Tasks:** ADM-023, ADM-024, ADM-025, ADM-026, ADM-027, ADM-028, ADM-029, ADM-030.

**Build:** Add confirmed outcome events, feature registry, error/request correlation, observed provider/job/delivery/sync state, isolated journey tests and incident lifecycle.

**AI review guidance:** Inject a failed journey, dead job, stale heartbeat, expired provider authorization and monitoring-query failure. Verify deduplication, affected scope, delivery semantics, last device report and external fallback. Apply Section 12 checklists RV-E, RV-F, RV-G, RV-04, RV-05, RV-06, RV-07 and RV-08 to the affected scope.

**Founder walkthrough:** Follow a controlled failure from its customer symptom through correlated evidence into an assigned incident; verify the monitoring alert actually reaches the configured destination.

**Required evidence:** Event schemas and dedup tests; feature coverage ledger; injection/detection timestamps; received alert proof; provider mode and observations; last-contact indicators; fallback drill.

**Pass only when:** Critical signals expose failures and uncertainty correctly; cases/incidents have owners and evidence; synthetic actions are isolated. This proves detection, not yet the full operational-repair workflow. All assigned task criteria and applicable checks are satisfied; no required check is failed, not run or stale; the Founder acceptance is recorded.

**Stop/rework:** No observation shown healthy; provider acceptance reported delivered; local offline work claimed visible before contact; missing owner/fallback; fixtures affect real customer money or care.

**Reopen when:** Outcome schema, event delivery, provider contract, job schedule, incident rule, client sync or feature coverage changes.

#### APG-05 — Safe intervention and recovery

**Entry:** APG-03, APG-04. Confirm prerequisite gate evidence remains valid for the selected build/scope. Before starting each task, satisfy that task's dependencies, including any earlier work inside this gate. Required policy decisions for that work must be recorded.

**Tasks:** ADM-031, ADM-032, ADM-033.

**Build:** Expose eligible reconciliation/retry actions, release and flag controls, and a complete failure-to-recovery rehearsal.

**AI review guidance:** Repeat/reorder provider events; retry after a lost response; change authorization after preview; exercise mismatched state and partial failure. Verify exact release identity, raw baseline failures and rollback behavior. Apply Section 12 checklists RV-D, RV-E, RV-F, RV-G, RV-04, RV-06, RV-09, RV-10 and RV-08 to the affected scope.

**Founder walkthrough:** Repair a controlled paid-but-locked-out mismatch once; then detect, mitigate and verify a critical workflow failure with an attributable timeline.

**Required evidence:** Provider test references and local/effective-access before/after; idempotency results; incident timeline; exact integrated/deployed SHAs; permitted rollout scope; tested rollback/compensation.

**Pass only when:** Reconciliation and recovery produce the intended single effect; recovery is verified, not assumed. Raw failed/not-run checks remain visible. Financial/live-provider actions still require their appropriate release authorization. All assigned task criteria and applicable checks are satisfied; no required check is failed, not run or stale; the Founder acceptance is recorded.

**Stop/rework:** Duplicate charge/refund/grant/message; policy bypass; unverifiable terminal state; baseline CI portrayed as all-pass; untested destructive rollback.

**Reopen when:** Action semantics, provider processing, flags, deployment/migration logic, recovery procedure or critical journey behavior changes.

#### APG-06 — Business metric assurance

**Entry:** APG-03, APG-04. Confirm prerequisite gate evidence remains valid for the selected build/scope. Before starting each task, satisfy that task's dependencies, including any earlier work inside this gate. Required policy decisions for that work must be recorded.

**Tasks:** ADM-034, ADM-035, ADM-036, ADM-037, ADM-038.

**Build:** Complete versioned rollups, activation/retention/adoption, the MRR bridge, support clocks, cost coverage and metric-quality behavior.

**AI review guidance:** Independently calculate expected values for multiple billing periods/currencies, cancelled-account cohorts, immature windows, duplicate/late events, zero denominators and unavailable sources. Compare UI and underlying records. Apply Section 12 checklists RV-A, RV-C, RV-D, RV-05, RV-07, RV-10 and RV-08 to the affected scope.

**Founder walkthrough:** Explain each headline number and its change using its definition, contributing account cohort, source coverage and data-through time.

**Required evidence:** Versioned metric dictionary; independent expected-values fixtures; reconciliation differences and resolution; cohort/window tests; cost coverage; restatement/backfill evidence.

**Pass only when:** MRR bridge and in-scope metrics reconcile; denominators, exclusions, currencies and missingness are explicit. Unconnected cost/acquisition inputs remain not measured without fabricated estimates. All assigned task criteria and applicable checks are satisfied; no required check is failed, not run or stale; the Founder acceptance is recorded.

**Stop/rework:** Different numerator/denominator cohorts; mixed currencies; test/internal inflation; unknown values silently zero; unreconciled bridge; sensitive telemetry outside its permitted scope.

**Reopen when:** Metric definition, account mapping, billing policy, event inclusion, timezone/window, FX or source coverage changes.

#### APG-07 — Complete Founder operations and section coverage

**Entry:** APG-05, APG-06. Confirm prerequisite gate evidence remains valid for the selected build/scope. Before starting each task, satisfy that task's dependencies, including any earlier work inside this gate. Required policy decisions for that work must be recorded.

**Tasks:** ADM-039, ADM-040, ADM-041, ADM-042, ADM-043, ADM-044, ADM-045, ADM-046.

**Build:** Finish feature coverage, imports/integrity, sensitive requests, isolated restore, safe exports/digest, customer-success and acquisition-input disposition; perform full Founder acceptance.

**AI review guidance:** Review all nine section checklists for their implemented Founder scope. Exercise bad/duplicate import rows, incomplete repair, retention/hold conflict, restricted export and isolated restore. Account explicitly for ADM-044 and ADM-045. Apply Section 12 checklists RV-A, RV-B, RV-C, RV-D, RV-E, RV-F, RV-G, RV-H, RV-I, RV-04, RV-05, RV-06, RV-07, RV-09, RV-10, RV-11 and RV-08 to the affected scope.

**Founder walkthrough:** Complete a representative day of support, billing, monitoring and reporting; process a controlled sensitive request and review an actual isolated restore result.

**Required evidence:** Requirement-to-test/monitor ledger; import/export tests; restricted-case/audit proof; restore result; reporting and acquisition input-coverage disposition; final Founder scenario record.

**Pass only when:** Every assigned task meets its criterion, including 044/045; required controls and workflows pass. Approved not-measured displays can pass their stated behavior, but do not count as measured metrics or unavailable product features being built. All assigned task criteria and applicable checks are satisfied; no required check is failed, not run or stale; the Founder acceptance is recorded.

**Stop/rework:** Silent feature gaps; unsafe import/export; invalid restored relationships; bypassed identity/hold rules; full completion claimed from a narrower slice; unexplained open required task.

**Reopen when:** New affected feature, data migration, retention/export policy, recovery target, source schema or contradictory operational evidence.

#### APG-08 — Employee access controls

**Entry:** APG-07. Confirm prerequisite gate evidence remains valid for the selected build/scope. Before starting each task, satisfy that task's dependencies, including any earlier work inside this gate. Required policy decisions for that work must be recorded.

**Tasks:** ADM-047, ADM-048, ADM-049, ADM-050, ADM-051.

**Build:** Implement named/scoped employee provisioning, temporary sensitive access, approval controls, offboarding and narrow engineering/reporting capabilities.

**AI review guidance:** Exercise every role with direct API/export allow and deny cases; downgrade a live session; expire temporary access; revoke an employee; alter an approved request and attempt self-approval. Apply Section 12 checklists RV-H, RV-I, RV-04, RV-07, RV-10 and RV-08 to the affected scope.

**Founder walkthrough:** Using controlled staff fixtures, show support cannot issue unauthorized refunds, finance cannot view clinical notes, and an offboarded operator immediately loses privileged access.

**Required evidence:** Capability matrix; permission/revocation tests; approval binding/expiry results; attributable provisioning/offboarding audits; training/runbook draft.

**Pass only when:** Employee controls work in the verified environment. No actual employee is activated by a passing technical review; sole-operator exceptions remain explicit and AI is not a second human approver. All assigned task criteria and applicable checks are satisfied; no required check is failed, not run or stale; the Founder acceptance is recorded.

**Stop/rework:** Customer role can set platform access; stale session retains revoked privileges; unauthorized sensitive reads; requester self-approves a required dual approval; AI counted as employee approval.

**Reopen when:** New employee capability, role policy, session mechanism, approval threshold, scope or access provider changes.

#### APG-09 — Employee rollout and handoff

**Entry:** APG-08. Confirm prerequisite gate evidence remains valid for the selected build/scope. Before starting each task, satisfy that task's dependencies, including any earlier work inside this gate. Required policy decisions for that work must be recorded.

**Tasks:** ADM-052.

**Build:** Run role-specific acceptance, train the actual intended cohort, record scope, and activate only the authorized named employees.

**AI review guidance:** Match actual people and roles to the approved matrix and production configuration; verify readiness evidence, training, access activation and a controlled offboarding/revocation drill. Apply Section 12 checklists RV-H, RV-I, RV-04, RV-09, RV-10, RV-11 and RV-08 to the affected scope.

**Founder walkthrough:** A trained employee performs a permitted support task and is denied a prohibited one; Founder can revoke that employee and verify resulting denial.

**Required evidence:** Named authorized cohort held in restricted records; role UAT; training acknowledgement; exact build/configuration; authorization record; activation and offboarding verification.

**Pass only when:** Actual authorized rollout and verification are recorded for the named cohort. If hiring has not occurred, keep NOT_STARTED or BLOCKED at need; staging fixtures alone cannot close this gate. All assigned task criteria and applicable checks are satisfied; no required check is failed, not run or stale; the Founder acceptance is recorded.

**Stop/rework:** Unapproved person/scope; absent training or revocation proof; staging evidence represented as production activation; incomplete incident ownership.

**Reopen when:** New cohort/role, material scope expansion, offboarding failure or conflicting production observation.

### Release checkpoints are separate from gate closure

| Candidate release | Minimum gate evidence | Additional release record |
|---|---|---|
| Founder read-only slice | APG-00–02; RV-B/H/I for the actual scope | Exact enabled pages/APIs, denied writes, target environment/build, named Founder access, rollback, authorization and post-deployment read/denial checks |
| Founder support console | APG-03 | Exact recovery actions, recipients/providers and policy limits; observed support workflow; excluded operational/finance writes remain denied |
| Founder operational intervention | APG-05, including APG-04 | Intended provider mode, enabled actions/flags, idempotency/reconciliation proof, staffed escalation and recovery verification |
| Full planned Founder operations | APG-07, including APG-06 | Source/metric coverage, sensitive operations and recovery evidence, remaining explicit limitations and Founder scope acceptance |
| Employee rollout | APG-08; actual activation/UAT closes APG-09 | Restricted named cohort, approved roles, training, production identity, access activation and verified revocation |

For each release, record the exact integrated SHA and configuration, applicable current evidence, migration/rollback or compensation, existing authorization or required decision, observed deployment result and post-deployment verification. Sandbox evidence must remain labeled sandbox. Do not relabel evidence from an earlier SHA as a fresh run on the current SHA; reuse only with a recorded impact assessment, and rerun affected checks.

If a blocking defect appears after passage, mark the impacted gate REOPENED and restrict the affected capability. Trace changed contracts through the dependency graph; invalidate only relevant downstream evidence. Preserve historic passes and their original build/scope instead of overwriting them. Fix, retest and record a new acceptance. A passing APG gate never overrides the product's separate pilot/provider/public-launch authority.

### Working rhythm and coordination

1. Select a packet whose gate prerequisites and task dependencies are satisfied. Include its APG gate and RV review IDs, observable problem, evidence requirements and acceptance cases before implementation.
2. Have a builder inspect the exact current code and relevant instructions, identify affected files, then implement and run the appropriate checks. Source findings from this plan must be revalidated against the chosen build before repair.
3. Give a separate reviewer the requirements, baseline, diff and evidence. Ask it to look for incorrect behavior and missing proof, rather than simply endorsing the builder's summary. Review can be read-only while the builder is idle.
4. Resolve findings; rerun checks affected by fixes. For a user-facing workflow, inspect the actual screen and persisted outcome, including at least its important failure/denial path.
5. Integrate one completed change at a time. Recheck relevant behavior against the integrated head, record deployment status, and update the backlog evidence and handoff.

Start with one active implementation packet and one review/investigation lane. This limits integration and review backlog while learning the process. Additional independent work can run in isolated branches/worktrees with explicit file/schema ownership. Do not let two agents mutate the same checkout, shared files, migrations, test fixtures or staging tenant concurrently. Shared API/schema contracts are settled first; merges and migrations remain ordered.

One canonical repository plan/backlog and a short task handoff should carry the truth between Codex and Claude Code. Avoid maintaining contradictory instructions in separate chats. Any existing repository instructions still apply; this planning revision creates no new repository instructions and grants no production permissions.

Anthropic's [Claude Code best-practices guidance](https://code.claude.com/docs/en/best-practices) recommends providing concrete verification criteria, using separate writer/reviewer contexts and isolating parallel work. The workflow here adapts those practices to EquineSync's account, payment and care boundaries; it makes no measured speedup claim.

### Reusable AI build packet

Copy this structure into a task and fill it with actual evidence:

```text
Gate: APG-___ / review checklists RV-___
Task: ADM-___ / packet ___
Operator problem and expected visible result:
Repository, branch, baseline SHA and target environment:
Dependencies complete and evidence references:
Current source files and authoritative business rules:
In scope / explicitly outside this packet:
Acceptance cases: success, permission denial, failure/stale state,
                 and retry/concurrency where relevant:
Data changes, migration/backfill requirements and rollback/compensation:
Actions already authorized; actions requiring a Founder decision:

Builder deliverable:
- Code and focused tests appropriate to the risk.
- Exact commands/results; distinguish passed, failed and not run.
- Changed files, remaining defects and data/provider dependencies.
- Build/environment identity, screenshots or persisted-state evidence
  where useful, and whether anything was actually deployed.
- Short handoff with the next dependency-ready action.

Reviewer deliverable:
- Inspect the diff and evidence against the packet.
- Identify concrete behavior/security/data-integrity regressions.
- Identify tests that only mirror the code or omit important failures.
- Report unresolved issues; do not equate agreement with runtime proof.

Founder acceptance:
- Verify the demonstrated outcome and material limits.
- Record acceptance, required rework or an explicitly narrower release.
```

For a cosmetic change, verification can be a focused visual check. For authentication, access, billing, care state or destructive operations, use behavioral and integration tests that exercise policy, failure and persistence. Use provider test environments, controlled tenants and redacted evidence; do not paste customer secrets or full sensitive records into AI prompts.

### Scheduling from observed capacity

During the first 3–5 accepted packets, record Founder active time, elapsed time, AI execution/wait time, review/rework, provider/setup waits and the packet's risk/size. Include representative API, UI and verification work; a few easy label edits cannot size a billing integration.

Then size remaining packets by similarity and use:

**Calendar forecast = estimated remaining Founder build/review/acceptance hours ÷ weekly hours actually available for building + unavoidable dependency waits + an explicit stabilization allowance.**

Available building hours exclude time needed to run the business, answer support and maintain the deployed product. Report an optimistic-to-conservative range and its assumptions; revise it using accepted work. Do not divide 52 unequal backlog rows by a single task-completion rate, count code generation as acceptance, or treat multiple AI sessions as multiple full-time engineers.

Track model/tool spend, provider/staging costs, review backlog, rework and recurring operating load. Reserve capacity for dependency updates, alerts, backups/restore checks and regression repair. Lower paid staffing expenditure does not imply zero development cost or negligible Founder time.

### First five work sessions — orientation, not a deadline

| Session | Founder with AI | Concrete result |
|---|---|---|
| 1 | Confirm source/environment and select the first bounded repair | Pinned baseline, task packet, acceptance cases and dependency map |
| 2 | Implement and verify a small correctness repair | Reproduced defect, focused passing regression, reviewed diff and result |
| 3 | Continue the access/secret/MFA foundation in separate packets | Verified progress with remaining blockers explicit; no premature portal release |
| 4 | Walk one customer investigation using controlled fixtures | Clear account/ticket/access diagnosis and evidence of missing behavior |
| 5 | Review effort, rework and acceptance evidence | Updated packet sizes, capacity-based forecast and next milestone scope |

These sessions may span multiple days and do not promise five completed repairs. Founder priorities and observed failures determine the next packet. The first real implementation step is APG-00 / ADM-001, followed by its dependency-ready baseline tasks, then APG-01. The gate register governs advancement; five sessions do not imply a gate pass.

### Keep the implementation small enough to maintain

Reuse existing admin components, domain services, provider consoles, monitoring, helpdesk and accounting systems. Build the unified account view and frequent cross-system workflows first. Suggested collections in section 7 are candidates, not a mandate to create every collection or a separate platform for each function. Introduce queues, event infrastructure, generalized automation or configurable approval builders only when a concrete acceptance requirement needs them.

The backlog names the Founder as accountable on every row and includes AI roles, APG gate/prerequisites, section-review IDs, evidence/build/environment fields, the Founder checkpoint and packet-sizing instructions. Status remains Planned and verification remains Not run. Technical review, tests, deployment, provider verification and Founder acceptance continue to be distinct evidence states.

## 9. Acceptance scenarios

**Section review:** RV-09 in Section 12; apply at the gates listed there.

1. **Founder authentication:** valid MFA reaches the portal; missing/invalid MFA, expired session and revoked session fail safely; recovery is tested. Customer and Barn Admin accounts receive no platform data through direct URLs, API calls or exports.
2. **Safe customer investigation:** opening a case-linked account exposes required diagnostics, excludes all authentication secrets, records the reason/operator, and returns the same customer’s newly created ticket. Pagination and unavailable sources are visible.
3. **Access diagnosis:** a missing horse is correctly explained by membership/grant/entitlement state. A permitted correction uses the domain workflow and cannot grant unrelated-barn or clinical authority.
4. **Billing correctness:** monthly, six-month and annual subscriptions, discounts, trials, past-due, cancellation, refund, currency and test accounts produce expected fixture totals; the revenue bridge balances and both admin surfaces agree.
5. **Paid but locked out:** identify a known provider/local entitlement mismatch, reconcile once, verify customer access, and retain an audit trail without a second charge.
6. **Failure visibility:** simulate a dead job, failed monitoring query, expired provider authorization and absent heartbeat. None is reported healthy; each has a clear owner and usable evidence.
7. **Notification truth:** provider acceptance without delivery remains accepted/unknown; duplicate webhook processing does not send another notification; opt-out stays enforced.
8. **Care/offline truth:** preparing medication cannot create an administration record; changing a turnout plan cannot assert an actual move; replaying a queued change cannot duplicate completion; conflicts remain explicit.
9. **Incident operation:** inject a critical journey failure in staging, detect it, group customer impact, record mitigation, verify recovery, and produce a follow-up. The fallback channel works when the portal is unavailable.
10. **Release evidence:** a release with baseline failures is labeled accordingly; stale/missing native or provider proof remains visible even when non-regression CI passes.
11. **Sensitive requests:** verified export/delete or ownership-transfer cases honor scope, retention/hold decisions, redaction, approval policy and recovery requirements; no one can self-certify two-person approval.
12. **Employee readiness:** support cannot issue unauthorized refunds or read unrelated restricted content; finance cannot access clinical notes; an auditor cannot mutate; offboarded staff lose sessions and APIs; role changes are attributable.

Run scenarios against the exact build, environment, roles, account types and provider mode. Record expected/actual outcomes, sanitized proof, defects and retest. Founder acceptance is a separate recorded decision from test completion. No scenario above was run during this planning task. AI technical review may supplement these checks but does not replace execution evidence or the Founder's acceptance.

### Acceptance scenario-to-gate map

One scenario may have staged components. An early partial result is not a pass for the entire later-stage scenario.

| Scenario | Gate and tasks | Required stage boundary |
|---|---|---|
| 1. Founder authentication | APG-01 / ADM-003,006; employee role extension APG-08–09 | Actual privileged login/MFA and direct denial proof before investigation release |
| 2. Safe investigation | APG-01–02 / ADM-002,004,005,011,012 | Correct customer/ticket linkage, safe fields, durable read evidence and truthful completeness |
| 3. Access diagnosis | APG-02 / ADM-013; bounded recovery APG-03 / ADM-016,017 | Explain first; only tested domain recovery actions may mutate |
| 4. Billing correctness | Initial fixtures APG-01 / ADM-008; full bridge APG-06 / ADM-034,036; export parity APG-07 / ADM-043 | Do not require or claim full revenue reporting at the first support release |
| 5. Paid but locked out | Read-only mismatch APG-02 / ADM-018; safe correction APG-05 / ADM-031,033 | Reconciliation is not closed by a diagnostic view or ADM-022 |
| 6. Failure visibility | APG-04 / ADM-026–030; recovery APG-05 / ADM-033 | Verify received alerts and unknown states, then mitigation |
| 7. Notification truth | APG-03 / ADM-015 controlled replies; APG-04 / ADM-027,028 | Delivery, opt-out, duplicate and unknown behavior all retain correct meaning |
| 8. Care/offline truth | Critical representative cases APG-04 / ADM-028,029; broader coverage APG-07 / ADM-039 | Preparation/plan cannot fabricate actual care or moves; retry cannot duplicate completion |
| 9. Incident operation | Detection APG-04 / ADM-030; full rehearsal APG-05 / ADM-033 | Detection and assignment alone do not close recovery proof |
| 10. Release evidence | APG-05 / ADM-032,033; broaden APG-07 / ADM-039 | Exact build, raw failed/not-run tests, intended surface and rollback evidence |
| 11. Sensitive requests | APG-07 / ADM-041,042,043; independent employee approvals APG-08 / ADM-049 | Scope/identity/hold/rollback rules apply; sole-operator exceptions never claim two-person review |
| 12. Employee readiness | APG-08 / ADM-047–051; actual rollout APG-09 / ADM-052 | Fixture UAT is technical readiness; actual named activation is a separate recorded event |

## 10. Decisions to settle during implementation

**Section review:** RV-10 in Section 12; apply at the gates listed there.

The Founder-only initial audience and Founder-led AI-assisted build model are confirmed. Recommended defaults are recorded below so implementation can advance without a broad questionnaire.

| Decision | Recommended default | When needed |
|---|---|---|
| Product boundary | Extend V5 `/admin/portal`; preserve existing naming and domain policies | Start. |
| First support tools | Read-only diagnosis plus explicit, bounded recovery actions; no general database editor or unrestricted impersonation | Phase 1 design. |
| Staffing/escalation | Founder builds and operates with AI assistance; document actual support hours and provider/escalation contacts. An AI session is not guaranteed unattended incident coverage; no hired engineering backup is assumed. | Before operational alerts are relied upon. |
| Finance policy | One canonical subscription MRR definition; separate cash, fees and transaction volume; set action limits | Before finance write actions and trusted revenue publication. |
| Sensitive access | Ticket/purpose, minimum-necessary fields, controlled restricted-content reveal, audited reads/exports | Before expanding employee access; repair secret exposure immediately. |
| Critical sole-operator actions | Block by default until specific Founder procedure or second approver is established | Before implementing each critical action. |
| Analytics | First-party operational rollups; retain current external telemetry restrictions; approve named additions | Before new collection or production analytics. |
| Helpdesk and accounting | Reuse any current system of record; portal links/synchronizes rather than duplicating it | Phase 0 inventory. |
| Retention/recovery objectives | Document by data category and business need; validate backups by restore rehearsal | Before deletion, recovery or audited retention commitments. |
| Employee model | Existing roles plus narrow capabilities; invite/approve only when a person is hired | Phase 4. |

## 11. Source register

**Section review:** RV-11 in Section 12; apply at the gates listed there.

Source links are pinned to the reviewed commit. They identify code/documents, not live-system proof. Line references describe the relevant inspection locations at that commit.

| ID | Source | Relevant evidence |
|---|---|---|
| S1 | [EQUINESYNC_ADMIN.md](https://github.com/rianray2012-coder/EquineSync-V5/blob/65c11dce52cd09252d8fc6bee8ea3dc2d9cea755/docs/EQUINESYNC_ADMIN.md) | Existing employee-console purpose, role naming, Assist behavior, sampled feature insight and privacy boundaries. |
| S2 | [App.js](https://github.com/rianray2012-coder/EquineSync-V5/blob/65c11dce52cd09252d8fc6bee8ea3dc2d9cea755/frontend/src/App.js) | Lines 290–316: registered admin pages; Permissions remains a placeholder at 307. |
| S3 | [platform_assist.py](https://github.com/rianray2012-coder/EquineSync-V5/blob/65c11dce52cd09252d8fc6bee8ea3dc2d9cea755/backend/core/platform_assist.py) | Lines 59–108: roles, cap, scrubbing and audit; 143–180: full user read, ticket lookup and result. |
| S4 | [helpers.py](https://github.com/rianray2012-coder/EquineSync-V5/blob/65c11dce52cd09252d8fc6bee8ea3dc2d9cea755/backend/core/helpers.py) | Lines 42–60: shared secret-field set includes MFA pending secret, recovery hashes, trusted devices and session version. |
| S5 | [support.py](https://github.com/rianray2012-coder/EquineSync-V5/blob/65c11dce52cd09252d8fc6bee8ea3dc2d9cea755/backend/routes/support.py) | Lines 110–132: support intake stores `submitter_user_id` and initial case metadata. |
| S6 | [admin portal dashboard.py](https://github.com/rianray2012-coder/EquineSync-V5/blob/65c11dce52cd09252d8fc6bee8ea3dc2d9cea755/backend/routes/admin_portal/dashboard.py) | Lines 106–152: raw counts, fallback zero values, active-amount MRR and partial/generated metadata. |
| S7 | [admin_billing.py](https://github.com/rianray2012-coder/EquineSync-V5/blob/65c11dce52cd09252d8fc6bee8ea3dc2d9cea755/backend/routes/admin_billing.py) | Lines 87–124: monthly-equivalent calculation foundation to reconcile rather than blindly reuse as authoritative. |
| S8 | [integrations.py](https://github.com/rianray2012-coder/EquineSync-V5/blob/65c11dce52cd09252d8fc6bee8ea3dc2d9cea755/backend/routes/admin_portal/integrations.py) | Lines 95–169: configuration/event summaries and examples of configuration-derived healthy labels. |
| S9 | [auth.py](https://github.com/rianray2012-coder/EquineSync-V5/blob/65c11dce52cd09252d8fc6bee8ea3dc2d9cea755/backend/routes/auth.py), [AdminLogin.jsx](https://github.com/rianray2012-coder/EquineSync-V5/blob/65c11dce52cd09252d8fc6bee8ea3dc2d9cea755/frontend/src/pages/admin/AdminLogin.jsx), [AuthContext.jsx](https://github.com/rianray2012-coder/EquineSync-V5/blob/65c11dce52cd09252d8fc6bee8ea3dc2d9cea755/frontend/src/context/AuthContext.jsx) | AuthContext lines 45–75 expose the shared challenge flow; AdminLogin lines 41–55 lack its completion step. Shared MFA/session mechanisms should be reused with a privileged policy. |
| S10 | [analytics.js](https://github.com/rianray2012-coder/EquineSync-V5/blob/65c11dce52cd09252d8fc6bee8ea3dc2d9cea755/frontend/src/lib/analytics.js), [PostHog directive](https://github.com/rianray2012-coder/EquineSync-V5/blob/65c11dce52cd09252d8fc6bee8ea3dc2d9cea755/docs/founder_directives/FD-2026-10-02-42_POSTHOG.md) | Code gates and allowlists; documentary setup evidence and open verification boundaries. |
| S11 | [ci.yml](https://github.com/rianray2012-coder/EquineSync-V5/blob/65c11dce52cd09252d8fc6bee8ea3dc2d9cea755/.github/workflows/ci.yml) | Lines 172–206: backend test run and known-failure non-regression handling; live-test exclusions. |
| S12 | [audit.py](https://github.com/rianray2012-coder/EquineSync-V5/blob/65c11dce52cd09252d8fc6bee8ea3dc2d9cea755/backend/core/audit.py) | Lines 148–173: best-effort audit persistence and fail-open behavior. |
| S13 | [admin portal reports.py](https://github.com/rianray2012-coder/EquineSync-V5/blob/65c11dce52cd09252d8fc6bee8ea3dc2d9cea755/backend/routes/admin_portal/reports.py), [admin_billing.py](https://github.com/rianray2012-coder/EquineSync-V5/blob/65c11dce52cd09252d8fc6bee8ea3dc2d9cea755/backend/routes/admin_billing.py) | Reports lines 157–172 group by `tier`; billing line 231 uses `plan_tier_code`. |

Additional current V5 surfaces reviewed by the source-review team included admin users, facilities, billing, subscriptions, support, reports, audit logs, alerts, permissions/auth helpers, monitoring, job/readiness machinery, and relevant tests. This selected review establishes a planning baseline, not a complete security or production audit.

## 12. Review guidance for every section

Apply these checklists to each implemented slice at the gates shown. A partial slice review does not close an entire section or parent task. Review affected behavior rather than mechanically rerunning every unrelated check. RV-08 applies to every gate; the other crosscutting reviews apply when their contracts are touched. A non-applicable case needs a recorded reason and scope; missing evidence is not non-applicability.

### RV-01 — Section 1 — Scope and recommendation

**Gate coverage:** APG-00.

**Reviewer checks:** Restate the Founder problem, first read-only slice, later mutations and employee boundary. Compare every promised behavior to its task and gate; confirm no hire or AI-speed assumption is hidden in scope.

**Evidence to retain:** Scope/requirement map and a concrete Founder scenario. First release expectations match the gate sequence.

**Stop/reopen guidance:** Stop an unbounded or contradictory scope promise; reopen when approved scope or intended operator changes.

### RV-02 — Section 2 — Evidence and current state

**Gate coverage:** APG-00;APG-01;each affected gate.

**Reviewer checks:** Reconfirm source SHA, working changes, environment and provider mode before coding. Reproduce the relevant dated source finding; distinguish code presence, running behavior, tests and deployment.

**Evidence to retain:** Baseline manifest, current source references, reproduction steps/results, and unresolved evidence gaps.

**Stop/reopen guidance:** Stop if the proposed repair targets a different baseline or a historic claim is treated as current proof; reopen when baseline or observed behavior changes.

### RV-A — Section 3A — Overview

**Gate coverage:** APG-03;APG-06;APG-07.

**Reviewer checks:** Recalculate controlled cards; follow each into its contributing records; test empty data, true zero, zero denominator, partial/unavailable/stale source and equivalent comparison periods. Reject internal/test account inflation.

**Evidence to retain:** Independent expected values plus actual card/detail/export results, definition version, scope and data-through times.

**Stop/reopen guidance:** Stop missing data becoming zero/green or detail failing to explain a total; reopen for formula, population, source or time-window changes.

### RV-B — Section 3B — Customers

**Gate coverage:** APG-01;APG-02;APG-03;APG-07.

**Reviewer checks:** Use same-named users, multi-barn membership, removed grants and archived accounts. Confirm new requester tickets join correctly; secret sentinels never reach responses/logs. Exercise direct API/export denial, pagination and actual policy versus access explanation.

**Evidence to retain:** Fixture identity map; sanitized API/UI/policy results; persisted purpose-linked read audits; truncation and unavailable-source examples.

**Stop/reopen guidance:** Stop wrong-account records, exposed secrets, absent required audit or misleading access explanation; reopen on joins, grants, entitlement or projection changes.

### RV-C — Section 3C — Support and customer success

**Gate coverage:** APG-03;APG-06;APG-07.

**Reviewer checks:** Create a ticket through each supported intake path; verify recipient/thread and internal-note separation; reopen without losing history; test waiting states, business-hours clocks and incident links. Review risk signals against their account evidence.

**Evidence to retain:** Controlled recipient delivery, case timeline, support-clock fixtures and follow-up ownership with corrective risk reasons.

**Stop/reopen guidance:** Stop incorrect recipient, leaked note, silently lost ticket or false resolution; reopen on channels, state/clock rules or incident linkage changes.

### RV-D — Section 3D — Revenue, subscriptions and entitlements

**Gate coverage:** APG-01;APG-02;APG-05;APG-06;APG-07.

**Reviewer checks:** Exercise monthly/six-month/annual, discounts, trial, past-due, cancellation/refund, currency and test fixtures. Compare canonical totals. In APG-05 reconcile provider/local/access states and duplicate/reordered events without duplicate charge, refund or grant.

**Evidence to retain:** Independent financial fixtures; provider test references; persisted subscription and effective-access results; redacted action audit; bridge at APG-06.

**Stop/reopen guidance:** Stop unexplained differences, duplicate effects, blended currencies or customer volume labeled EquineSync revenue; reopen on billing policy/schema/provider processing changes.

### RV-E — Section 3E — Product health and incidents

**Gate coverage:** APG-04;APG-05;APG-07.

**Reviewer checks:** Inject journey failure, dead job, stale heartbeat, expired provider authorization and monitoring-query failure. Check actual alert receipt, grouping, affected scope, owner and recovery. Exercise the fallback when the portal is unavailable.

**Evidence to retain:** Timestamped injection/detection/mitigation/recovery record; received alert, dedup result and external-fallback proof.

**Stop/reopen guidance:** Stop absent observations reading healthy, unactionable alerts or portal-dependent-only incident response; reopen on monitoring, routing, provider or journey changes.

### RV-F — Section 3F — Features, releases and quality

**Gate coverage:** APG-04;APG-05;APG-07.

**Reviewer checks:** Sample released, pilot, disabled and proposed features. Keep lifecycle, configuration, tests and runtime separate. Inspect raw baseline CI failures and missing native/provider evidence. Preview flag cohorts and verify entitlement/authorization enforcement.

**Evidence to retain:** Coverage ledger, exact source/test/deployed identities, failed/not-run list, cohort preview and rollback proof.

**Stop/reopen guidance:** Stop page/flag/CI badges implying unsupported availability or flags bypassing policy; reopen on feature scope, release, flag semantics or changed test dependencies.

### RV-G — Section 3G — Integrations and data operations

**Gate coverage:** APG-04;APG-05;APG-06;APG-07.

**Reviewer checks:** Compare configuration to recent observed success; test quota/auth failure. Import invalid/duplicate/partial rows, retry and reconcile a bounded batch. Restore in isolation and validate relationships/documents. Test exported spreadsheet-formula fixtures.

**Evidence to retain:** Observation times/mode, import provenance and results, meaningful restore validation, inert export fixtures, usage/cost coverage.

**Stop/reopen guidance:** Stop duplicate/unbounded repair, corrupt restore, unsafe export or backup job treated as restore proof; reopen on source schema, import/recovery/provider contracts.

### RV-H — Section 3H — Trust, sensitive requests and audit

**Gate coverage:** APG-01;APG-07;APG-08;APG-09.

**Reviewer checks:** Test verified request, failed identity, retention/hold conflict, restricted case access and partial execution. Interrupt audit persistence. Verify minimum-necessary redaction, integrity and preservation of actual care/clinical authorship.

**Evidence to retain:** Redacted request/decision chain; hold and scope checks; durable read/action/export audit; failure-policy and recovery proof.

**Stop/reopen guidance:** Stop bypassed identity/hold, secrets in logs, fabricated care attestations, silently mutable required audit or fictitious second-person approval; reopen on policy/data/audit changes.

### RV-I — Section 3I — Administration and employee access

**Gate coverage:** APG-01;APG-03;APG-08;APG-09.

**Reviewer checks:** Test Founder MFA enrollment/challenge/recovery, expiry, step-up and revocation; deny customers through direct APIs. For employees test role-specific reads/actions/exports, temporary expiry, downgrade and offboarding against active sessions.

**Evidence to retain:** Route/action capability matrix; direct API/session tests; attributable provisioning and revocation records; actual employee rollout evidence only at APG-09.

**Stop/reopen guidance:** Stop browser-only protection, broad inherited access, surviving revoked privileges or early employee activation; reopen on roles, session behavior or access scope changes.

### RV-04 — Section 4 — Roles and action controls

**Gate coverage:** APG-00;APG-01;APG-03;APG-04;APG-05;APG-08;APG-09.

**Reviewer checks:** For each action inspect actor/scope/purpose, preview, version, execution-time authorization, idempotency, durable audit, partial state and compensation. Change permission after preview; race two requests; retry after uncertain timeout. Review sole-operator limits.

**Evidence to retain:** Action-policy matrix and before/after results for permitted, denied, concurrent, duplicate and interrupted operations.

**Stop/reopen guidance:** Stop any prohibited effect or missing required action evidence. Disable the affected critical action rather than block unrelated safe reads; reopen when any action contract changes.

### RV-05 — Section 5 — Business metrics

**Gate coverage:** APG-00;APG-01;APG-04;APG-06;APG-07.

**Reviewer checks:** Calculate expectations independently from code. Check entity deduplication, exclusions, cancelled-account retention denominator, immature cohorts, timezone boundaries, late/duplicate/corrected events, per-currency MRR and matching matured-attempt cohorts.

**Evidence to retain:** Versioned definition/fixture table, expected versus actual numerator/denominator, source reconciliation and restatement evidence.

**Stop/reopen guidance:** Stop denominator drift, silent event loss, unsupported completeness or unauthorized telemetry. Reopen changed definitions, mappings, exclusions, currency or windows.

### RV-06 — Section 6 — Feature verification

**Gate coverage:** APG-04;APG-05;APG-07.

**Reviewer checks:** Map every in-scope feature × supported platform × relevant role/entitlement × environment. Test care preparation versus administration, plan versus actual move, scoped delegation, revoked offline access and idempotent replay. Mark not-built/not-supported/not-run/stale explicitly.

**Evidence to retain:** Coverage ledger with expected/actual outcomes, exact build/environment and fixture references; product gaps linked to separate dependencies.

**Stop/reopen guidance:** Stop fabricated coverage or false care completion; reopen changed product workflows/platform support or evidence contradicted by a defect.

### RV-07 — Section 7 — Architecture and implementation

**Gate coverage:** APG-00;every affected build gate.

**Reviewer checks:** Review reuse of policy/domain commands, tenant filters in reads/caches/exports, server-only secrets, reliable write/event handling, interrupted/late/duplicate/out-of-order processing, migration/backfill/rollback and representative query load.

**Evidence to retain:** Relevant architecture/diff and migration review; isolation/event/persistence tests; representative performance evidence and recovery steps.

**Stop/reopen guidance:** Stop divergent copied policy, cross-account cached data, lost required events, unsafe migration or unbounded production scans; reopen changed schemas/contracts/storage/policies.

### RV-08 — Section 8 — AI delivery and gates

**Gate coverage:** Every gate.

**Reviewer checks:** Review the integrated head and raw evidence before the builder conclusion. Confirm gate/task dependencies, independent technical challenge, no conflicting writers and a clear handoff. Check existing Founder decisions before requesting another.

**Evidence to retain:** Packet, integrated diff, commands/results, reviewer findings/retests, updated task/gate status and distinct Founder decision/release records.

**Stop/reopen guidance:** Stop unsupported PASSED/complete claims, stale evidence or AI represented as independent human approval; reopen only the affected evidence and downstream dependency scope.

### RV-09 — Section 9 — Acceptance scenarios

**Gate coverage:** APG-01 through APG-09, per scenario map.

**Reviewer checks:** Use the scenario-to-gate map. Compare expected and observed UI/API/persisted behavior. Confirm required cases actually ran on the recorded build, role, tenant and provider mode; do not require later-stage reconciliation at the early support gate.

**Evidence to retain:** Scenario results with passing/failing/not-run/stale status, sanitized evidence, defect resolution and Founder walkthrough.

**Stop/reopen guidance:** Stop absent required scenarios or screenshots substituting for persistence/authorization proof; reopen affected cases when build/configuration invalidates them.

### RV-10 — Section 10 — Decisions and operating policy

**Gate coverage:** APG-00;each dependent gate.

**Reviewer checks:** Identify which recommended defaults already have authority and which need a decision. Resolve required financial limits, sensitive access, sole-operator actions, support coverage, retention/recovery and analytics scope before dependent use.

**Evidence to retain:** Decision ID, exact rule/scope, authority, date, dependent tasks and whether it permits staging, production or employee operation.

**Stop/reopen guidance:** Block only the decision-dependent work if authority is absent or conflicting; silence is not approval. Reopen when the governing policy or context changes.

### RV-11 — Section 11 — Source register and provenance

**Gate coverage:** APG-00;each affected review;APG-07;APG-09.

**Reviewer checks:** Follow relevant source pointers and confirm applicability to the chosen baseline. Preserve historical observations as dated evidence; inspect raw artifacts behind new claims; redact secrets in reusable evidence.

**Evidence to retain:** Source/requirement/test links, exact identities/timestamps and known limits; no fabricated provider/deployment links or sensitive copied payloads.

**Stop/reopen guidance:** Stop stale or wrong-source claims used as present proof, missing evidence identity or sensitive evidence exposure; reopen when a controlling source is superseded.

## 13. Copyable review and evidence templates

### Builder completion handoff

```text
Gate / task / packet / section review IDs:
In-scope capability; excluded or still-disabled capability:
Repository, baseline SHA, integrated SHA and environment:
Provider mode / app platform / relevant configuration version:
Prerequisite gate records and task dependencies:
Changed files and schema/migration impact:
Acceptance criterion -> check -> expected -> actual -> evidence reference:
Tests/checks passed, failed, not run or stale (include raw results):
Persisted state and audit proof; screenshots where useful:
Rollback/compensation; known findings; unresolved decisions:
What was deployed, if anything; post-deployment result:
Recommended next dependency-ready packet:
```

### Reviewer prompt for Codex or Claude Code

```text
Review APG-__ / ADM-___ / packet ___ against the current gated plan.
Use the referenced RV checklists for the implemented scope.
Read requirements, the actual integrated diff and raw evidence before
the builder's conclusion. Confirm the baseline/environment/provider mode.
Reproduce the highest-risk success, denial and failure/retry cases where
needed. Check persisted outcomes, not only UI messages or mock responses.

Return:
1. Requirement/check coverage: pass, fail, not run, stale or justified N/A.
2. Concrete findings: requirement and task ID, affected path/line or safe
   record/event reference, expected versus actual, impact and smallest retest.
3. Evidence gaps and any baseline/definition conflicts.
4. Recommendation: READY_FOR_FOUNDER_ACCEPTANCE, REWORK or BLOCKED.

Do not manufacture test results, mark the gate PASSED yourself without
recorded authority, count an AI as a second human approver, or interpret
technical readiness as authorization to deploy, send, charge or activate.
Review only by default; fixes go into a separately scoped builder packet
so simultaneous writers do not invalidate the reviewed diff.
```

### Evidence record — one entry per material check

```text
Evidence ID / gate / task / packet / RV checklist / acceptance scenario:
Capability and scope; actor role; tenant/account fixture reference:
Repository, integrated SHA, environment, platform and provider mode:
Definition/configuration version and check timestamp:
Exact command or reproducible steps:
Expected result:
Actual result:
Check status: PASS / FAIL / NOT_RUN / STALE / N/A_WITH_REASON
Redacted raw output / persisted-state / audit / screenshot references:
Reviewer findings and resolution/retest reference:
Limitations and which release scope this evidence supports:
```

Use non-sensitive fixture references. Keep credentials, tokens, personal contact/bank details and full clinical/minor/message content out of shareable evidence. A screenshot is sufficient for an appearance check, but not for authorization, financial reconciliation, durable audit, persistence or recovery.

### Gate closure record

```text
Gate and version of plan:
Proposed gate state:
Exact integrated build, environment and accepted capability scope:
Prerequisite gate records still valid:
All assigned tasks and required checks accounted for:
Evidence references and technical reviewer recommendation:
Resolved findings; non-blocking follow-ups with owner:
Founder acceptance: identity, explicit decision, date, scope/restrictions
  (or exact existing standing delegation and the result within its bounds):
Release authorization: separately recorded / not recorded:
Deployment result: not deployed / deployed SHA and environment:
Post-deployment verification: actual result or NOT_RUN:
Reopen triggers and downstream gates affected:
Next unlocked gate or packet:
```

The register starts with blank evidence/build fields and NOT_STARTED / NOT_RUN / NOT_REVIEWED / NOT_RECORDED states. This accurately records planning status. Filling the templates, generating a report, or reviewing the plan itself does not establish implementation completion.
