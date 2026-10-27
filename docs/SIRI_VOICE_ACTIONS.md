# Siri voice actions (iOS App Intents)

Founder approval, 27 Oct 2026. The plan, function list and safety tiers are in the lead's shared notes, `siri-build-plan.md`. This doc covers what is built.

Code: `backend/core/voice_features.py`, `backend/routes/voice.py`, and the hooks in `backend/task_engine.py`, `backend/core/audit.py` and `backend/server.py`. Switch: `VOICE_FEATURES` must name `siri` (comma list, unset by default).

## Phase 1: server prerequisites (built, dormant)

- **Origin:** App Intents call the ordinary `/api` routes with `X-Client-Origin: siri`.
- **Refusal while off:** `VoiceOriginGate` (pure ASGI middleware) refuses every request carrying that origin with 403 `voice_actions_unavailable` while the switch is off.
  - This is a rollout switch, not a security boundary: the same calls are allowed from the app.
  - Every route still checks role, barn and facility.
  - Requests without the header are untouched.
- **Audit:** an audit row written with the request during a Siri call carries `metadata.client_origin = "siri"`. Every other row is unchanged. Task completions write no audit row of their own, so they carry no origin.
- **Feed-instruction review:**
  - The Today page lets a person confirm a feed task only after each linked horse's current feed plan has loaded (`GET /horses/{id}/feed`). That check lives in the browser.
  - For Siri-origin completions and skips (`POST /tasks/{id}/complete`, `/skip`, and each item of `/tasks/bulk-complete`), a feed task must carry `voice_review_binding`. That is a digest of:
    - the task's id, update time, template, horses and instructions;
    - every linked horse's current feed plan.
  - A changed meal therefore invalidates an earlier read-back, not only a changed task.
  - Missing or stale binding: 409 `feed_instructions_review_required`. A feed task with no linked horse, or with an unreadable horse: 409 `feed_plan_unavailable`, and Siri sends the person to the app.
  - An exact retry of an already recorded completion passes, because completing the task changes it. The engine still answers a replay only to its original author.
  - The rule is cooperative, like the browser's: it binds requests that say they come from Siri. Other categories and app-origin completions are unaffected.
  - The legacy `POST /feed-tasks/{id}/complete` (`routes/care.py`) has no voice guard. Siri intents must not call it.
- **Read-back routes** (404 while the switch is off; barn staff only):
  - `GET /api/voice/tasks/{task_id}/review` returns:
    - title, horses and the task's instructions;
    - for feed tasks, `current_feed_plans`;
    - `completable_by_voice` and the binding.
  - `GET /api/voice/horses/{horse_id}/location` answers "Where is Juniper?" by horse id.
    - The location board's records name horses, so the horse's name and barn nickname are matched, trimmed and case-insensitively.
    - If another horse in the barn shares a matching name, the reply sets `ambiguous: true` and Siri sends the person to the app.
    - A horse with a different barn nickname can have one entry per alias.
    - Stall notes are left out, because Siri may read the reply aloud.
- **Medication doses:** `POST /api/medication-logs` (`routes/care.py`) is exercised by the in-process field-reliability suite. Its live route suites need a deployed API.

## Next phases (not built)

1. Native foundation in `frontend/ios/App`:
   - a Keychain token bridge (cleared at sign-out and on token rejection);
   - a Swift API client sending `X-Active-Barn`, the origin and per-route idempotency keys;
   - deep-link routing;
   - App entities (Horse, Task, Lesson, Medication);
   - App Shortcuts phrases.
2. Read intents.
3. Daily care and time-clock writes. Each write gets one confirmation dialog and needs an unlocked device.
4. Trainer writes.
5. Apple Watch.
6. Release.

Role limits found while planning are left as they are until the founder decides:
- barn owners cannot clock in or write health records;
- working students cannot do daily checks.
