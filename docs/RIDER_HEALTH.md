# Rider health consent and observations (FF-48-R005, rider half)

Code: `backend/core/rider_health.py`, `backend/routes/rider_health.py`. Switch: `AI_FEATURES` must name `rider_health` (comma list, unset by default); off, every `/api/rider-health` route answers 404.

Founder decisions, 26 Oct 2026: rider health through iOS HealthKit and an Apple Watch workout session is the initial-launch focus. Horse and other external health sensors, Android Health Connect, and other smartwatches were deferred then. Q25, 27 Dec 2026: in scope, built after iPhone and Apple Watch. None of them is built yet. **This is the server half only.** The native HealthKit and watch capture is not built.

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
- **Confirmed rides follow the readings** (lead, 15 Nov 2026). Revoking a type stops new copies of it into confirmed rides; figures already confirmed stay, and are exported, until the rider deletes that type, which removes them from every confirmed ride with the readings themselves.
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
  - A sample may carry the device's own `confidence` (0 to 1), stored as reported, shown with each reading, and never a judgement about the rider. A resend with a different confidence is a conflict, never an overwrite.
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
| POST | `/sessions/{id}/corrections` | The rider corrects a closed session's start and stop, or one segment's: `request_id`, `target` (`session` or `segment`), `segment_id`, `started_at`, `ended_at`, `reason`. The recorded times stay; each correction keeps before and after, the reason, who and when, and `effective` applies them in order. A segment stays inside the session and off the other segments, and the session keeps every segment. Needs ride consent in force (a replay answers as before). Idempotent by `request_id`; at most 50. A correction after the rider confirmed sets `corrected_since_confirmed` (corrections only, not late readings) |
| POST | `/sessions/{id}/source-permissions` | What the device reports the app may read per type (`granted`, `denied`, `not_determined`), with `reported_at`. Appended, never edited; separate from consent, which it never changes. The latest status per type follows `reported_at` (equal times: the later arrival), so a delayed older report never replaces a newer one. Needs ride consent in force. It leaves `updated_at` alone, so a report during a ride never makes a segment write or the close retry. At most 50 reports |
| GET | `/sessions/{id}/ride-draft` | A ride draft from a closed session, built in code with no AI model (readings never go to a model provider): corrected start, stop and duration, moving time, pauses, missing segments, and the heart-rate and energy summaries. Every field names its session and device, the moving time, pauses and summaries their segments, and the summaries their reading count; `basis` observation, `proves_ride_occurred` false, `model_used` false. Reading it changes nothing |
| POST | `/sessions/{id}/ride-draft/confirm` | The rider confirms the draft they read (`request_id`, `version`, the draft's hash of what they saw: a correction, or a late reading that changes the figures, since then refuses; a ride past the readings limit whose late reading falls past the cut does not change it). Kept on the session as `confirmed_ride` (the values, `confirmed_by_rider`, who and when), in the rider's own rider-health store only. Only types whose consent is in force are copied (`left_out` names the rest), checked again after the write, so a deletion or revoke landing during the confirmation takes its type back out. The confirmation is stored with `consent_checked` false until that recheck finishes: ride consent withdrawn during the confirmation takes all of it back (403); otherwise the recheck marks it checked. An exact replay of an unchecked confirmation finishes the full recheck, consent included; of a checked one it takes back only types whose readings are gone (a revoke after confirming keeps them), so a failure between the write and the recheck is repaired by retrying. While a confirmed ride holds a type's figures, that type counts as stored for the consent ledger's retention clock. A ride deleted while it is being saved answers 410: nothing of it is kept. Exported with their sessions and deleted with them; deleting one reading type also removes it from every confirmed ride; linked to no training record (`training_record_id` null), still an observation (`proves_ride_occurred` false). The answer says "Saved to your rider health. Only you can see it." What, if anything, may leave the private store for a barn-visible ride or training record waits for the founder (lead, 15 Nov 2026) |
| POST | `/data/delete` | Explicit deletion by type |
| GET | `/sessions/{id}/ride-entry-horses` | The horses this saved ride may be added to, by name (PR D) |
| POST | `/sessions/{id}/ride-entries` | Add a saved ride's day and length to one horse's training log (`request_id`, `horse_id`); once per ride per horse |
| GET | `/ride-entries` | The rider's own entries |
| POST | `/ride-entries/{id}/remove` | The rider takes an entry off the horse's log (kept, marked removed, shown to no one) |
| GET | `/horses/{id}/ride-entries` | The entries on one horse's training log, for its readers |

## Screen (Settings → Rider health)

`frontend/src/pages/RiderHealth.jsx` and, for one ride, `RiderHealthRide.jsx` (FF-48-R005 PR C). Same switch: off, the page says rider health is not available and the Settings card stays hidden (the card shows only when the check succeeds).

- **Your choices:** each type's state; turning one off always works. Nothing turns a type on until the consent wording is approved and a consent step is built.
- **One ride:** its readings by part, one heart-rate line, and the numbers in words and in a table. A reading's device confidence shows where the device gave one (the lowest per part in the table, a line under the summary, and the hover detail). What the device last reported it may read is shown per type (a report names no device), as a device setting apart from the rider's choices.
- **A closed ride's draft:** the corrected start, stop and length, moving time, pauses and gaps, and the heart-rate and energy summaries, each saying what it came from (the device and how many readings), under the draft's own label ("Observation, not proof").
- **Correct the Times:** the whole ride or one part (numbered as recorded), with a start, an end and a reason (required). A time left as it was goes back exactly as stored. The list of corrections shows each one's times before and after, the reason and when. A retry of the same correction reuses its request id, even after Cancel or closing the ride; a refused one says why in plain words; a refusal because the ride changed closes the form and reads the ride again; no answer never claims that nothing changed, and reads the ride again so the list shows whether it landed.
- **Save This Ride:** confirms the draft version on screen. The answer says "Saved to your rider health. Only you can see it." A draft that changed since it was read is refused and read again. A saved ride shows when it was saved, any type left out, and a note when the times were corrected after saving.
- **Adults only at launch** (founder L20, 19 Nov 2026): correcting and saving are refused for anyone else, and the page says only that they are for adults for now. There is no guardian wording.
- With ride sessions off, the draft still shows, but nothing can be corrected or saved, and the page says why.

## Still needed before this is usable

- Legal review and an approved consent text.
- The HealthKit capability enabled on the App ID.
- The native capture: a HealthKit read plus an Apple Watch `HKWorkoutSession` that posts here.
- A guardian scope in Identity, if minors are ever to be included.

## A ride on a horse's training log (PR D)

Founder FF48-1 (2026-11-15T12:50:01Z): "FF48-1 duration may be shared". Code: `backend/core/rider_ride_entries.py`; screen: `frontend/src/components/RiderRideEntriesPanel.jsx` on the horse's Training tab. Same switch.

- **What leaves the rider's store:** a saved ride's day (barn time, from its corrected start) and its length (start to stop, corrected). No reading, no device, no confidence.
- **Its own collection, `rider_ride_entries`, never a row in `training`** (lead, 22 Nov 2026). It is never a training session (founder TQ1, 2026-11-22T02:40:55Z: "Training sessions only occur when trainer is the rider."), never counts toward an agreement's allowance, and never reaches an AI draft or the model provider. A test lists every backend file that may name the collection.
- **Who may add:** an active adult (L20), from their own saved ride (once its consent recheck has finished), with ride sessions on, at the barn the request is in (the active barn). Which horses: founder RH-1 (2026-11-22T10:56:46Z), "RH-1 a horse they own, lease, or rode in a lesson that day", in `may_add_to`:
  - a horse they own (its owner fields name them or one of their own owner records, co-owners included, never a record they only pay for) or lease now (an active, unexpired lease). Not one they are only the assigned rider of, nor a minor owner's horse they guard;
  - or the horse they rode in a lesson that day, barn time. That covers a lesson booked for them or with them as the substitute rider, and the horse actually ridden or substituted in. It never covers a lesson that was cancelled, deleted, a no-show or a late cancel.
  - The rider's own lesson records are found through their own student profile, never through `account_user_id`, which is the account that pays for a rider.
  - A merged profile is never offered.
  - Any other horse is refused with the same words, naming nothing.
- **Who reads it:** the horse's training-log readers (`may_read_horse_log`): barn staff other than trainers, the horse's named trainer, and the horse's people. The rider reads their own. Each entry reads "Ride added by the rider from their own device", and the list says these are not lessons or training sessions.
- **Once per ride per horse,** idempotent by every request id that reached it. Adding again brings the entry up to date with the ride as saved now, and puts it back if the rider removed it. The rider may remove an entry.
- **A deleted rider's entries** are shown to no one on the horse's log while their removal is pending or a legal hold keeps them.
- **Deleting rides or rider health:** founder RH-2 (2026-11-22T10:56:35Z), "RH-2 the entry stays, and the rider can remove it any time", decided only by `ENTRIES_SURVIVE_RIDE_DELETION`: the entries stay. **Account deletion removes them** (lead ruling, 22 Nov 2026): `purge_for_account` runs it, retried with the rest of rider health, and a legal hold on the person keeps them. The account export carries them, removed ones included, even after their rides are deleted.
- **A horse merge** leaves them on the old profile, like other records of what was done (`horse_merge_registry.STAYS`).
- **Not built yet:** the rider's "Add to a horse's training log" button on a saved ride. It sits on the ride screen from PR C (#1629) and follows once that merges.

