# Rider health consent and observations (FF-48-R005, rider half)

Code: `backend/core/rider_health.py`, `backend/routes/rider_health.py`. Switch: `AI_FEATURES` must name `rider_health` (comma list, unset by default); off, every `/api/rider-health` route answers 404.

Founder decisions, 26 Oct 2026: rider health through iOS HealthKit and an Apple Watch workout session is the initial-launch focus. Horse and other external health sensors, Android Health Connect, and other smartwatches are deferred. **This is the server half only.** The native HealthKit and watch capture is not built.

## Rules

- **The data is the person's own.** It is stored by user, never by barn. There is no staff, trainer, owner or guardian read path.
- **Adults only, for now.**
  - Only an adult can consent for themself.
  - A minor, or a person whose age is unknown, is refused (`rider_health_guardian_consent_unavailable`). This uses the same age rule as `core/minor_safety`, where a minor birthdate wins over a stale label and unknown age fails closed.
  - A guardian's health consent needs a health-data authority scope in Identity's guardian links, which does not exist yet. The founder's 6 Sep rule means no account exists for anyone under 13. From 9 Nov (behind `IDENTITY_FEATURES=under_13_guardian_profiles`) an under-13 child may have a guardian-managed student profile, still with no login of their own.
  - **Coverage limit:** only rider signups record a birthdate. Trainer, staff and owner accounts without `minor_status`/`birthdate` are refused as "unknown age" until they record one.
