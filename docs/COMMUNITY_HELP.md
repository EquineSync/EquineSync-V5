# Community Help

Founder decisions, 4–5 September 2026 (audience and shape) and 8 September 2026 (routine-husbandry scope, the alert policy, staged automation). This document describes what is built; the tests in `backend/tests/test_community_help.py` are the evidence.

## What it is

An opt-in mode that lets riders, participants (rider accounts), horse owners, and guardians help with **routine husbandry** across every horse their program covers, not only their own. Nothing a member reports counts until a trainer, barn manager, or barn admin approves it.

| Layer | Where |
| --- | --- |
| Policy, scope resolution, reports, alerts, escalation | `backend/core/community_help.py` |
| Routes (`/api/community-help/*`) | `backend/routes/community_help.py`, registered behind `PRODUCT_FACILITY_DEPS` in `backend/server.py` |
| Escalation loop | `backend/core/lifespan.py`, `DISABLE_COMMUNITY_HELP_ESCALATION` |
| UI | `frontend/src/pages/CommunityHelp.jsx` at `/community-help`, in the rider, owner, guardian, trainer, manager, and facility-admin navigation |

## Switches

Three switches, and every one of them must be on before a member sees anything:

1. **Facility-wide** — `PUT /community-help/settings/facility` (`barn:manage`: barn admin, barn manager). Every opted-in member at the facility sees every eligible task.
2. **Trainer roster** — `PUT /community-help/settings/trainer` (the trainer, for their own roster only). A roster is the horses the trainer is assigned to plus the horses on the trainer's lessons and training rows, the same resolution the trainer operating center uses. A member is covered by a roster when one of their horses (owned, ridden directly or through their rider record, or ridden by a minor they are guardian of) is on it, and then sees only that roster's tasks.
3. **Member opt-in** — `PUT /community-help/membership` (rider, horse owner, guardian only).

Every change is appended to the settings row's own history and to the audit trail (`community_help.settings.facility_changed`, `community_help.settings.trainer_changed`, `community_help.member.opted_in` / `opted_out`).

## Routine husbandry only

`core.community_help.is_community_help_eligible` is the single rule:

- task categories `feed`, `turnout_out`, `turnout_in`, `stall_clean` are eligible;
- a `custom` task is eligible only when its payload carries `routine_care_type` in `water_refill`, `hay_net_refill`, `blanketing`, `mucking`, `turnout_placement`, `turnout_return`;
- `medication`, `vet`, `farrier`, `rehab` are never eligible, whatever the payload says;
- a task with `community_help_excluded: true` is never eligible.

A member who tries to report an ineligible task gets a 403 and an audited denial.

## Reports: pending community review

`POST /community-help/tasks/{task_id}/report` (opted-in member, task in scope, task eligible and not closed, `client_report_id` for idempotency).

- Writes a `community_help_reports` row with status `pending_community_review` and stamps the task with `community_review_state: "pending"` and `community_report_id`.
- **Does not** write a task completion, a task event, evidence, or any care record. The task's status is unchanged.
- Notifies the barn admins and managers and the assigned trainer of any linked horse (inbox queue, `community_help.report_submitted`).
- One pending report per task; a second member gets 409 `community_review_pending`.

Review (`GET /community-help/review-queue`, trainer / barn manager / barn admin):

- **Approve** (`POST /community-help/reports/{id}/approve`) runs the ordinary `TaskEngine.complete_task` **as the reviewer**, with `client_completion_id = community-help:<report id>`, `completed_at` = the member's reported time, the member's outcome and notes, and a `payload_actual.community_help` block naming who reported and who approved. This is the only place community help writes to the task record. If staff had already completed the task, the engine keeps the staff completion and the report records `superseded_by_staff_completion`.
- **Reject** (`POST /community-help/reports/{id}/reject`, note required) clears the task's pending state; nothing was written, so the task is simply back on the board. The member reads the note in their own list of reports, also while an appeal of it waits. An approval's note is not shown to them there.

The member is notified either way.

## Alerts

`POST /community-help/alerts` (opted-in member, horse in scope): `kind` is `injury`, `issue`, or `work_order`, plus a message.

- Routed to the **horse's assigned trainer** when the horse has one who exists as a trainer in the barn; otherwise to **every barn admin and barn manager** (`route` = `trainer` or `barn_admin`).
- Lands in the recipients' notification queue (`community_help.alert`) and in the review queue.
- **Requires acknowledgement**: `POST /community-help/alerts/{id}/acknowledge` by a recipient, or by any barn admin/manager. The member is told.
- **Escalates after 24 hours unacknowledged** to the barn admin and manager: `run_community_help_escalation_tick` adds them as recipients, notifies them (`community_help.alert_escalated`), and audits it. Exactly once per alert; acknowledged alerts never escalate.
- An alert **never** creates a medication, health, incident, or care record. `core.community_help.WRITE_COLLECTIONS` lists everything community help may write, and a test asserts the forbidden collections are never touched.

## Staged automation

Per `docs/V5_PRODUCTION_CUTOVER_PLAN.md` §4.5 the 24-hour escalation is externally visible automation. The tick is one shared function with two callers:

- **manual**: `POST /community-help/escalations/run` (`barn:manage`), scoped to the caller's barn — the launch-window mode;
- **automatic**: `_community_help_escalation_loop` in `core/lifespan.py`, every `COMMUNITY_HELP_ESCALATION_INTERVAL_SECONDS` (default 900), disabled by `DISABLE_COMMUNITY_HELP_ESCALATION=true`. Set it explicitly on production at cutover; `render.yaml` sets it on the Gate D service.

`GET /community-help/settings` reports `policy.escalation_automation_enabled` so the UI can say which mode is in force.

## Audit actions

`community_help.settings.facility_changed`, `community_help.settings.trainer_changed`, `community_help.member.opted_in`, `community_help.member.opted_out`, `community_help.report.submitted`, `community_help.report.approved`, `community_help.report.rejected`, `community_help.alert.created`, `community_help.alert.acknowledged`, `community_help.alert.escalated`, `community_help.escalation.manual_run`, and `community_help.denied` for every refused action.

## Not built, by decision

- Medication administration, health observations, and incident logging stay outside community help entirely (8 Sep). An alert is the only path for an observed injury, and it is an escalation to staff, not a record.
- No SMS or push for community-help notifications: they ride the in-app inbox only, consistent with the staged-automation table.
