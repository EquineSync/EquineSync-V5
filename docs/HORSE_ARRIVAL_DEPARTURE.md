# Horse arrival and departure (FF-12)

Code: `backend/core/horse_stays.py`, `backend/routes/horse_stays.py`. Switch: `HLC_FEATURES` must name `arrivals` (comma list, unset by default). Staging runs with `APP_ENV=production`, so the switch is set per Render service, not derived from `APP_ENV`.

## Model

One **case** per arrival of a horse at a barn, and one per departure from it. A case holds one list of checklist items. Every item exists once, with a responsible role and the set of roles that see it. Four roles hold projections of the same items:

| Role | Who, for this horse at this barn |
|---|---|
| owner | anyone `is_owner_of` the horse, at any barn |
| management | admin, barn owner or barn manager whose active barn is the case's barn |
| care_staff | groom or working student at that barn |
| trainer | the horse's assigned trainer at that barn |

A person with two roles (for example a barn owner who also owns the horse) sees each item once. `role_views` in the response lists what each of their roles would see on its own.

Stages: `pre_arrival`, `arrival`, `days_1_5` (arrival case); `last_week`, `departure_day`, `after_departure` (departure case). Four roles across six stages give the 24 projections. Each role has at least one item in every stage.

### Arrival items and roles

| Item | Stage | Responsible | Seen by |
|---|---|---|---|
| identity | pre_arrival | management | all four |
| contacts | pre_arrival | owner | owner, management, care staff |
| health_documents | pre_arrival | owner | owner, management, care staff |
| care_instructions | pre_arrival | owner | all four |
| planned_space | pre_arrival | management | all four |
| belongings | pre_arrival | owner | owner, management, care staff |
| agreement | pre_arrival | management | owner, management |
| billing | pre_arrival | management | owner, management |
| isolation | arrival | management | all four |
| day_1 … day_5 | days_1_5 | care staff | all four |

Management may update any item it sees. Other roles update only items they are responsible for. Statuses are `open`, `done`, `needs_info` and `not_applicable` (reason required). Day reviews also allow `skipped` (reason required).

### Rules that carry the requirements

- **Readiness is only readiness (R002).** The readiness summary counts settled pre-arrival items and says it is not arrival, care acceptance, occupancy or payment. Nothing here touches stalls, care plans or invoices.
- **Arrival is a fact (R003).** It records the actual time (with time zone, not in the future), location, receiver (the recorder or a named staff member at the barn), observations and belongings, whatever readiness says. It keeps the list of pre-arrival items still open at that moment. The trainer sees time, place and receiver, not observations. It certifies nothing about health. It is separate from a FD-49 facility move: a case opened for an incoming move keeps the move id, but completing the move does not record the arrival and recording the arrival does not complete the move.
- **Days 1 to 5 (R004).** Suggested dates are the barn-local date of the actual arrival plus 0 to 4 days (barn time zone, default America/New_York). Each date can be moved, but not before the arrival date. A review can be marked done only on or after its date. Days passing complete nothing: an open review whose date has passed is flagged `date_passed_unrecorded`, and one after the planned departure date is flagged `after_planned_departure`. Either can be skipped or marked not applicable with a reason.
- **No overwrites (R010).** Each change carries a `request_id`; repeating it returns the recorded result. An item change names the item's `rev`, and a case change names the case `version`. A stale value is refused with 409 and the item's current state. Earlier values of an item are kept in its history.
- **Closing (R007 groundwork).** Management closes an arrival once it has happened, or cancels one that did not, with a reason. Items still open are listed in `left_open` and stay open. Closing completes nothing.

## Departures (R005 to R007)

A departure is planned by barn management or the owner, from the barn the horse is at. It has a **type**:

| Type | Last week | Departure day | After |
|---|---|---|---|
| `physical_departure` | records, belongings, care handoff, training handoff, access review, financial follow-up | confirmed with owner; space released, cleaned, ready | follow-up review |
| `temporary_absence` (show, clinic, hospital) | records, belongings, care handoff | confirmed with owner (the space is held) | follow-up review |
| `service_ending` (the horse stays; a service ends) | records, training handoff, access review, financial follow-up | confirmed with owner | follow-up review |

- **The last week is a plan (R005).** The planned date moves freely. The type changes only before anyone has worked on the checklist. A notice or terms reference points at what already exists; nothing new is created. Until the departure is recorded, the case says current care continues at this barn. Nothing about care, feeding or turnout is changed by planning. A departure case opened while a facility move from this barn is open keeps the move id, and can reference an ownership transfer. Neither completes the other.
- **Departure day (R006).** Management or care staff record the departure as a fact: time, place, who took the horse, belongings sent, and whether records were handed over (yes, partly, no). It moves nothing: the horse's barn changes only through the FD-49 move. Space is three separate decisions by their own roles, in order: released (management), cleaned (care staff), ready (management). A step waits for the one before it, and an earlier step cannot be reopened once a later one is done, so a dirty or unready space is never presented as ready.
- **After departure (R007).** Every last-week item still open at departure becomes a **follow-up obligation** (records, belongings, notes, access, space or financial). It has a responsible role, visibility by kind (financial and access: owner and management; belongings: owner, management and care staff; notes: management, care staff and trainer), a status (`open`, `resolved` with a disposition, `waived` with a reason) and history. Management can add more. Closing the case lists open obligations in `left_open` and leaves them open and workable. Resolving financial follow-up records what happened; it does not settle, refund or change any invoice.

