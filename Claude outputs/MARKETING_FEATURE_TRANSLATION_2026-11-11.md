# Feature translation for marketing — all 48 families

Written 2026-11-11T07:03Z. Corrected 2026-11-12 after an independent review of
commit 3fa69c3c; the corrections are listed at the end.

Source: `Claude outputs/handoff-2026-11-05/shared-notes/audit/Feature_Audit_20261024_Revision_1_requirements.json`
(11 groups, 48 families, 472 requirements, audit dated 24 Oct 2026). That file is a
local working file and is not tracked in this repository, so a reader of this
document alone cannot open it.

**Operating assumption** (founder, 11 Nov 2026): everything in the build plan is
treated as live and available. Nothing here is hedged for promotion state.

**What this document is.** The left column is how a feature is named today — precise,
and unusable in front of a customer. The right column is what a person gets. Nothing
in the right column was meant to be invented: each line paraphrases the requirement
titles in that family. A paraphrase rounds things off, and independent reviews
found rows that said more than their requirement does. Those rows are corrected
and listed at the end. Rows not listed there have not all been compared with the
requirement text, so compare a row with its requirement before it becomes public
copy. Where a family is not something to sell, it says so.

**How to read the right column.** It states the design in the build plan, not what
is switched on today. Several rows describe work that is built behind a switch or
not finished. Absolute wording ("never", "can't", "cannot be switched off") is design
intent: before any such line is used as public copy it needs a
claims-register entry (FF-45-R003), and it must not be written as a guarantee of
an outcome.

**The translation rule.** The current names describe *mechanisms* — how the system
guarantees something. Customers buy the *worry it removes*. "Source-owned order"
is a mechanism; "the barn can't quietly change your vet's dosage" is the worry.

---

## Part 1 — The three promises that run through everything

24 of the 472 requirements are the first two rows below: each is one requirement
repeated in twelve feature families. They should be stated **once**, prominently,
and they are probably the strongest thing you have. The third row is a real
promise too, but it comes from different requirements, named in its row:

| Recorded as | What it means to a person |
|---|---|
| Visible entry and safe return (×12) | Each of these areas has an obvious way in, and a way back out that doesn't lose what you were doing. |
| Interruption, concurrency and exact effects (×12) | If you're interrupted halfway, or two people act at the same time, the result is defined. No silent double-booking, no lost entry, no dose recorded twice. |
| No invented facts (the seven families listed in point 2 under "What this changes about the page") | Where the system doesn't know something, it tells you. It does not fill the gap with a guess. |

The first two repeat in the same twelve families: twelve of the seventeen in three
of the plan's groups, which the audit calls HLC, Care and Facilities. They are
promises about those twelve families, not about every screen in the product.

**Not a promise: "Source gaps and release boundaries" (×12).** A third requirement
also repeats twelve times, and an earlier version of this document translated it
as the third promise. That was wrong. Its text requires each area to show which
actions are unavailable and why, and not to claim a missing design has been
recovered. It is a build-state disclosure, which is exactly what the 11 Nov
direction sets aside for marketing, so it is not something to sell.

In our view people who have used barn software expect the opposite of all three.
That is an opinion for positioning, not a sourced claim, so it is not public copy
as written. On 11 Nov none of the three appeared in customer-facing copy.

---

## Part 2 — The 48 families

### Getting started and your account

| Family | What a person gets |
|---|---|
| FF-05 | Setting up doesn't need a free weekend — stop and come back where you left off. Bring records in whatever form you have: spreadsheets, photos, receipts, screenshots. Photograph a tack room and it itemises what's in it. You see exactly what will be created before anything is created. |
| FF-02 | You're a person, not a role. One account can be an owner at one barn, a trainer at another, and the parent of a rider — without separate logins. A professional's listing is reviewed before it is published, and a credential shows as verified only once it has been checked. Closing your account doesn't erase obligations you still have. |
| FF-03 | Sign in how you prefer. See every device signed into your account and cut any of them off. High-risk actions ask you to confirm with a second factor. Resetting a password never silently restores access someone had revoked. |
| FF-04 | Every invitation states exactly what it grants and for how long. A minor has their own profile; a guardian acts for them without becoming them. A coach's conversation with a young rider always includes the guardian — that cannot be switched off. When access ends it ends, including work already queued. When a rider reaches the age of majority that applies to them, their access is reassessed. |
| FF-43 | Export your own records when you choose. The export lists what it holds and says what was left out and why, because records that also belong to other people, to a horse or to a barn's finances are filtered. Close your account and see exactly what is deleted, what is kept, and why. Photos of you or your child are used only with consent tied to a specific purpose, and you can withdraw it. |
| FF-01 | You land on a home screen built for your role. Search never shows you another barn's information. Switching between barns is complete before anything is shown — never a half-switched state. |

