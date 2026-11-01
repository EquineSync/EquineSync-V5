# AI lanes and device capabilities (FF-38, FF-48)

Code: `backend/core/ai_lanes.py` (registry, retained designs, reserved decisions, device capability records), `backend/routes/ai_lanes.py` (`GET /api/ai/lanes`), `frontend/src/pages/AiAutomation.jsx`. Switch: `AI_FEATURES` must name `lane_registry` (comma list, unset by default; `backend/core/ai_features.py`). With the switch off, `/api/ai/lanes` returns 404 and the AI page keeps its static lane list.

## Admitted lanes (FF-38-R001)

Each lane binds a task, source types, tools, output schema, reviewer, permitted effect, provider and model, budget and release stage. Its role and source sets are read from the modules that enforce them, and tests check the registry against those constants.

| Lane | Effect | Who | Generation |
|---|---|---|---|
| `draft_extraction` | private draft only | `AI_DRAFT_ALLOWED_ROLES` | provider + daily budget |
| `inventory_supply` | new inventory records after item-by-item review | official-save roles | none (saves a reviewed draft) |
| `work_task_repair` | open work tickets (never proof work was done) | official-save roles | none |
| `billing_invoice_preparation` | unsent invoice drafts only | adult facility issuers | `AI_BILLING_DRAFTS_ENABLED`, provider, budget; recovery reported separately (`docs/AI_BILLING_RECOVERY.md`) |
| `care_checklist` | private proposal only | care editors (admin, barn manager) | provider + budget |
| `shift_briefing` | private briefing points, each citing its handoffs; no task or message effect | handoff readers (admin, barn owner, barn manager) | `FACILITY_FEATURES=shift_briefing` + provider + budget |
| `horse_week_summary` | private points on the owner's horse's last seven days, each citing a record the owner already sees; health-record points marked not medical advice; no young rider's name sent; no effect | horse owners with paid coverage (own paid owner plan or a paid barn or trainer plan, B26c/B26d), their own horses | `AI_FEATURES=assistant_horse_week` + provider + budget (`docs/AI_ASSISTANT_PACKAGES.md`, O1) |
| `owner_message_draft` | a message subject and body to the trainer or barn from the owner's own words, in their voice; a young rider's name is withheld; never recipients, a send, a payment promise or consent; the owner sends from the compose box | horse owners with paid coverage (O2 coverage = O1, FD 31 Oct 13:40Z) | `AI_FEATURES=assistant_owner_message` + provider + budget (`docs/AI_ASSISTANT_PACKAGES.md`, O2) |
| `lesson_prep_summary` | private lesson prep points, each citing the lesson, the horse's care flags and recent work, or the rider's goals and earlier lessons; a minor rider's name is withheld; no lesson, schedule or message effect | the lesson's own trainer (or a covering trainer) | `AI_FEATURES=assistant_lesson_prep` + provider + budget (`docs/AI_ASSISTANT_PACKAGES.md`, T1) |
| `training_log_draft` | the training form's text fields (date, discipline, exercises, notes, homework) from the trainer's typed or dictated words; a young rider's name is withheld; never owner sharing, rating, safety stop or suitability; the trainer saves the form | trainers, for horses they may read | `AI_FEATURES=assistant_training_log` + provider + budget (`docs/AI_ASSISTANT_PACKAGES.md`, T2) |
| `owner_update_draft` | a plain-language owner update from the trainer's owner-visible training this week for one horse, each point citing its logs, with only what the owner already sees; a young rider's name is withheld; the trainer puts it in the composer and saves a draft (sensitive updates still need a second approver) | trainers who write owner updates | `AI_FEATURES=assistant_owner_update` + provider + budget (`docs/AI_ASSISTANT_PACKAGES.md`, T3) |
| `lesson_schedule_proposal` | a proposed new time for one lesson, and up to three other clear times from the trainer's own openings; the trainer applies one with one confirmation after a full guardian, arena and participant recheck (409 with no override on any conflict); recorded as AI-proposed and trainer-applied; the arena booking is not moved and nothing is sent | the lesson's own (teaching) trainer | `AI_FEATURES=assistant_lesson_schedule` (`docs/AI_ASSISTANT_PACKAGES.md`, T4) |
| `shift_changes_summary` | private points on the recorded feed, hay and turnout changes since yesterday, each citing a care-plan version, profile edit, meal switch or turnout plan change; people by role only; no feeding advice; no effect | admin, barn manager | `AI_FEATURES=assistant_shift_changes` + provider + budget (`docs/AI_ASSISTANT_PACKAGES.md`, B4) |
| `incident_report_draft` | the incident form's type, title, when and a factual what, where and who from the person's description; a young rider's name is withheld; never severity, blame, follow-up or escalation; the person submits the form | barn staff (the official-save roles) | `AI_FEATURES=assistant_incident_draft` + provider + budget (`docs/AI_ASSISTANT_PACKAGES.md`, B3) |
| `day_plan_summary` | private day-plan points, each citing its tasks, missed care, stall rest or handoffs; no task, assignment or message effect | admin, barn owner, barn manager (whole barn); groom (own assigned tasks) | `AI_FEATURES=assistant_day_plan` + provider + budget (`docs/AI_ASSISTANT_PACKAGES.md`, B1) |

