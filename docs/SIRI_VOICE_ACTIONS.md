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

## Phases 2 and 3: native foundation and read intents (written, not yet built or run on a device)

Swift in `frontend/ios/App/App/Voice/`. App Intents need iOS 16, and the app supports iOS 15, so the intents are `@available(iOS 16.0, *)` and are absent on iOS 15.

- **`VoiceSession.swift`:** the session Siri uses, stored in the Keychain as `WhenUnlockedThisDeviceOnly`.
  - Every intent also declares `authenticationPolicy = .requiresAuthentication`, so Siri asks for an unlock first (FF-48-R003). A locked Keychain is told apart from a missing session: "Unlock your iPhone" versus "sign in first".
  - It holds the access token only, never the refresh token.
  - It accepts only the known API bases: `https://api.equine-sync.com/api` and the two staging hosts, on the default port, with no user info, query or fragment. A localhost server is accepted in Debug builds only.
  - A new session replaces the old one in place (update, then add if none exists). If a write fails, the stored session stays only when it is the same person in the same barn (a failed token refresh); any other stored session is cleared.
  - Saving, clearing and the 401 compare-and-clear share one lock, so a late rejection of an old token can't delete a session saved a moment before.
- **`EquineSyncSessionPlugin.swift`:** the Capacitor plugin `EquineSyncSession` (`setSession`, `clearSession`). It is registered by `MainViewController`, a subclass of Capacitor's `CAPBridgeViewController` that `Main.storyboard` now names. RF16's source checks require both.
- **`frontend/src/native/voiceSession.js`:** started from `AuthContext`, on the iOS shell only.
  - It copies the current session on every authority change: sign-in, barn switch, token refresh.
  - It clears it on sign-out or when credentials are no longer current. It also runs once at launch, so opening the app signed out clears any session left behind.
  - The plugin rejects `clearSession` when the Keychain delete fails, and the web side retries on the next authority change.
- **`VoiceAPI.swift`:** calls `/api` with `Authorization`, `X-Active-Barn` and `X-Client-Origin: siri`.
  - A 401 clears the stored session only if it still holds the token that was rejected, so a late answer about an old token never removes a newer sign-in.
  - Refusals are turned into short replies that are safe to speak aloud.
- **`VoiceEntities.swift`:** `HorseEntity`, with spoken-name search over barn nickname and registered name.
- **`VoiceReadIntents.swift` (tier A):**
  - "What's on my list today?" (`/tasks/today`). The server returns the barn's whole list, as the Today page shows it, so the reply starts "Today's barn list". It is not filtered to the person asking.
  - "What's left for a horse?" Also from the barn's whole list.
  - "Where is a horse?" (`/voice/horses/{id}/location`). Where the horse is now is preferred over a planned turnout.
  - "Am I clocked in?" (`/staff-portal/my-work`)
  - "What lessons do I have today?" (`/lessons`)
    - Reads the lessons the person teaches (`trainer_user_id` or `trainer_id` is theirs), and counts the others they can see ("3 more on the schedule you can see today"). For a trainer, those are lessons they cover; for a manager, the rest of the barn.
    - Cancelled and completed lessons are left out, as the server leaves them out.
    - "Today" is the barn's day, from the `timezone` that `/tasks/today` returns, or the phone's zone if that call fails.
    - Start times are read in the forms the server accepts: fractional seconds (ignored), an offset (`Z`, `+05:30`, `-0500`, `+05`) or none, `T` or a space. A time with no offset is the barn's local time. A lesson today whose time still can't be read is counted aloud ("I couldn't read the time of 1; check the app") rather than dropped, and Siri then doesn't claim there are no lessons.
- **`VoiceShortcuts.swift`:** App Shortcuts phrases. Each one names the app.

**Verified:** every Swift file type-checks against the iOS 16 simulator SDK and the Capacitor 8.4.1 framework (`swiftc -typecheck`). The project file parses (`plutil -lint`).

**Not verified:** a full `xcodebuild` and a run on a simulator or phone. A full build needs about 5 GB of free disk.

**Known limit:** the web access token lasts `JWT_EXP_HOURS` (4 hours). After that, Siri asks the person to open EquineSync once. A longer-lived, voice-only device credential would need an Identity design decision.

## Apple Watch glance (FF-48-R004, written, not yet built or run on a device)

The watch shares the iPhone's voice session: the watch app (`frontend/ios/App/EquineSyncWatch`) sends WatchConnectivity messages to `Voice/WatchBridge.swift`, which calls the API with `VoiceSession` and `X-Client-Origin: watch`. No token or account data is stored on the watch. The server routes (`routes/watch.py`) answer 404 unless `AI_FEATURES=watch`. "Seen" on the watch records an acknowledgement only; completing work stays on the iPhone. The target is not embedded in the iPhone app until the watch app id is registered.

## Next phases (not built)

1. Remaining foundation: deep-link routing, and Task, Lesson and Medication entities.
2. Device verification of phases 2 and 3.
3. Daily care and time-clock writes. Each write gets one confirmation dialog and needs an unlocked device.
4. Trainer writes.
5. Apple Watch.
6. Release.

Role limits found while planning are left as they are until the founder decides:
- barn owners cannot clock in or write health records;
- working students cannot do daily checks.