### The horse's record

| Family | What a person gets |
|---|---|
| FF-06 | A record that admits what nobody knows — an unknown birthdate stays unknown instead of being guessed. The horse's passport shows when it was generated and how fresh its sources are. Clinical facts belong to whoever recorded them; anyone else can request a correction, not make one. |
| FF-07 | Owners, custodians, lessees and providers are recorded as distinct relationships, not worked around. You see exactly what you're sharing, with whom and for how long, before you share it; access can be given an end date or left open until you end it. When a horse changes hands, the approved continuity records go with it. |
| FF-12 | Moving a horse in or out is a managed process, not a phone call. Everyone involved sees their own part: readiness before arrival, the first days of settling in, and the handover on the way out. |

### Day-to-day care

| Family | What a person gets |
|---|---|
| FF-08 | Care instructions are structured, not a note in a group chat. Only authorised people can change a plan, every change is dated, and staff acknowledge they've seen it. A care plan can link a vet's order but cannot change a dose or prescribe. |
| FF-09 | Daily care is recorded once and read two ways, by round or location and by horse, so the two views always agree. Turnout and gear are decided in advance. Weather is advice; a person still decides. |
| FF-10 | A vet's medication or treatment order stays theirs. The barn carries it out; it cannot quietly rewrite it. Only qualified people administer. A dose is recorded as given once, and an overlapping entry is held for review. In an emergency the record shows who holds authority to consent, and for what. |
| FF-11 | Ask for something about your horse and it reaches the right person in the right form. Updates you receive have been read by a human first. Wellness observations stay observations — never a diagnosis, never a score. |
| FF-21 | Recurring work shows you what it will create before you commit. Staff claim tasks so two people don't do the same one. Corrections are added, never overwritten. Times are correct across timezones, and work recorded with no signal is marked pending until it syncs. |
| FF-41 | Injuries, incidents and safety concerns have a real channel. A report can interrupt normal care. Some reports reach only safeguarding leads. Biosecurity and evacuation have their own handoffs, and evidence cannot be quietly deleted. |

### Training, lessons and showing

| Family | What a person gets |
|---|---|
| FF-13 | Build a training programme and enrol horses in it. Each day a trainer gets their work queue. Finishing the ride and writing the notes later is a legitimate state, not an error. Owner updates go out when there's something worth saying. |
| FF-14 | Packages, lesson credits and allowances with a ledger the client can see. Credits carry over or pool by rule, not by argument. An existing agreement keeps the pricing mode it was accepted with, fixed or linked. Extra lessons need approval before they're billed. |
| FF-15 | Publish your openings and let clients book. Groups and waitlists work properly. The horse planned and the horse actually ridden are recorded separately. Cover and arena changes keep everyone informed. |
| FF-16 | A rider gets a profile, a practice checklist and somewhere to log their own practice. The trainer responds and tracks progress. Guardians control what's shared and which media is allowed. Assessments compare evidence — the system never invents a score. |
| FF-17 | Shows end to end: entries, ride times, transport, stabling, documents, and a personal itinerary alongside the group one. Each adult sees their own estimated costs, itemised. For minors, entries and changes go through the guardian first. |

### Running a facility