`GET /api/ai/lanes` returns only the lanes the current person is eligible for. Each lane comes with its actual state: `available`, `not_configured`, `not_activated` or `budget_exhausted`, plus a reason and a manual path. `budget_exhausted` means an enforced daily job, token or byte allowance is fully used. One request can still be refused because it is larger than what remains; only the server can judge that. No lane gives the model a tool.

With the registry on, the AI page:
- lists those lanes;
- offers only the draft lane's source types;
- disables Create when the draft lane is unavailable;
- hides official-save buttons for lanes the person is not offered. For example, horse owners no longer see save buttons the server would refuse.

## Reserved decisions (FF-38-R009)

No lane may make or record any of these: diagnosis, treatment or dose change, safeguarding adjudication, identity or ownership resolution, legal act, liability decision, payment or debt decision, message send, access-control change, schedule change, or health score. Tests check that no admitted effect is on this list. They also check that the official-save API accepts exactly the two save lanes, and that no `/api/ai` path in the running app mentions chat, an assistant, scheduling, anomalies, recommendations or a health score.

## Retained designs, not lanes (FF-38-R007, R008, R010, R011)

These have no route, no tool and no effect. A provider key or a shared chat surface enables none of them. Each is listed in `NOT_ADMITTED` with the component it is missing:

- **Governed design, G9:** scheduling assistance, anomaly signals, financial summary explanation.
- **Future and review-only:** health score.
- **Historical assistant families**, each missing a named use-case package (task, data, tools, output, reviewer and effect contract): Rider, Document Intelligence, Horse Intelligence, Provider, Guardian, Business, Marketplace, Support, Platform, Founder Executive, Search and Safety.
- **Approved packages (founder B20, 27 Oct 2026):** Trainer, Barn Operations and Owner, with Staff Barn Walk folded into Barn Operations B2. Contract: `docs/AI_ASSISTANT_PACKAGES.md`. Each use case becomes its own lane as it is built (B2 rides the existing draft lanes with source type `barn_walk`); the family entries stay unmaterialized and name what each use case became. Every approved use case is built.

Role labels route only to admitted lanes. `role_experiences()` derives each label's lanes from the lanes' own role sets, and a test pins the result: trainer gets draft, inventory and work; barn gets every admitted lane, including the day plan; rider and document get none.

## FF-48 device capabilities

The app ships no location or health code. Its only capture is foreground dictation on iOS, and its only watch code is the dormant Apple Watch target, not embedded in the iPhone app (FF-48-R004). A test fails if the shells drift from these records:
- the iOS `Info.plist` must ask for the microphone and speech recognition (for dictation) and nothing else in this family: no location, HealthKit, Bluetooth or background audio;
- the Android manifest must request no audio, location, sensors, activity, health, Bluetooth or foreground-service permission, and the Android shell has no watch target;
- the Apple Watch target must stay out of the iPhone app's dependencies and embed phases until its app id is registered.

