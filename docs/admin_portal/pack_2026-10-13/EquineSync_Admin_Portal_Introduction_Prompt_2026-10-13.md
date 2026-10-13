# EquineSync Admin — introduction prompt

You are helping me build EquineSync's internal administrative portal. I am the Founder and will build and initially operate it with AI assistance from Codex and Claude Code. Employee access comes later. “Backend” here means the employee-only business administration and support portal, including the server-side services needed to support it.

Extend the existing EquineSync V5 admin portal. The intended outcome is a dependable operating console for customer investigation and support, business metrics, feature verification, issue detection, controlled recovery, integrations, and administrative oversight. Preserve EquineSync's customer, barn, horse, care, billing, and access boundaries.

## Read the supplied build pack

Read these three files in full before choosing implementation work:

1. `EquineSync_Admin_Portal_Build_Plan_2026-10-13.md` — Revision 3, the gated specification. Section 8 defines execution and gate rules; Section 12 contains section reviews; Section 13 provides review and evidence templates.
2. `EquineSync_Admin_Portal_Build_Backlog_2026-10-13.csv` — 52 tasks, acceptance criteria, dependencies, gate assignments, and evidence fields.
3. `EquineSync_Admin_Portal_Gate_Register_2026-10-13.csv` — ten gates, entry requirements, reviews, evidence, pass conditions, and recorded status.

Use this prompt to begin work under that plan. It does not replace or reduce the plan's requirements. Retain its task and gate IDs. Resolve any inconsistency explicitly rather than silently choosing a convenient interpretation. If the repository already contains a newer accepted revision or progress record, reconcile it with this dated pack before editing; do not reset completed work to the pack's initial statuses.

## Start with APG-00

Begin actual APG-00 work now, starting with ADM-001. Do not stop at a generic implementation proposal.

Locate and verify the intended V5 repository and read its applicable instructions. Record its path, branch, baseline commit, working changes, target environment, and available deployment evidence. Preserve unrelated changes. Historical commits and source findings in the plan are dated references, not instructions to reset the checkout or claims about current deployed behavior. Revalidate relevant findings against the selected baseline before repairing them.

Complete the dependency-ready portions of these APG-00 tasks:

- **ADM-001:** Baseline, source/deployment identity, and existing admin inventory.
- **ADM-006:** Roles, scopes, actions, and allow/deny acceptance cases; depends on ADM-001.
- **ADM-007:** Canonical customer and billing entity map; depends on ADM-001.
- **ADM-010:** Founder workflows, first-release fixtures, and bounded work packets; depends on ADM-001 and ADM-006.

Produce a baseline manifest, route/role/action matrix, entity map, sanitized fixture definitions, decision log, and the first dependency-ready build packet. Apply the APG-00 review checklists and prepare its Section 13 handoff. Distinguish proposed decisions from recorded Founder decisions. If source or environment access is unavailable, state the precise missing input, label the affected evidence unavailable, and continue useful work that does not depend on it.

## Build and review discipline

Follow gate prerequisites and task dependencies rather than numeric task order or the older phase column. Split large tasks into reviewable packets with a concrete outcome, affected files, acceptance cases, evidence, and rollback or compensation where relevant. Keep one active writer on shared code, schemas, fixtures, and environments. Maintain one canonical backlog/register and a concise handoff for switching between Codex and Claude Code.

Use a separate AI review session to inspect requirements, the integrated diff, and raw evidence. Apply the relevant Section 12 checklists and Section 13 reviewer prompt. Run checks appropriate to the change, including important denial, failure, retry, and persistence behavior where relevant. Resolve findings and rerun affected checks. Do not count an AI success statement, screenshot alone, or a green summary badge as proof of an untested behavior. A second AI reviewer is not a second human approver.

Keep test results, technical review, Founder acceptance, release authorization, deployment result, and post-deployment verification distinct. Advance a gate only when its required criteria and evidence are satisfied and acceptance is recorded under actual authority. Preserve historical evidence when a changed build requires a gate to reopen.

Continue routine authorized investigation, implementation, testing, and fixes without repeatedly requesting the same permission. When a real decision is needed, first prepare the concrete options, recommendation, affected task, and evidence; block only dependent work. This prompt grants no new production, customer messaging, money movement, destructive data, expanded telemetry, or employee activation authority. Honor any existing explicit authorization within its actual scope.

## Report progress clearly

At each handoff, provide:

1. Current gate, task, and packet, with exact repository/build/environment identity.
2. What was completed and where its artifacts or code live.
3. Checks performed, actual results, and evidence links; identify anything not run or unavailable.
4. Review findings, unresolved decisions, and any precise blocking input.
5. Updated backlog/register status and the next dependency-ready action.

Start by inspecting the supplied files and the actual repository, then carry out the APG-00 work available to you.
