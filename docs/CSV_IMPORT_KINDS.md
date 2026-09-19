# CSV import kinds

Status: `BUILT` — G1 WS-D5, 19 September 2026. Expands the RF3 import (horses, owners) to the G0 list.

Registry: `backend/core/onboarding_import_kinds.py`. Routes: `POST /onboarding/csv-preview`, `POST /onboarding/csv-commit`, `GET /onboarding/csv-template?kind=`, `GET /onboarding/csv-kinds`. UI: `CsvImportPanel` in `frontend/src/components/onboarding/RecordsStep.jsx`, mounted on the owners, horses, riders, feed templates, inventory, schedules and team setup steps, and on `/settings/import` (Bulk import, owner, manager and admin accounts) for every kind.

## How an import runs

1. **Preview** parses the file, normalises headers (`Horse Name` becomes `horse_name`), and classifies every row against the barn's existing records without writing anything. The response carries `row_reviews` (status and messages per row), `review_summary`, `duplicates` and `commit_allowed`.
2. **Commit** takes the previewed rows back with `reviewed: true`, rebuilds each one against a fresh context, and writes only the rows that are still ready. A record created between preview and commit is skipped as a duplicate; a rider row edited into a minor is held; an error row is never written. One audit row `onboarding.csv_imported` records the counts.

| Row status | Meaning | At commit |
| --- | --- | --- |
| `ready` | valid, no match on the duplicate key | created |
| `warning` | valid, but matches an existing record or an earlier row in the file | skipped if still a duplicate |
| `hold` | valid but not importable by file (riders under 18 or of unknown age) | never created; counted as `held` |
| `error` | missing identity, unknown reference, invalid value | blocks the commit (`commit_allowed: false`) |

## Kinds

| Kind (aliases) | Writes to | Identity | Duplicate key | Rules |
| --- | --- | --- | --- | --- |
| `horses` | `horses` | `name` | name | `owner` resolved by owner full name; lists split on `;` |
| `owners` (`clients`) | `owners` | `full_name` or `name` | email | |
| `riders` | `riders` | `full_name` | full name | **Minor safety:** `birthdate` wins over `age`; a stated `minor_status` never loosens a minor birthdate; under 18 or nothing stated is held with the reason. `trainer` resolved by trainer name or email in the barn, unmatched left unassigned with a message. Created rows carry `minor_status: adult` and `source: csv_import`. |
| `staff` (`team`, `staff_invites`) | `invites` | `email` | email against pending invites | Setup role required (owner, manager, admin). `role` must be a barn role. Creates a **pending invitation that is not sent**: `sends: []`, a hashed token nobody has seen. Each invitation goes out from the Team step's Resend, which issues a fresh token and mails the accept link. An existing account is noted and the invite joins it to the barn, as `POST /invites` does. |
| `feed_templates` (`feed`) | `feed_templates` | `meal` in morning, midday, evening | meal + hay type + grain type | |
| `medications` (`meds`) | `medications` | `horse` and `name` | horse + name | `horse` must exist in the barn; `dosage` passes the same rule as the care route (number plus unit); `frequency` required; `times` split on `;` or `,` |
| `inventory` (`supplies`, `supply`) | `inventory` | `name` | category + name | `category` defaults to `supplies`; `unit` defaults to `lbs` |
| `recurring_schedules` (`calendars`, `schedules`) | `recurring_schedules` | `type` and `name` | type + name | `type` in turnout, feed, medication, blanketing, lesson_block, training_ride; `time` HH:MM; `days_of_week` split on `;` `,` or `/` and must be mon..sun; `location` resolved by name, unmatched saved without one |
| `training` (`training_logs`) | `training` | `horse` and `date` (YYYY-MM-DD) | horse + date + discipline | Imported sessions are internal: `owner_visible: false`, no safety stop, no student link (FD-2026-09-18-02 sharing stays a per-session control). A trainer can import only their own sessions; a manager names the trainer, who must exist in the barn. Rating outside 1 to 5 is dropped with a message. |
| `service_providers` (`providers`) | `service_providers` | `name` and `category` | category + name, or email | `category` from the horse-ledger list (vet, farrier, body_worker, chiropractor, massage, acupuncturist, saddle_fitter, nutritionist, dentist, trainer, other); no `provider_user_id` (a provider account is linked later through the RF10 grant flow) |

Deferred by design: `guardian_links`. A guardian link is a consent record captured through the guardian workflow with the guardian's own confirmation; it is never bulk-imported. The RF3 proof keeps this as its one deferred row.

## Adding a kind

Declare an `ImportKind` in the registry: the template columns, an async context loader (read-only lookups and the set of existing duplicate keys), and a row builder that returns a `RowResult` with the document the create route would have written. Preview and commit share the builder. Add a case to `backend/tests/test_csv_import_expansion.py`; the template test is parametrised over the registry and picks the new kind up on its own.