| Family | What a person gets |
|---|---|
| FF-18 | Lay out your facility as it actually is — barns, stalls and paddocks. Occupancy is calculated, not counted by hand. A planned move and a real move are different things. Owners see the approved location details that concern their horse. |
| FF-19 | Arenas and shared spaces have a schedule everyone can see. Each space says whether it is shared or exclusive and how many it holds. Asking is not the same as having it. A space is not booked past its capacity, even when two approvals land at once. |
| FF-20 | Report a broken latch or a hazard and get a real receipt. It enters a queue with someone responsible, and you hear back when it's done. "Repaired" and "safe to use again" are separate decisions. |
| FF-22 | Scheduled hours and hours actually worked are recorded separately, so timesheets match reality. Breaks have evidence. Unfinished work hands off at shift change. Only qualified staff are eligible for certain tasks. When someone leaves, the work doesn't leave with them. |
| FF-23 | Open work can be offered out and claimed — one claim per task. Whoever did it attests to what they did; whoever is responsible reviews it and can ask for clarification. Issues escalate instead of sitting. |
| FF-24 | Feed and medication tracked by item and unit, with lots and expiry dates. What was ordered and what actually arrived are compared. Usage ties to real evidence. Forecasts say how confident they are. Waste is recorded, not hidden. |
| FF-25 | Tack and equipment, where it's stored, and who currently has it. Lending is permissioned and only one person holds an item at a time. Returning it is its own recorded event. A student can be shown the instructions and locations for specific items. |

### Vets, farriers and service businesses

| Family | What a person gets |
|---|---|
| FF-26 | A provider sees only the horses they've been granted, and where to find them. Visits don't need an exact minute. Preparation is checklisted before they arrive; results and follow-ups are recorded per horse. |
| FF-27 | Professionals get a public profile people can find and book, published after review. A credential is shown as verified only when it has been checked; claimed, pending and expired are shown as what they are. Reviews must be backed by evidence of real work. A referral doesn't hand over access to records. Disputes have their own channel. |
| FF-46 | A service business is separate from the person running it. Define your services, publish openings, take enquiries. Recurring arrangements and one-offs both work. Finishing the work and settling the money are separate closes. Complaints have an accountable path. |

### Messages, documents and reports

