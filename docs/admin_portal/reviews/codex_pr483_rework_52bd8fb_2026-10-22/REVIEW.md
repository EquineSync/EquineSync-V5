# PR #483 — Codex review at `52bd8fb`

**REWORK — four P2 findings in the permission-policy records.**

22 October 2026 (America/Chicago). Technical review only. Keep auto-merge off; the P01-E2 entry requirement is not yet satisfied. These findings request records corrections, not runtime edits in this PR or new Founder decisions. A new decision is needed only if the builder seeks an exception to the already accepted policy.

| Identity | Value |
|---|---|
| PR | https://github.com/rianray2012-coder/EquineSync-V5/pull/483 |
| Submitted/reviewed head | `52bd8fb7e73691cffb3a1ff9e8a3aafb8863ce9d` |
| Reviewed tree | `cd290608f6128dd764e300ba1600535f21aeec97` |
| Submitted base | `4ff7e47f6228b38b480a7821156a3b482a0f481d` |
| Published head at final snapshot | `20694cc666d688a18b74f831e23b05bcd94884c3` |
| Current main | `a281c35b71ba2ad94a43d4071a6b96aeb3bd40d3` |

The published head moved during review. It is a clean merge of the submitted head and current main; its tree `008ee7f427fb71d14f578661842491d08601d4ff` equals the independently computed merge tree. All `docs/admin_portal/` files are byte-identical between `52bd8fb` and `20694cc`; main's four changed files do not overlap this PR. Therefore the findings below apply unchanged to the published records. This is not a full integration approval of the new head.

## R-483-01 — P2: apply D-04 to financial repair, not only money movement

**Locations:** `APG-01_PERMISSION_MATRIX_D02_D05.csv:70,72`; companion Markdown rule 6 at line 31 and F-PM-3 at line 57.

Both billing resync rows retain SA/PA/BA execution, mark D-04 `n/a`, and require no change beyond server enforcement. The rationale addresses D-02's refund/credit/void prohibition but omits D-04's broader rule: only the named Founder super-admin may execute financial writes initially; every other role has zero execution authority until a recorded delegation.

These repairs read Stripe but write local financial state. `backend/routes/admin_billing_actions.py:815–836,865–882` calls the resync handlers; the payment handler updates amounts/status at `subscriptions_webhook_handlers.py:1243–1269`, and subscription resync invokes the subscription-update writer at lines 1273–1294. No new provider charge does not mean no financial write. The separately approved D-08b trainer-repair policy reinforces that distinction.

**Repair:** distinguish future capability eligibility from current execution authority. Record Founder-only initial execution and zero for all other actors for these financial repairs; carry the denial into P01-H's change list, retaining binding, reason and reconciliation requirements. F-PM-3 may leave the enforcement mechanism to implementation, but cannot permit an execution window while waiting for later ADM-031/APG-05 monetary controls. Denial must remain effective until the applicable delegated controls exist. Ordinary annotation-only billing notes are not asserted as an additional finding here.

## R-483-02 — P2: do not invent a legal-hold creation exception

**Location:** `APG-01_PERMISSION_MATRIX_D02_D05.csv:67`, `POST /api/admin/retention/legal-holds`.

The row keeps SA/PA/SUP, says no D-05 procedure, and justifies this by saying placement is protective whereas lifting is critical. The accepted D-02 requires critical operations to be SA-only under D-05. This route is explicitly critical in both the P01-E action inventory and D-03 step-up inventory. No accepted exception for legal-hold creation was found. The APG-00 proposal predates D-02; D-08b's guardian protective-create policy neither covers legal holds nor grants broader platform roles.

**Repair:** reconcile legal-hold creation under the critical SA/D-05 policy and update the counted P01-H changes. If the intended domain classification remains disputed, mark it explicitly unresolved and blocked pending an approved exception rather than presenting the builder's protective rationale as a resolved permission rule. Audit classification alone does not grant authority; the issue is the unsupported departure from the accepted critical-action policy.

## R-483-03 — P2: reconcile the outside-router rows to the accepted D-08b policy

**Locations:** CSV lines 95–96 and 129–131; Markdown rule 10 and closing policy-status paragraph.

Provider invoice automation and trainer purchase resync have a generic domain-gate target, D-04/D-05 `n/a`, and `p01h_change_from_current = none here (owning packet)`. But D-08b already requires Founder-only initial execution for both, and a named D-05 batch procedure for invoice automation. Their existing packets explicitly require P01-H enforcement first (`PACKET_P01-E3_ADM-005-outside.md:23–36`; E5 lines 23–35). Marking no P01-H work leaves a prerequisite without an implementation owner.

