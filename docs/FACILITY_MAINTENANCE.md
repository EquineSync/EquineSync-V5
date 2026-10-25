# Facility maintenance (FF-20)

Off unless the API service sets `FACILITY_FEATURES=maintenance` (`backend/core/facility_features.py`).
With the switch off, every route except `GET /api/facility-maintenance/capabilities` answers 404 and
`/maintenance` in the app is the Equipment page, as before.

## Owner

`backend/core/facility_maintenance.py` is the one writer of maintenance records:

| Collection | Holds |
|---|---|
| `facility_maintenance_issues` | One reported problem: the report (never edited), routing, assignee, state, questions, notes, resolution and its amendments, disposition, out-of-service restriction and its verification, incident link, notices, history. |
| `facility_maintenance_teams` | Named maintenance teams and their current staff members. |
| `facility_maintenance_responsibilities` | Which team answers for an equipment item, a stall, or everything else (`*`). |
| `facility_maintenance_visits` | A planned work visit grouping open issues, with time, materials and access plan. |

The dormant FAC-I1/B1/S1/B2 modules from #496 and #502 (`core/facility_issues.py`, `facility_issue_store.py`,
`recovery_facility_issues.py`, `facility_report_sources.py`, `facility_issue_bindings.py`) are not registered
and are not the canonical owner. Nothing imports them.

## Who does what

| Capability | Roles (from `core/permissions.py`) | May |
|---|---|---|
| `operations:read` | staff, management, horse owners, parents | Report a problem; see and answer questions on their own reports. |
| `operations:write` | management, trainers, grooms | Work the list: assign, start, awaiting parts, resume, ask, note, resolve, amend, reject or mark duplicate, reopen, link an incident, plan and finish visits, retry notices. |
| `barn:manage` | admin, barn owner, barn manager | Teams and routing; mark a target out of service; verify it is safe to use again. |

A reporter never sees internal notes, the assignee, the incident link, history or anyone else's reports.
A missing record and a record the reader may not see get the same 404.

## Rules the code keeps

- Routed to a team is not assigned. With no team for the target and no barn default the issue stays
  visibly *Unassigned* (`setup_needed`).
- reported -> assigned or in progress; in progress <-> awaiting parts; any open state -> resolved (work performed,
  who, when, resolution) or closed as rejected / duplicate (reason; the report is kept). Reopen needs a reason and
  keeps the earlier resolution in history.
- Resolving a repair does not return a restricted target to service. Only `verify_return_to_service`, by management,
  on a resolved issue, with evidence, does.
- A hazard flag is the reporter's fact. Staff link an incident they recorded on the Incidents page, where they choose
  its severity.
- Information requests, resolution and closure each create one in-app notice for the reporter, only while the
  reporter is a current member of the barn with access. A notice that is not sent or fails says so and can be retried;
  retrying never repeats the work.
- Finishing a visit resolves none of its issues and grants nobody access; the answer lists what is still open.
- Every change names the version it read and a request id. A stale version gets 409 with the current record; the same
  request id with the same body returns the recorded result.

## Not built

Photo attachments, inspections, contractor access, capital budgets and email notices. `capabilities` lists them and
the page shows them. There is no SMS path and none is planned for routine maintenance.