| Family | What a person gets |
|---|---|
| FF-28 | Messaging that keeps its context. A guardian is always present in a thread involving their child. Reply to a broadcast and it goes privately to the people handling that broadcast (and a minor's guardians); other recipients never see it. You're told honestly whether a message actually reached someone. |
| FF-29 | Notifications distinguish "read this" from "do this". Quiet hours are respected. Only genuinely urgent things become a text message. Formal notices keep proof they were sent. A failed send retries without sending twice. |
| FF-30 | Agreements and signatures from approved templates. You can refuse, or stop part-way, and that is recorded. A guardian signs for a minor while the minor's own assent is captured separately. Every signed document pins the exact version you saw. |
| FF-31 | Real privacy for documents and photos. A draft stays private until you share it. Consent for a photo is tied to a purpose and can be withdrawn — and withdrawing it stops further use and reaches previews and search too, while records that must be kept remain. Removal is described honestly: you're told whether something was unlinked, archived or permanently deleted, and how long backups and legal records are kept. When a horse transfers, the approved continuity records go with it. |
| FF-37 | Reports for every role: feed and care, coaching hours, lessons ridden, turnout intervals, staff, providers, hauling, money. Every number says where it came from, and no confidence score is made up. Export with exactly the scope you chose. |

### Money

| Family | What a person gets |
|---|---|
| FF-32 | A provider starts an invoice only for a horse they have been granted. Prices and the work they came from are captured when the invoice is made, so an old invoice does not change later. Lesson and event charges need accepted coverage or approval and evidence the service happened. AI can assemble draft lines from recorded work; a person issues the invoice. |
| FF-33 | You see the full cost before you pay. Where fees apply, the arithmetic is shown. Money allocated, settled and paid out are three separate visible states. Failures are explicit, never silent. |
| FF-34 | Refunds, credits and adjustments each state what kind they are. An overpayment stays yours. Disputes are categorised and tracked instead of argued over email. |
| FF-35 | One subscription and one source of truth about what you're entitled to. A first subscription that qualifies gets a 14-day trial, and the cases with no trial are stated. If a payment fails, you're told what happens to your account and your data — continuity is defined, not improvised. |
| FF-36 | Estimates before commitments. Shared costs are split between the participating adults by a stated rule. Your budget stays private. Accounting views never overwrite the financial record. |

### Works in the barn

| Family | What a person gets |
|---|---|
| FF-39 | Built for the aisle, not the office. Record work with no signal and it queues, visibly pending, then syncs when you're back. Conflicts resolve by rules specific to what it is. Nothing is recorded twice. Report a phone lost and its sessions are revoked, and you're told plainly that a copy on a phone that stays offline may remain until it next connects. |
| FF-40 | Connect your email, calendar and other tools — and disconnect them. Each connection states which way data flows and which system is authoritative. (Do not write that there is a developer API. `docs/DEVELOPER_API_STATUS.md` says none is offered today, and the plan's own row for one, FF-40-R005, is marked blocked in the audit. The founder should confirm before any such claim.) |

### AI and devices

| Family | What a person gets |
|---|---|
| FF-38 | AI that proposes and never decides. Every suggestion shows its evidence, says what is recorded fact and what is inference, and flags when sources contradict each other. You review the exact version before anything is committed. Some decisions are reserved for people by design: it will not diagnose, change a treatment or a dose, or settle a safeguarding, ownership, legal or payment question on its own. |
| FF-48 | Phone, watch and voice. Dictate a note once you start a capture. A watch can acknowledge a task. Ride sessions record where their data came from. Voice capture starts only when you start it: no always-listening and no wake word. |

---

## Part 3 — The four families not to market

| Family | Why |
|---|---|
| FF-47 | The mascot. Deliberately decorative, suppressed in serious contexts, no behavioural effect. Belongs in the brand story, not the feature list. |
| FF-42 | Platform administration — EquineSync's own admin authorities. Internal. ("Staff" throughout this document means a barn's own people on the platform, never ours.) |
| FF-44 | Monitoring, backups, restore drills, rollback. Internal — though the restore drill is worth a line on a trust or security page. |
| FF-45 | **This is the marketing family itself**: audience paths, price publication, claims-and-evidence review, the lead/demo/pilot progression, testimonials and referrals. It governs this work rather than being sold by it. Read it before the landing page is rebuilt. |

---

## What this changes about the page

Three things fall out of the translation:

1. **The three promises in Part 1 belong at the top.** The first two are 24
   engineering requirements stated nowhere a customer reads. In our view they are
   hard to imitate because they are architectural; that is an opinion for
   positioning, not a claim to publish.

2. **"Never invents, never guesses" is the through-line.** Count the families
   that independently promise it: an unknown stays unknown (FF-06-R001), no health
   score or diagnosis drawn from observations (FF-11-R006), no invented score
   (FF-16-R009), thin evidence said to be thin (FF-24-R007), no made-up confidence
   score (FF-37-R011), an AI that asks when sources are missing or disagree and
   does not diagnose or change a treatment (FF-38-R003, FF-38-R009), and an
   incident report that records what was seen and leaves clinical conclusions to
   a qualified person (FF-41-R001). Seven families, one idea. In a market about
   to be flooded with AI claims, that's a position.

3. **The page's current structure can't hold this.** Five module names cannot carry
   44 sellable families. (The four role cards stay: FF-45-R001 requires four
   audience journeys, as the landing structure document explains.) The organising
   idea needs to be what a person gets — the ten section headings used above, which
   came out of the features themselves rather than being imposed on them.

**Caveat.** The audit is dated 24 October. Group and family counts are stable, but
individual requirements have moved since, and further feature work merged after it.
Refresh before anything goes public.

---

## Corrections made on 12 Nov 2026

An independent review of commit 3fa69c3c found these, and each was checked against
the audit file and the code on `main` before it was changed here:

- **Part 1.** "Source gaps and release boundaries" was translated as "it never
  guesses". Its text is about showing unavailable actions. The promise now cites
  the families that do carry it, and the count is 24 requirements, not 36.
- **FF-03.** "A second factor every time" was wider than the requirement
  (FF-03-R002: high-risk actions request fresh step-up).
- **FF-28.** "Only the sender sees it" was wrong. A reply reaches the broadcast's
  handlers, and a minor's guardians (FF-28-R006, FF-28-R007).
- **FF-31.** "Deleted means deleted" contradicted FF-31-R008 and FF-31-R011 and the
  product's own privacy page, which describe recovery windows, backups and
  seven-year legal records.
- **FF-40.** "There's a developer API" contradicted `docs/DEVELOPER_API_STATUS.md`,
  which says none is offered today.
- **Counts and the role cards.** "Twelve areas" (it is twelve families; the plan
  has eleven groups in all), "nine section headings" (ten), and the role-card
  sentence that the landing structure document had already withdrawn.
- **Opinions marked as opinions.** The two comparisons with other barn software.

A second independent review, of commit 25e370c5, compared more rows with the
requirement text and found these:

- **FF-40 again.** The first correction said a founder decision of 27 Oct 2026
  ruled a developer API out. That file's only founder decision is about hiding
  the generated API description in production. The row now gives the real basis.
- **FF-43.** "Export all of it, any time" contradicted FF-43-R001: an export is
  of permitted personal records, with omissions explained, and "export permission
  is not blanket data ownership".
- **FF-04.** "Turns 18" guessed an age; FF-04-R013 says the applicable threshold.
- **FF-08, FF-38 and the through-line.** No FF-08 requirement mentions
  diagnosis, and FF-38-R009 keeps a health-score concept for later review. The
  requirement that rules out a health score or diagnosis is FF-11-R006. The list
  now has the requirement beside each family.
- **FF-48.** "Never listening in the background" was wider than FF-48-R002, which
  rejects always-listening and wake words; FF-48-R003 lets a capture you started
  continue in the background.
- **FF-09.** Its "two views" are by round or location and by horse (FF-09-R001).
  No FF-09 requirement is about an owner's view.
- **Rounded-off rows** in FF-01, FF-06, FF-10, FF-14, FF-25, FF-31, FF-36 and
  FF-37, each brought back to its requirement's words, and "proven" removed from
  the restore drill in FF-44.

A third independent review, of commit 3e63af26, read the rows the first two had
not sampled and found these:

- **FF-07.** "Every grant has an end date" was false: FF-07-R003 reviews a
  "resolved duration", and the product allows access with no end date that lasts
  until the owner ends it. "Part-ownership" was in no requirement, and "its
  history goes with it" repeated the rounding already corrected in FF-31.
- **FF-32.** "Every line traces back to evidence" was in no requirement. The
  evidence rule covers lesson and event charges (FF-32-R003), and source-linked
  lines are an optional AI draft (FF-32-R004).
- **FF-41 belongs in the through-line.** The second correction said no FF-41
  requirement mentions diagnosis. FF-41-R001 is titled "Report and triage without
  invented diagnosis". It is back in the list, which is seven families again.
- **FF-02 and FF-27.** "Verified" rounded up "reviewed": a listing is published
  after review (FF-27-R001), and only a checked credential is shown as verified
  (FF-02-R003, FF-27-R002).
- **Part 1's scope.** The two repeated requirements cover twelve families in
  three groups, not every part of the app.
- **Rounded-off rows** in FF-17, FF-18, FF-35, FF-38, FF-39 and FF-48, each
  brought back to its requirement's words.

Between them the three reviews looked at every family, though not at every
sentence of every row, so the warning near the top still stands.

A fourth independent review, of commit d970c8f4, passed the document and asked
for these to be tidied:

- **FF-19.** "Two people can never be given the same slot" is wrong for a shared
  arena, which holds several riders. FF-19-R004's promise is never over capacity.
- **FF-10 and Part 1.** "The same dose can't be given twice" stated a physical
  outcome. FF-10-R002 prevents a duplicate record and holds an overlapping entry
  for review. "Farrier" was not in FF-10, which covers medication and treatment
  orders.
- **FF-31.** "Clears previews and search" rounded up "restricts"; governed
  records remain.
- **FF-24.** "Bedding" was in no requirement.
- **Part 1.** The twelve families are named as the audit names their groups, and
  the third promise points at the seven families in point 2, not at five of them.
- **FF-42.** The third correction also changed "a barn's employees" to "a barn's
  own people on the platform" and did not list it.