Adding a device capability therefore forces this record to be updated. Each capability is its own record in `DEVICE_CAPABILITIES`. Approving one activates none of the others.

| Requirement | Status | Reason |
|---|---|---|
| FF-48-R001 Separate phone, watch and health capabilities | **Recorded** (registry); the capabilities themselves are deferred | Independent records exist with their missing components. There is nothing to activate yet. |
| FF-48-R002 Explicit voice capture and interruption | **Built, not yet run on a device** (dormant: `AI_FEATURES=voice_capture`) | Founder decision A21 (27 Oct 2026): Apple SpeechAnalyzer on the iPhone only, no audio leaves the phone and no vendor key; web and Android keep keyboard dictation. `Voice/DictationPlugin.swift` (iOS 26+): the microphone is on only between Start and Stop or Cancel, with a listening indicator and what was heard shown live; finished phrases are numbered segments of one capture id; leaving the screen, an audio interruption or the 5-minute limit stops it and returns what was heard as a private draft in the box. The words go into the typed voice-transcript draft (`DictationButton` on the AI page); the job records `capture_origin: ios_on_device_dictation` (`GET /api/ai/voice-capture` offers it). Not yet verified: a full `xcodebuild` and a run on a phone, including whether the speech-recognition purpose string is needed (it is included as a precaution; only the microphone is requested). |
| FF-48-R003 Background and lock-screen boundaries | **Deferred: future device work** | Depends on R002 and on a per-platform native capture lifecycle. Lock-screen projections need a non-sensitive notification contract with unlock and current-authority checks. |
| FF-48-R004 Watch glance and acknowledgment | **Built, not yet run on a device** (dormant: `AI_FEATURES=watch`) | Founder decision A27 (27 Oct 2026). The watchOS target `EquineSyncWatch` (`frontend/ios/App/EquineSyncWatch`) asks the paired iPhone (`Voice/WatchBridge.swift`), which calls `GET /api/watch/glance` (overdue and due-now counts, the next task, open horse alerts for management; grooms see their own tasks) and `POST /api/watch/acknowledgements` with its own session; the watch holds no sign-in. An acknowledgement records "seen on the watch" and never changes the task or alert: it is never completion, approval, signing, consent or a message. The target is **not embedded** in the iPhone app until the founder registers the app id `com.equinesync.app.watchkitapp` (a test keeps it so); Wear OS and other smartwatches stay deferred (`other_smartwatch`). Not yet verified: a watch build and a run on a device. |
| FF-48-R005 Ride/session drafts and telemetry | **Deferred: future device work** (iOS HealthKit rider health is the initial-launch focus) | No sensor or session capture pipeline exists; `RideGps.jsx` is manual entry. **Founder decisions, 26 Oct 2026:** rider health through iOS HealthKit and an Apple Watch workout session is the initial-launch focus. Horse health data from sensors (`horse_sensor_connection`), other external health sensors such as rider chest straps (`external_health_sensor`), and Android Health Connect (`android_health_connection`) are deferred. Rider heart rate, workouts and calories are the rider's own health data, and possibly a minor's. They need the HealthKit entitlement behind a separate health consent (a guardian's consent for minors) and a legal review of the consent texts. The server half (consent ledger and observation store) is built and dormant behind `AI_FEATURES=rider_health`; see `docs/RIDER_HEALTH.md`. Observations are never clinical judgment or proof that a ride happened. |
| FF-48-R006 Voice/watch note destination review | **Partial (current)** | Pasted voice transcripts go through `draft_extraction` and, after review, the inventory and work-ticket lanes, with voice-origin context and uncertainty shown. iOS dictation now records its capture origin (`capture_origin`). Still missing: the watch origin (R004) and lesson, training, provider, care and invoice destinations, each with its own owner's authority. |