## Notices and corrections (R008)

- **Notices** are in-app only (the bell), never email or SMS. They are sent when a case is opened (owner and management), when an item is marked "needs information" (its responsible role and management), when the arrival or departure is recorded (everyone with a role on the case) and when follow-up is assigned (its responsible role). Recipients are worked out at sending time from current relationships. A person with several roles gets one notice, and the person who made the change gets none. Each notice id is derived from case, event and person, so a retry never sends it twice. Suspended, closed and deleted accounts get none. The case records each event before sending it (`pending`), then its outcome (`queued`, `no_current_recipient` or `failed`), so a crash leaves a visible pending notice rather than a silent gap. Owners and management see the notices whose subject they may see (a care-staff note's title is not shown to an owner), and how many recipients have read each. A failed notice never undoes the change it describes.
- **Corrections.** Management corrects the recorded arrival or departure time or place with a reason. The original is kept in `corrections`. When the arrival's local date changes, open day reviews still on their suggested date follow the new date. Reviews already recorded, or moved by hand, keep their date and are flagged `review_after_correction`. Re-saving the review's status (or changing it) clears the flag; a note alone does not. Every review the correction touches gets a new revision, so an edit made against the old one is refused. The trainer sees that a record was corrected, but not by whom or why. Changing an item's recorded outcome (done, not applicable, skipped) also needs a reason, which is kept with the previous value in the item's history.

## Source classification (FF-12-PR-001, R011)

Controlling source: adopted Barn lifecycle V3.1, "Horse Intake, Occupancy, and Movement" steps 1 to 8 (`MASTER_BARN_LIFECYCLE_V3_1_ADOPTED_SOURCE.md`, lines 61 to 72). The legacy intake list (`MASTER_BARN_LIFECYCLE.md` §18.1 and §18.2) is a historical candidate only. Each legacy clause is classified below.

| Legacy clause | Classification | Here |
|---|---|---|
| Identity verification | Supported (step 2) | `identity` |
| Ownership | Supported (step 1, authority validation) | owner role; ownership changes stay with transfers (FF-07) |
| Emergency contacts | Supported (step 3) | `contacts` |
| Coggins, vaccination | Unsupported as named documents | `health_documents` records provided or not; no named list |
| Insurance | Unsupported | not tracked |
| Feed plan, medication, care plan, restrictions | Supported (step 3) | `care_instructions` |
| Turnout plan | Unsupported as a separate item | covered only as part of care instructions |
| Stall assignment | Supported (step 4) | `planned_space`. Assignment and occupancy stay in existing stall records |
| Quarantine | Supported as a decision (step 5) | `isolation`; periods, tests and release rules unsupported |
| Provider records | Unsupported in intake | not tracked |
| Behavior | Unsupported | not tracked |
| Equipment | Supported (step 3) | `belongings` |
| Billing | Supported (step 3) | `billing`; never creates a charge |
| Contracts | Supported (step 1) | `agreement`; links an existing agreement, never creates one |
| Media consent, Care Circle | Unsupported | not tracked |
| Arrival condition | Supported (step 5) | arrival observations |
| Population states (prospective, waitlisted, in transit, hospital, show away, …) | Superseded by step 6 to 7 temporal occupancy; not adopted as states | not modelled |

`GET /api/horse-stays/capabilities` returns these limits to the UI as unavailable actions with reasons.

## API

All routes are under `/api`, behind the active-facility dependency, and return 404 unless the switch is on (except `capabilities`).

- `GET /horse-stays/capabilities`
- `GET /horse-stays?kind=&status=&horse_id=`: barn staff see their barn's cases; owners see their horses' cases. Filters are echoed back.
- `POST /horse-stays` `{horse_id, request_id, expected_date?, planned_departure_date?}`: management, for a horse at their barn or with a facility move open to it.
- `GET /horse-stays/{id}`
- `POST /horse-stays/{id}/items/{key}` `{request_id, rev, status?, reason?, note?, suggested_date?}`
- `POST /horse-stays/{id}/arrival` `{request_id, version, actual_at, location, observations?, belongings_received?, received_by_user_id?}`
- `POST /horse-stays` with `kind: "departure"`, `departure_type`, `planned_date`, `destination?`, `notice_reference?`, `transfer_id?`
- `POST /horse-stays/{id}/plan` `{request_id, version, planned_date?, departure_type?, destination?, notice_reference?}`
- `POST /horse-stays/{id}/departure` `{request_id, actual_at, location?, departed_with?, belongings_sent?, records_handed?}`
- `POST /horse-stays/{id}/obligations` `{request_id, kind, description, responsible_role}` (management)
- `POST /horse-stays/{id}/obligations/{obligation_id}` `{request_id, rev, status, disposition?, reason?}`
- `POST /horse-stays/{id}/corrections` `{request_id, version, reason, actual_at?, location?}` (management)
- `POST /horse-stays/{id}/finish` `{request_id, version, outcome: closed|cancelled, reason?}`
