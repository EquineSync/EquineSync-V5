# Horse arrival and departure (FF-12)

Code: `backend/core/horse_stays.py`, `backend/routes/horse_stays.py`. Switch: `HLC_FEATURES` must name `arrivals` (comma list, unset by default). Staging runs with `APP_ENV=production`, so the switch is set per Render service, not derived from `APP_ENV`.

## Model

One **case** per arrival of a horse at a barn (and, in a later change, one per departure). A case holds one list of checklist items. Every item exists once, with a responsible role and the set of roles that see it. Four roles hold projections of the same items:

| Role | Who, for this horse at this barn |
|---|---|
| owner | anyone `is_owner_of` the horse, at any barn |
| management | admin, barn owner or barn manager whose active barn is the case's barn |
| care_staff | groom or working student at that barn |
| trainer | the horse's assigned trainer at that barn |

A person with two roles (for example a barn owner who also owns the horse) sees each item once. `role_views` in the response lists what each of their roles would see on its own.

Stages: `pre_arrival`, `arrival`, `days_1_5` (arrival case); `last_week`, `departure_day`, `after_departure` (departure case, not built yet). Four roles across six stages give the 24 projections. Each role has at least one item in every arrival stage.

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

`GET /api/horse-stays/capabilities` returns these limits to the UI as unavailable actions with reasons. Departures are listed as unavailable until they are built.

## API

All routes are under `/api`, behind the active-facility dependency, and return 404 unless the switch is on (except `capabilities`).

- `GET /horse-stays/capabilities`
- `GET /horse-stays?kind=&status=&horse_id=`: barn staff see their barn's cases; owners see their horses' cases. Filters are echoed back.
- `POST /horse-stays` `{horse_id, request_id, expected_date?, planned_departure_date?}`: management, for a horse at their barn or with a facility move open to it.
- `GET /horse-stays/{id}`
- `POST /horse-stays/{id}/items/{key}` `{request_id, rev, status?, reason?, note?, suggested_date?}`
- `POST /horse-stays/{id}/arrival` `{request_id, version, actual_at, location, observations?, belongings_received?, received_by_user_id?}`
- `POST /horse-stays/{id}/finish` `{request_id, version, outcome: closed|cancelled, reason?}`