- **Consent is per data type and per purpose** (`ride_session_observations`). The data types are `workout` (session and segment times), `heart_rate` (count/min) and `active_energy` (kcal).
  - Every grant or revoke is an event in `rider_health_consent_events` (append-only, apart from its retention stamp and a deletion record's completion), holding the exact consent text version and its status. `rider_health_consent_state` holds the latest state per type.
  - Requests carry a `request_id`: an exact replay returns the original event, and reusing the id for a different change is refused. Consent changes and deletions use separate request-id namespaces.
  - Each event takes a per-person sequence number, and the state follows event order, not write order. Retrying a request repairs a state write lost after its event was recorded.
- **The consent text is a placeholder** (`rider-health-placeholder-v0`, status `placeholder_pending_legal_review`) until legal review covers COPPA, Washington's My Health My Data Act and the FTC Health Breach Notification Rule. A grant counts only for the text currently published. Publishing an approved version means everyone consents again; placeholder consents never carry over.
- **Every write rechecks consent** for each data type it stores. Samples also need `workout` consent, because they belong to a ride session. A sample batch is validated whole before anything is stored, and consent is rechecked after the batch: if it was revoked during the batch, that batch's rows are removed. Revoking stops collection immediately, but does not delete.
- **Stopping and removing always work.** Revoking, deleting, closing a session and reading one's own data are allowed whatever the account's age or status. Granting and collecting require an active adult.
- **Deletion is explicit.** `POST /data/delete` with `heart_rate` or `active_energy` removes those samples; with `workout` it removes the sessions and every sample in them. The ledger records each deletion before it runs, then marks it completed, with counts only. Reusing a deletion `request_id` for different data types is refused (409) before anything is deleted. Replaying a completed deletion returns its original counts and changes nothing.
- **Account deletion** (`core/account_lifecycle.anonymize_and_deactivate_user`) purges the person's rider-health sessions and samples and records a revoke event for every data type, so the ledger and the state agree. The consent and deletion events stay as the ledger: ids and text versions, no values. They are consent records in the retention register's legal class, kept seven years from when they stopped being relied on (`retention_from`). A revoke or a deletion record counts from when it was made. A grant counts from when a later event for the same type replaced it and none of that type's readings remained (a revoke stops collection but deletes nothing), so a grant still in force, or whose data is still stored, is never removed. After that the retention job removes them unless a legal hold covers them (a hold on the person matches `subject_user_id`).
  - **The state and the counter go after 90 days** (founder answer 18, 15 Nov 2026). Two small per-person records outlive the deletion because the purge records its revokes through them: `rider_health_consent_state` (which readings are switched on) and `rider_health_consent_seq` (the person's event counter). The retention job removes both 90 days after deletion, with the other per-person records (`core/retention._purge_rider_health_person_records`), unless a legal hold covers the account, its barn, the person or either collection. It waits while the purge is unfinished (the account still flagged, given up with `rider_health_purge_failed_at`, or readings still stored). The hourly retry purges a flagged account, or one still holding readings, again; a given-up account it leaves until support has removed its readings, then finishes its ledger. Either way it writes any missing revokes with new counter values, so a counter started over would put them out of order. A later run removes the two records once that is done. Should the counter ever be needed after it went (the account deleted again), it carries on from the ledger's highest number, never from 1. The run's audit row is filed under the platform, not the person's barn.
- **A failed purge is retried** (lead, 9 Nov 2026). If the deletion's purge fails, the account is flagged (`deletion_cleanup_incomplete` holds `rider_health`). The hourly job `rider_health_purge_retry` (`DISABLE_RIDER_HEALTH_PURGE_RETRY`) retries any deleted account that is flagged or still holds sessions or samples.
  - **Bounded:** at most once per 55 minutes however often the API restarts, and at most five retries after the deletion's own try. The fifth failed retry stamps `rider_health_purge_failed_at` and stops.
  - **What support sees:** the stamp raises a "Rider health purge failed" alert on the admin Alerts page and a note in the user drawer, visible to super, platform and support admins only.
  - **Finishing by hand:** once engineering removes the rows, the next pass records any missing revoke events, then clears the stamp, and the alert ends. To have the job try again instead, unset `rider_health_purge_failed_at`, `rider_health_purge_attempts` and `rider_health_purge_last_failed_at` on the user row.
- **The account export** (`/api/account/export`) includes a `rider_health` section with consent events, sessions and samples whenever the person has any. `complete: false` means the export was capped (5,000 events or sessions, 200,000 samples), and support can export the rest. If the section cannot be read, it says `unavailable` rather than being dropped. Exports of people without rider-health records are unchanged.
- **Values are observations.**
  - A sample may carry the device's own `confidence` (0 to 1), stored as reported and never a judgement about the rider.
  - Units are fixed, each sample is range-checked, and timestamps are normalised to UTC, so watch and phone offsets compare correctly.
  - Samples may arrive after a session closes (HealthKit syncs late), but always into an existing segment of the person's own session.
  - A sample is keyed by its HealthKit sample id. An exact repeat is a no-op, and a different value under the same id is reported as a conflict, never overwritten.
  - Sessions report gaps between segments as `missing_segments`, and closing a session marks any open segment `partial`.
  - A session never states that a ride or training session happened (`proves_ride_occurred: false`, `training_record_id: null`). Linking one to a training record would need its own review step.
- **Audit records hold counts and identifiers only, never values.**

## Routes (`/api/rider-health`)

| Method | Path | What it does |
|---|---|---|
| GET | `/consent-text` | Current text, version and status |
| GET | `/consents` | This person's current state per type (`effective` only for the current text) |
| POST | `/consents` | Grant or revoke one type: `request_id`, `data_type`, `action`, `consent_text_version` |
| POST | `/sessions` | Open a session (idempotent by `client_session_id`; reusing it for a different session is refused); needs `workout` consent; `platform=ios_healthkit`, `device` is `apple_watch` or `iphone` |
| GET | `/sessions`, `/sessions/{id}` | This person's sessions only; the list says how many readings of each type each ride saved |
| GET | `/sessions/{id}/readings` | This person's own readings back: by segment and type in time order, with heart-rate min, mean and max and active-energy totals per segment and per ride. Plain numbers, nothing interpreted. A revoked type still shows (`collecting` false) until the person deletes it. More than 20,000 readings come back in time order up to that many, with `truncated: true` and `readings_cut` on each cut segment; `sample_counts` is always what is stored |
| PUT | `/sessions/{id}/segments/{segment_id}` | Create or finish a segment (`open` / `complete` / `partial`); a final segment cannot change |
| POST | `/sessions/{id}/samples` | Up to 500 samples for one segment; each type needs consent |
| POST | `/sessions/{id}/close` | Close the session |
| POST | `/sessions/{id}/corrections` | The rider corrects a closed session's start and stop, or one segment's: `request_id`, `target` (`session` or `segment`), `segment_id`, `started_at`, `ended_at`, `reason`. The recorded times stay; each correction keeps before and after, the reason, who and when, and `effective` applies them in order. Needs ride consent in force. Idempotent by `request_id`; at most 50 |
| POST | `/sessions/{id}/source-permissions` | What the device reports the app may read per type (`granted`, `denied`, `not_determined`), with `reported_at`. Appended, never edited; separate from consent, which it never changes. At most 50 reports |
| GET | `/sessions/{id}/ride-draft` | A ride draft from a closed session, built in code with no AI model (readings never go to a model provider): corrected start, stop and duration, moving time, pauses, missing segments, and the heart-rate and energy summaries. Every field names its session, segments, reading count and device; `basis` observation, `proves_ride_occurred` false, `model_used` false. Reading it changes nothing |
| POST | `/sessions/{id}/ride-draft/confirm` | The rider confirms the draft they read (`request_id`, `version`, the draft's hash of what they saw: a correction, a late reading or a permission report since then refuses). Kept on the session as `confirmed_ride` (the values, `confirmed_by_rider`, who and when), in the rider's own rider-health store only: exported and deleted with their sessions, linked to no training record (`training_record_id` null), still an observation (`proves_ride_occurred` false). The answer says "Saved to your rider health. Only you can see it." What, if anything, may leave the private store for a barn-visible ride or training record waits for the founder (lead, 15 Nov 2026) |
| POST | `/data/delete` | Explicit deletion by type |

## Still needed before this is usable

- Legal review and an approved consent text.
- The HealthKit capability enabled on the App ID.
- The native capture: a HealthKit read plus an Apple Watch `HKWorkoutSession` that posts here.
- A guardian scope in Identity, if minors are ever to be included.
