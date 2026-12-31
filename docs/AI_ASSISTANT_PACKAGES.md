# AI assistant use-case packages: Trainer, Barn Operations, Owner (FF-38-R011)

Approved by the founder on 27 Oct 2026. This is the contract each use case is built against.

## Build status

| Use case | Lane id | Switch (`AI_FEATURES`) | Status |
|---|---|---|---|
| B1 Day plan | `day_plan_summary` | `assistant_day_plan` | Built, dormant (`core/ai_day_plan.py`, `routes/ai_summaries.py`, Today page card) |
| T1 Lesson prep | `lesson_prep_summary` | `assistant_lesson_prep` | Built, dormant (`core/ai_lesson_prep.py`, Lessons page `LessonPrep`) |
| O1 Horse week | `horse_week_summary` | `assistant_horse_week` | Built, dormant (`core/ai_horse_week.py`, owner care page `HorseWeek`). Gate per founder B26c/B26d (correct B26): any paid coverage, either the owner's paid owner plan (`OWNER_TIERS`) or a paid barn or trainer plan at the horse's barn (`HOST_TIERS`; provider plans excluded). Since #708 a trainer plan bills the trainer's private workspace, so it covers owners the trainer hosts there and not an owner a paying trainer invited into a free facility; founder B26e (28 Oct) keeps it that way: "Only owners hosted in the trainer's own workspace are covered." Before switching O1 on in production, run `backend/scripts/billing_pointer_inventory.py`: a pre-#708 facility pointer left on a trainer plan would cover that facility's owners. |
| T2 Training log | `training_log_draft` | `assistant_training_log` | Built, dormant (`core/ai_training_log.py`, `routes/ai_training_log.py`, Training page `TrainingLogDraft`) |
| T3 Owner update draft | `owner_update_draft` | `assistant_owner_update` | Built, dormant (`core/ai_owner_update_draft.py`, horse Updates composer `HorseOwnerUpdates`) |
| T4 Lesson schedule | `lesson_schedule_proposal` | `assistant_lesson_schedule` | Built, dormant (`core/schedule_change_proposals.py` apply and options, `core/lesson_conflicts.py`, Lessons page `ScheduleChangeProposalPanel`) |
| FF-16-R003 Practice checklist draft | `lesson_checklist_draft` | `assistant_practice_checklist`, plus `TRAINING_FEATURES=practice` | Built, dormant (`core/ai_practice_checklist.py`, Lessons page `PracticeChecklistDraft`). Founder C88, 4 Nov 2026. The trainer picks what is sent; up to eight items, each citing its records, and a saved item keeps its citations for tracing (staff only); nothing reaches a rider until the trainer edits and confirms. Riders and guardians see a confirmed item on My Lessons with the note "AI assisted. Trainer confirmed.", set in `core/practice_assignments.AI_NOTE`; the family API (`GET /my-practice/{rider_id}` and a lesson's preparation read) carries the same note, and staff see the citations on Practice lists |
| B4 Feed and turnout changes | `shift_changes_summary` | `assistant_shift_changes` | Built, dormant (`core/ai_shift_changes.py`, Today page card). Barn managers and admins. Lists only recorded changes since the start of yesterday (care-plan versions, profile edits, meal switches, turnout and stall plan changes); a fixed notice names the edits that keep no history. |
| B3 Incident report draft | `incident_report_draft` | `assistant_incident_draft` | Built, dormant (`core/ai_incident_draft.py`, `routes/ai_incident_draft.py`, Incidents page `IncidentDraft`) |
| O2 Owner message draft | `owner_message_draft` | `assistant_owner_message` | Built, dormant (`core/ai_owner_message.py`, `routes/ai_owner_message.py`, Messaging compose box `OwnerMessageDraft`). O2 coverage = O1 (FD 31 Oct 13:40Z): the same paid-coverage gate, B26 to B26e. |
| B2 Barn walk notes | `draft_extraction` (source type `barn_walk`), then `work_task_repair` and `inventory_supply` | `assistant_barn_walk` | Built, dormant (`core/ai_barn_walk.py`; AI automation page: walk notes, `BarnWalkCarePanel` and the care editors' `CareObservationQueue`). Replaces the Staff Barn Walk family (B24). Care observations are proposals until a care editor records them (lead, 31 Oct 2026); Care's matrix row `ai_barn_walk_care_observation`. |

Every summary kind runs on the shared cited-summary module (`core/ai_cited_summaries.py`):
- Source type `cited_summary`; routes `/api/ai/summaries/{kind}/...`.
- The server collects only records the reader's own routes allow.
- The model gets no tools. A point that cites no supplied record is dropped and counted.
- Nothing is saved, sent or changed.
- The generic draft-job routes hide these jobs, as they hide shift briefings.

**Summaries about one record** (T1, and later O1) take its id as the `subject`. It is part of the source version, the stored original and the replay check, so one lesson's request id cannot return another's note, and losing access to the subject hides the summary.

**O1 notes:**
- A horse owner, about a horse they own (the owner-updates rule), with paid coverage: their own paid owner plan or a paid barn or trainer plan at the horse's barn (B26c/B26d, see the table).
- Last seven barn days of: training shared with owners (the owner projection), published owner-facing updates, the owner-safe health sections of the horse ledger's owner summary (vet visit titles, active medications, open injuries, wellness status without any score), and documents added (title, kind, dates; the files are not read).
- Founder B25: every summary carries the notice that it does not interpret the vet and is not medical advice, and each point drawn from a health record says so beside it.
- The owner is not barn staff, so no young rider's name is sent (the shared `core/ai_minor_names.py`, as T1).

**T1 notes:**
- Only the trainer who teaches the lesson, or covers for its trainer (the `/lessons` rule), may ask.
- No name of any rider in the barn who is not known to be an adult (`training_event_guardians.adult_rider_ids`) is sent: whole names and their parts (split on spaces, hyphens, apostrophes, dots, commas, quotes, brackets and interpuncts, matched case- and accent-insensitively, including letters such as ł and ø) become "the rider" in every text value and label, before any text is shortened. This is founder B21 applied barn-wide, so a name in another rider's note, a stall-rest reason or a task title cannot slip through. A rider called Will or May can turn an ordinary word into "the rider"; the prompt tells the model so.
- A horse's name that contains a withheld word is sent as "the horse", whole, where a record field gives it (`core/ai_minor_names.horse_name_sent`) and in the titles the app writes from that field: a feed task's ("Morning feed · …") and a board move's charge ("Board, …"). The captions of the horse's week and the lesson summary still show the reader the real name: it comes back as `shown`, which is not part of what is sent or stored with the summary. In typed text a horse's name is withheld like any other word.
- In scripts written without spaces (Chinese, Japanese, Korean, Thai and others) a name of two or more characters is matched inside a word, because a particle follows it directly (花子さん, 지수가); an unspaced Han or Hangul name of three to six syllables is also split into a family and a given name. A one-character name part (花) matches only as a whole word, so 花火 is left alone, except when a personal honorific follows it directly (ちゃん, さん, くん, 君, 様, さま, 先生, 씨, 님, 양, 군, and katakana チャン, サン, クン, サマ): then both are withheld (lead's B21 call, 31 Oct). The parts this applies to are a one-character part written on its own (花, or 수 in 김 수), the first and last characters of a whole two- or three-character Han name written without a space (王先生 for 王明 or 王小明, 花ちゃん for 山田花; never 子, so お子さん is left alone), and the family name of a three-syllable Hangul name written without a space (김씨 for 김지수).
  - Known gaps: a one-character name followed by an ordinary particle and no honorific (花が来た); a Korean honorific written after a space (김 씨); a one-character Han name inside a part mixing scripts (花 of 花Smith).
  - Accepted over-redaction, which fails safe: a Korean given name also hides the words built on it (지수 in 주가 지수), and a one-character part before an honorific can hide part of a word (수 in 교수님 for a rider named 김 수, 王 in 王様, 山 in 山さん for a rider named 山田花, 이 in 날이군요 for a rider whose family name is 이).
- A young rider's name is also withheld under the names their linked records carry (lead, 3 Nov 2026, after the AI provider comparison showed a nickname leaking). All are read through the rider's student profile in this barn, and only when the rider links one: the student profile's display name; the rider's own account, linked either way or by an older link field, and its rider profile (preferred and stored full name); and the minor's name a guardian typed on their minor-rider intake. A guardian's typed name counts for each young rider in this barn that the guardian has a link to, since the intake does not say which one it means. A link that has ended still counts, so a guardian who deletes their account leaves the child's name withheld. A deleted account's own name is the placeholder the deletion wrote, so it is not taken as a name. A deletion clears the names typed on a rider's profile and the child's name on a guardian's, except one that is all that keeps a young rider's name withheld: in some barn the linked rider is not known to be an adult, and the rider record and student profile there would not withhold everything it does (`only_record_of_a_name`). In doubt it stays. A linked student profile that no rider record names counts by its own age, because the barn can link it again, but its names do not count for another child, because nothing withholds them until then. The same name written another way (with a space, or only with an honorific) can withhold less, so it does not always count. A guardian's form does not say which child it means, so the records of a grown-up child do not count for a younger one. The hourly clean-up asks again, and clears the name once the barn's records have it or the rider is known to be an adult. A name cleared that way is not withheld again if the barn's records, ages or links later change so that they no longer withhold it (founder, 16 Dec 2026).
  - Riders and guardians type some of these, so each value is split at anything that is not a letter or a mark, in its own and its folded form, as the redactor reads names (a digit, "_", "/", "!", an emoji or a fullwidth bracket ends a part; vowel signs and accents stay with their letters), and only its name parts are kept. Dropped: a lone letter outside scripts written without spaces (an initial, or the "s" of "Tommy's"); ordinary words ("the", "kid", "age", "beginner", "daughter", "Jr" and the like); and any word of the barn's horse names. So "Emma (age 13)" gives "Emma", "Ava13" and "Pip/Pippa" give the names, "the kid" gives nothing, "pip" stays (case is not a test), and a nickname that is also a horse's name is left alone. What is kept then goes through the redactor exactly like the rider record's own names.
  - Coverage limits: a young student profile that no rider row links is not covered, because the list starts from rider rows. A linked name that is one of these ordinary words ("An", "My", "Son", "Junior") or a word of any horse's name in the barn ("Charlie" when a horse is called Charlie) is not taken from the linked records, though the rider record's own names are still withheld in full. A typed name that is also an everyday word ("May", "Will") is withheld wherever that word appears, as for the rider record's own names; words typed in a script without spaces are not filtered for ordinary words, so a guardian's "うちの子" ("our child") or the 歳 of "花子5歳" (where it stands alone as a word) is withheld too, and other lower-case words typed into the field ("rides" in "Emma rides Tuesdays") are withheld barn-wide; both fail safe.
  - Indexes: `users.student_profile_id` is indexed at startup (`users_student_profile_id`); `rider_profiles.user_id` and `guardian_minor_rider_profiles.guardian_user_id` have the profile save path's unique `recovery_profile_owner` index, now also made at startup (`core/minor_safety.ensure_guardian_minor_safeguarding_indexes`). If legacy profiles share or lack an owner key, the unique index cannot be built: startup logs an error and carries on, and that lookup stays unindexed until they are fixed.
- Every draft's instruction also tells the model that "the rider" marks a withheld name: never fill it in, and never repeat a name, nickname or initials the source gives for that rider (`services/ai_draft_extractor.draft_system_instruction`). In the synthetic comparison a nickname that no record held ("Pip") was repeated in 2 of 2 runs by gpt-4.1-mini and by Claude Haiku 5.5 before this line, and in 0 of 5 after.
  - Known limit: a nickname or other name that appears in none of the rider's records can only be stopped by that instruction, which a model may still not follow. Drafts stay human-reviewed.
- Names are withheld for every draft (lead, 4 Nov 2026). One route reaches the provider, `routes/ai_assistant._create_draft_job`, and a test fails if anything else calls the extractor. The route masks everything typed or uploaded as text, including typed JSON, with no exemptions, so a new lane is covered without asking. The lanes in `core/ai_minor_names.LANE_MASKED` mask their own fields instead, because they know which are ids and which they read back; the route refuses those source types without the lane's own context, so nothing typed can claim one. Text too long once withheld is refused, never cut.
  - A lane masks with `withheld_fields`, which leaves ids, hashes and versions alone so citations still resolve, and it masks before dumping JSON, since an escaped newline hides the name after it.
  - A cap on text not masked yet, such as a field a staff screen also shows, uses `shorten`, which never cuts a word. A label holding a stored date uses `day`, which takes the date and nothing else.
  - What staff read: the briefing, equipment and care `/context` screens and current care review quotations show the record. Agreement explanations quote the stored paragraphs. A summary or briefing's own read-back, and the day plan's source list, show what was sent, with "the rider" in place of a name.
  - Agreement paragraphs leave a short list of document words alone in lower case (`DOCUMENT_WORDS`: "will", "may"), so a rider called Will does not rewrite the agreement; the reader's question is masked in full.
  - Uploaded text is read in its own encoding (a byte-order mark, then UTF-8, then cp1252) and sent as UTF-8. The stored file stays as uploaded.
  - Known limit: an uploaded photo or PDF is sent as it is, and so is the text taken from a PDF. Only its typed instructions can be withheld, so a name written on the document reaches the provider, and only the instruction above stands against the model repeating it.
  - Known limit: a name run into another word with no separator ("MiaLowe", "mialowe@example.com"), and look-alike letters from another alphabet (a Cyrillic "і" in "Mіa"), are not matched. Text in a script written without spaces, or a single run with nothing to stop at, can still be cut inside a word by a cap taken before masking.
  - Known limit: an ordinary word that is a young rider's name ("Will", "May", "Do") is masked in typed text, as ever. On the care follow-up that can reach the route's fixed instruction, because the whole prompt is masked there.
  - A retry with the same key after a new young rider joins can be refused as different input, because the masked text changed. Nothing is sent twice.
- The trainer's earlier lessons with the rider (focus and notes) serve as progress notes.
- The horse's lessons with other riders show only the date and focus.

**T2 notes:**
- Only a trainer who may write training records, for a horse they may read (the `POST /training` horse filter), may ask. The horse is the one the trainer chose; the model never picks it.
- What is sent: the trainer's words (typed, or marked as on-device dictation) and the horse's name, with the name of every rider in the barn not known to be an adult replaced by "the rider" (as T1). The stored original is the redacted text.
- What comes back fills only date, discipline, exercises, notes and homework. A date is kept only if it is a real date in the last 60 days up to the barn's today. `owner_visible`, rating, safety stop and suitability are never drafted; the trainer saves the form with the existing button.
- One request id per set of words: a lost answer is retried with the same id and returns the same draft; a reused id with other words is refused. The generic draft route cannot create one.

**T3 notes:**
- Only a trainer who may author owner updates (`owner_update:create`), for a horse they may read, may ask. Sources are their own and covered sessions for that horse (the T1 rule), marked owner-visible, from the last seven barn-local days up to today, with only the fields the owner already sees on the shared ledger (`owner_training_summary`: date, discipline, exercises, homework, trainer). Private notes, ratings, safety stops and suitability are never read.
- Lessons carry no owner-visible mark, so none are read (the package's "nothing not marked owner-visible" rule). A young rider's name becomes "the rider".
- Nothing is written by the summary. "Use as the Update Text" puts the cited points in the composer; the trainer edits and saves a draft with the existing button. Sensitive updates still need a second approver, unchanged.

**T4 notes:**
- It builds on the reviewed schedule proposal (FF-15-R009): the model's schedule candidate is evidence, and the trainer's reviewed date, time, length, arena and reason are what is held.
- **Apply** (`GET`/`POST /api/lesson-change-proposals/{id}/apply`): only the trainer who teaches the lesson (`effective_participants`, so not a covering trainer and not after a substitute takes it over), only for a held proposal, with one confirmation bound to the current context version. Inside the apply the whole context is rechecked: guardian rules, arena bookings and the trainer's, horse's and rider's recorded lessons and sessions (`core/lesson_conflicts.recheck`, shared with the proposal review so Training can adopt it for `/reschedule`). Any blocker is a 409 `schedule_conflict_review_required` naming it; there is no override. The proposal is claimed before the move, so a second press cannot move the lesson twice, and a replay with the same context version returns the first result. Whether the proposal moved its lesson is read from the lesson's own reschedule history: a failure after the move leaves the proposal applied, never held again; an interrupted claim is finished if the lesson moved, or released after five minutes if it did not. A proposed time that has passed, or a local time that does not exist on a clock-change day, is refused, and a changed AI output needs a fresh review.
- **Reserved decision, explicit exception.** A schedule change is reserved for every AI lane (FF-38-R009). `core/ai_lanes.RESERVED_EXCEPTIONS` names the one exception: `lesson_schedule_proposal` may reach `schedule_change`, only through the teaching trainer's `confirm_apply` after the recheck. Each lane declares `reaches_reserved`; the registry test pins the table, so any widening fails it.
- The arena recheck leaves out the lesson's own booking at its current time (`data.lesson_id` and `data.lesson_start`, the link `core/lesson_arena` reads), so a lesson never conflicts with itself; a booking linked at another start still counts.
- The move is the scheduling route's own compare-and-set write (`_move_lesson`, shared with `/lessons/{id}/reschedule`). The reschedule history, the lesson event and the audit entry record the basis `ai_proposed_trainer_applied` with the proposal, job, output and context versions. The arena booking is not moved and nothing is sent.
- **Other times** (`GET .../{id}/options`, founder B22): up to three, from the trainer's own published openings over the next two weeks (`core/lesson_openings.occurrence`: the date runs, no blackout, no standing commitment holds it, the trainer has no other lesson then, notice respected), each passed through the same recheck with no blocker. At most forty occurrences are read and twelve fully rechecked per request, one option per date and time, and only for a held proposal. An option is a ready selection the trainer confirms as a new proposal and then applies; choosing one never moves anything. A plain suggested message lists the times for the trainer to edit and send from Messages; this path sends nothing.

**B2 notes:**
- Only barn staff (the official-save roles: admin, barn owner, barn manager, trainer, groom, working student) may walk. The notes are typed or dictated text; a file cannot be a walk.
- What is sent: the person's own walk notes, with the name of every rider in the barn not known to be an adult replaced by "the rider" before anything is hashed, stored or sent, in a workflow's command as well as the draft job. Nothing else is read.
- What comes back is one candidate per item. Work tickets and inventory notes go to the existing review lanes and are saved item by item with the existing official-save buttons, in one workflow from one walk. A ticket is always open, and an inventory quantity starts unknown unless the reviewer verifies it (as for a photo or invoice). The model never chooses a horse, marks a task done, or drafts a care-plan, medication or incident change.
- A care observation is a staff proposal, not a care record (lead, 31 Oct 2026). The person chooses the horse (one they may read) and sends the exact quoted words, which must be a passage of the kept notes. A care editor for that horse (admin or barn manager, the ledger's mutator gate; barn owners are out because the ledger's daily-check roles exclude them) records it, choosing whether it is fine or needs attention (no default: "needs attention" raises an owner-visible alert), through the same daily-check writer as every other check, or dismisses it with a reason. Recording never completes or advances a task. Only a recorded observation reaches the daily-care log, any alert and, under the founder's 31 Oct transparency rule, the owner's view. Pending and dismissed proposals are kept for staff only (the sender sees their own; editors see the barn's), with who dismissed one and why, and no owner view, digest or AI context reads them.
- Retries: a draft follows the draft lane's request ids. One observation is sent for one horse once; sending it again answers with the same proposal. Recording or dismissing checks the proposal's version, and recording again answers with the same check.

**B3 notes:**
- Only barn staff (the official-save roles: admin, barn owner, barn manager, trainer, groom, working student) may ask. A horse is optional; when chosen it must be one they may read, and the model never picks one.
- What is sent: the person's description (typed, or marked as on-device dictation) and the chosen horse's name, with the name of every rider in the barn not known to be an adult replaced by "the rider" before sending or storing (founder's must-never). Only the redacted words are hashed.
- What comes back fills only type (one of the form's types), title, when and a factual description of what, where and who. "When" is in the device's time zone, as the form's date-time field reads it: the device sends its local now (refused unless it is a real current wall clock somewhere), and only an exact time from the week before it, not after it, is kept. A medication error or loose horse is never filled as the type, because the server requires their own facts; it comes back as a suggestion and the message asks the person to choose the type and fill them in. Severity stays the person's own choice (the form keeps its default), and follow-up, escalation, and the medication-error and loose-horse facts are never drafted. Nothing is saved or sent until the person submits; escalation stays on the existing route.
- Retries and replays follow T2: one request id per description, kept for a running or unknown outcome. The generic draft route cannot create one.

**O2 notes:**
- Only a horse owner with paid coverage may ask. Coverage is O1's rule unchanged (`core/ai_horse_week.paid_coverage`, B26 to B26e): O2 coverage = O1 (FD 31 Oct 13:40Z). A horse is optional; when chosen it must be one they own (O1's owner rule), and the model never picks one.
- What is sent: the owner's words (typed, or marked as on-device dictation) and the chosen horse's name, with the name of every rider in the barn not known to be an adult replaced by "the rider" (the owner is not barn staff, as O1). Only the redacted words are hashed and stored.
- What comes back fills only the compose box's subject and message. Recipients, visibility and care recipients are never drafted, and the prompt forbids promising payment or giving consent for the owner. The text joins the box only while no send is held, adds to what is already written, and sets the subject only when it is empty. The owner chooses who it goes to and sends with the existing button (`compose_message`, with its minor and guardian gates).
- Retries and replays follow T2 and B3.

**B1 notes:**
- Missed care and stall rest are included only for the roles whose routes read them (`routes/care_lifecycle.py` `STAFF`). Since C75 (founder, 3 Nov 2026) that includes the barn owner, who acknowledges misses and manages stall rest.
- "Open work tickets" is left out: the only tickets are AI-saved ones, and no general read route exists for them.

## Founder approval, 27 Oct 2026 (B20–B26)
- **Approved (B20):** T1–T4, B1–B4 and O1–O2. Each ships off, behind its own switch. O3 stays out (G9).
- **The six open questions are answered,** and each row below is amended to match:
  - **B21, T1:** reads the rider's goals and the trainer's progress notes, for riders that trainer teaches. For a minor rider, the name is replaced with "the rider" before anything goes to the provider.
  - **B22, T4:** also produces 2–3 time options the trainer can send to the rider to pick from. Sending stays a human action. A23's one-confirmation apply still holds for the time actually applied.
  - **B23, B1:** barn owners and managers see the whole barn. Grooms see only the tasks assigned to them.
  - **B24, B2:** replaces the Staff Barn Walk family. There is one barn-walk use case, on the existing draft-extraction lanes.
  - **B25, O1:** may summarise vet and provider documents, with a notice that it is not interpreting the vet, plus anything else needed so the reader understands this is not medical advice for their horse. Diagnosis, treatment and health score stay reserved (FF-38-R009).
  - **B26, O1:** Premium only. *Corrected by B26c.*
  - **B26c, O1 (27 Oct, corrects B26):** any paid coverage. "Owners on either paid owner tier, plus owners whose barn is on a paid barn plan. Free owners at a free barn don't get it."
  - **B26d, O1 (27 Oct, refines B26c):** paid trainer plans count too, so an owner invited by a paying trainer is covered like one invited by a paying barn. Provider plans stay excluded.
  - **B26e, O1 (28 Oct):** "Only owners hosted in the trainer's own workspace are covered." An owner a paying trainer invited into a free facility is not.

Founder decision A20 (27 Oct 2026, FF-38-R011): "The AI group drafts use-case packages for Trainer, Barn Operations and Owner, for your approval before any build." The other 13 historical families stay unadmitted. Approval admits only the listed use cases; each then ships dormant behind its own `AI_FEATURES` switch.

## Rules every use case follows

These rules are already enforced for the six admitted lanes (`backend/core/ai_lanes.py`, `docs/AI_LANES_AND_DEVICES.md`). The packages add no exceptions. The in-app AI assistant has one, under "No tools" below.

- **Reads only what the person can already read.**
  - The model is given records fetched through the person's existing route and its checks: role, barn, facility, horse grants, and the minor and guardian rules.
  - There is no wider "AI view" of data.
- **No tools.** The model cannot call routes, search or send. The server collects the inputs, and the model returns text in a fixed shape.
  - The AI drafts keep this rule as built.
  - The in-app AI assistant is the one exception (FD-2026-12-18-01, 18 Dec 2026, `docs/FOUNDER_DECISIONS_2026-12-18.md`). Its model may call only tools on a fixed list. Each tool is an existing route run as the signed-in person, with that route's own checks. A tool that would change anything only proposes; the change happens when the person confirms on a card the server writes, inside `audit.required_action`. Every other rule in this section still applies to it.
- **Output is a draft.**
  - Every effect goes through a person pressing an existing button on an existing route, with that route's own checks.
  - The AI saves nothing official by itself.
- **Every point cites its source records.** A sentence with no citation is dropped, not shown.
- **Reserved, never made or recorded by AI (FF-38-R008, R009):**
  - diagnosis;
  - a treatment or dose change;
  - safeguarding adjudication;
  - identity or ownership resolution;
  - a legal act or liability decision;
  - a payment or debt decision;
  - a settlement decision;
  - an adverse action;
  - a message send;
  - an access-control change;
  - a schedule change;
  - a health score.
- **Provider and budget:**
  - The same provider guard as today: refusal if not configured, a daily budget per barn, and an untrusted-content instruction.
  - Provenance is recorded on whatever a person later saves ("AI-drafted, reviewed by …", FF-38 review provenance).
- **Minors:** a minor's name, health or messages are never sent to the provider unless the reader is that minor's authorised guardian or barn staff with the existing grant. No guardian package is proposed.

Each row gives: who asks, what is read, the output, who reviews it, the only permitted effect, and what it must never do.

---

## Package T: Trainer

| # | Use case | Who | Reads | Output | Reviewer | Permitted effect | Never |
|---|---|---|---|---|---|---|---|
| T1 | **Lesson prep note**: "What should I know before my 4 p.m.?" | Trainer who owns or covers the lesson | That lesson; the horse's last 5 training logs and lessons; open care flags the trainer can read (stall rest, medication due); **(B21)** the rider's goals and this trainer's progress notes, for riders the trainer teaches. A minor rider's name is replaced with "the rider" before sending. | A private prep note: 3–6 points, each citing a record | The trainer | None. Private and not stored after 7 days. | Judge a horse fit or unfit; comment on medical matters beyond quoting the record |
| T2 | **Training log from dictation**: "Flatwork 40 min, worked on transitions…" | Trainer | The trainer's own words (typed, or Apple on-device dictation once FF-48-R002 capture ships); the horse's name | A training-log draft in the `POST /training` text fields: date, discipline, exercises, notes, homework (the dictated length goes in notes). Owner sharing is **off**. | The trainer | Pre-fills the training form. The trainer saves it, and the existing `owner_visible` switch stays a separate deliberate choice. | Set `owner_visible`, `rating`, `safety_stop` or `suitability_status` (trainer judgements); invent a horse |
| T3 | **Owner update draft** from the week's logs | Trainer | The trainer's `owner_visible` training logs and lessons for that horse in the period | An owner-update draft in plain language, each sentence citing a log | The trainer. Sensitive updates still need a second approver (`owner_updates.py:318–334`, unchanged). | Creates a draft in `/owner-updates`. Sending is the existing button. | Send; include anything not marked owner-visible; describe health beyond the logged words |
| T4 | **Lesson schedule proposal** (founder A23, FF-15-R009) | Trainer who owns the lesson | The trainer's lessons and availability, arena bookings they can see, and the rider's existing bookings | A proposed time or move, listing every conflict found. **(B22)** Also 2–3 time options the trainer may send to the rider through the normal message path. | The trainer, with one confirmation. The trainer also presses send on any options. | Applied through the normal scheduling route, with conflicts rechecked at apply time. Recorded as "AI-proposed, trainer-applied". | Apply without the confirmation; move another trainer's lesson; touch a minor's booking that the guardian rules hold. This replaces the G9 "scheduling assistance" design for this one case only. |


---

## Package B: Barn Operations

Who: barn owner, barn manager and admin unless a row says otherwise. Grooms and working students only where shown.

| # | Use case | Who | Reads | Output | Reviewer | Permitted effect | Never |
|---|---|---|---|---|---|---|---|
| B1 | **Day plan summary**: "What needs attention today?" | **(B23)** Barn owner and manager: the whole barn. Grooms: only the tasks assigned to them. | Today's tasks (`/tasks/today`), missed care, stall rest, medications due, open work tickets, and today's handoffs | A ranked list of points, each linking to its task or record. Nothing is ranked by health judgement. | The reader | None. Private. | Re-prioritise or reassign tasks; mark anything done; score a horse |
| B2 | **Barn walk notes to tickets** **(B24: replaces the Staff Barn Walk family)** | Barn staff (all `AI_OFFICIAL_SAVE_ALLOWED_ROLES`) | The person's own typed or dictated walk notes | Proposed work tickets, inventory notes and care observations, one per item. Uses the existing `draft_extraction`, then `work_task_repair` and `inventory_supply`. | The person, item by item | The existing official-save buttons. A care observation becomes a draft note for a care editor. | Create a care-plan change, medication change or incident by itself; call any item done |
| B3 | **Incident report draft** from a description | Barn staff | The person's description, the horse and location they name | A draft in the `/incidents` fields: what, where, when, horses and people involved | The person filing. Escalation and notifications stay on the existing route. | Pre-fills the incident form. The person submits it. | Decide severity or blame; notify anyone; name a minor in the description sent to the provider |
| B4 | **Feed and turnout change summary** for a shift | Barn manager | Feed-plan versions and turnout plans changed since the last shift | A plain-language "what changed since yesterday" list, citing each version | The manager | None. Private. They may paste it into a handoff. | Change a feed plan or turnout; give feeding advice |


---

## Package O: Owner

Who: horse owners, for horses they hold an owner grant on. Riders and guardians are not included (see the minors rule above).

| # | Use case | Who | Reads | Output | Reviewer | Permitted effect | Never |
|---|---|---|---|---|---|---|---|
| O1 | **"How was Juniper's week?"** | Horse owner with **any paid coverage (B26c/B26d)**: own paid owner plan or a paid barn or trainer plan | Only what the owner already sees: owner-visible training logs, approved owner updates, the owner's horse documents, and care entries shared with owners | A short summary, each sentence citing a record. "No records this week" when there are none. | The owner (reader) | None. Read-only. | Fill gaps with guesses; diagnose, suggest treatment or give a health opinion or score (FF-38-R009); show anything the owner cannot open. **(B25)** Vet and provider documents may be summarised, always with the not-medical-advice notice. |
| O2 | **Message draft to the trainer or barn** | Horse owner | The owner's own words and the horse's name | A message draft in the owner's voice | The owner | Pre-fills the compose box. The owner sends with the existing button (`compose_message`, with the same minor and guardian gates). | Send; add recipients; promise payment or consent for the owner |
| O3 | **Invoice line explanation** | — | — | — | — | **Not proposed.** This is the G9 "financial summary explanation" design, which needs Finance's evidence binding. | — |


---

## What approval unlocks, and what it does not

- **Each approved row gets:**
  - its own lane record (the task, data, tools, output, reviewer and effect contract) in `ai_lanes.py`;
  - a test that its effect is not on the reserved list;
  - its own switch.
- **Release:** off by default, then staging with the UAT accounts. Production only on your switch.
- **What stays unchanged:** the other 13 families stay unadmitted. Rider, Guardian, Document Intelligence, Horse Intelligence and the rest still need their own packages.
- **Effort, roughly (one engineer):**
  - T1 + B1 + O1 (read-only summaries on one shared pipeline): about 1 week.
  - T2, T3 and B3 (draft pre-fills): about 1 week.
  - T4 (scheduling apply with conflict recheck): about 1–1.5 weeks with Training.
  - B2 is mostly built (the existing lanes).