Guardian creation also retains the superseded `SEPARATE_DOMAIN_REVIEW` recommendation and an unfinished creation sentence from the 18 October appendix. The 19 October D-08b record already settles the atomic protective-create contract, central-delivery exception, uncertainty handling and stricter withdrawal prerequisite. Implementation and evidence remain pending; the policy does not.

**Repair:** reconcile all five rows to D-08b and the E3–E6 packets. Preserve received historical notes as historical, but make the operative targets and dependency split explicit: E3/E5 platform denials and required procedure belong to P01-H before their later audit work; E4/E6 retain facility-manager/active-guardian authority without platform override. Describe the approved guardian failure policy accurately and keep implementation pending. Do not apply the manual operator rules automatically to schedulers or customer workflows.

## R-483-04 — P2: inventory absence is not absence of privilege

**Locations:** CSV lines 49–55 and 57–60; also the E3/E5 rows 95–96.

Eleven legacy billing/review routes are labelled `not a privileged route (outside the audit inventory)`. They are platform-protected: `admin_billing.py:199–209` applies the platform read gate, grant-facility-access at lines 483–491 requires platform authority plus step-up, and review-queue reads/actions require platform roles at `admin_review.py:45–60,68–102`. Three of these rows change access. Their absence from the wired P01-E inventory is an audit-coverage gap, not a customer-domain exemption. The E3/E5 handlers are also privileged, despite having separate packet ownership.

**Repair:** separate privilege/domain authority from audit-inventory membership. Mark the genuinely unclassified platform routes as not covered by current P01-E wiring, with an explicit follow-up owner and classification prerequisite; expand the findings inventory beyond the three notification paths. An explicit unresolved record is sufficient here—do not invent a new approved class or silently widen P01-E2. Preserve E3/E5's existing packet ownership and accepted policy. This makes the coverage gap visible before later work relies on the matrix for completion.

## Nonblocking notes to carry with the corrections

- **N-483-01:** Role-change descriptions mishandle parentheses. CSV49 says add SA/AUD although both are already in its current set; CSV56 likewise says add SA/BA. Normalize explicit role sets and recompute affected descriptions/counts. Distinguish adapter admission from effective execution: the four user-action aliases already call the canonical preflight, so SUP's adapter membership is not evidence of an existing execution bypass.
- **N-483-02:** Markdown line 61 calls D-09 coverage unresolved. D-09 is resolved in the current decision log; remove that stale policy gap. The separate guardian policy-status correction is covered by R-483-03. Implementation/operational readiness must still remain distinct from policy acceptance.

## Verified evidence and limits

| Check | Result |
|---|---|
| Matrix structure | 136 unique method/path rows, 16 columns, plain LF/no BOM |
| Claimed set coverage | All 100 APG-00 rows; all 77 D-08a rows, with exact classes and verbatim permission notes; all 112 `ALL_CLASSIFIED` routes; all 41 ordinary step-up routes plus both apply-only routes |
| Source inventory labels | Existing P01-E class labels and D-03 step-up labels agree with source sets; this does not validate the policy interpretations above |
| Stored #482 approval pack | 11/11 checksums; all 12 members byte-identical to resident originals |
| Records scope | Five maintained files plus the stored pack; no runtime, decision-log or gate-register change |
| Backlog/gates | 54 tasks/27 columns; 10 gates/26 columns; complete membership and BOM/CRLF preserved; only ADM-005/ADM-006 status cells changed |
| Isolated documentation guards | **6 passed, 1 deselected**; subprocess CLI case excluded; no network/process attempts; shared conftest/lifespan excluded |
| Authored whitespace | Clean with CRLF allowance, review archives excluded |
| CI | Submitted `52bd8fb`: six listed checks successful. Final snapshot for new `20694cc`: collection and two Vercel entries successful; backend gate, frontend tests and build still running. Auto-merge off |

The source and approved records were inspected without starting the application, contacting database/provider services, or changing the builder's files. The attached static inventory checker imports no application module. No staging, production or live-user verification was performed. This is a bounded matrix review, not an assertion that every current platform endpoint has been globally inventoried; the verdict-only push-proof branch, for example, is outside the stated step-up coverage claim.

Return a corrected exact head with the matrix, explanatory rules, P01-H change list and affected status records kept consistent. Include invariant checks for the corrected policy examples and inventories. Keep the accepted decisions and received evidence unchanged. P01-E2 starts only after the corrected entry requirement receives technical review; neither this review nor green CI closes ADM-005 or APG-01.
