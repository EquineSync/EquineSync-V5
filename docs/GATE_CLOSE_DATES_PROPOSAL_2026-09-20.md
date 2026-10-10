# G2 to G7 close dates: engineering's proposal (FD-2026-09-20-26)

**Accepted by the founder on 10 October 2026 (FD-2026-10-10-55)**, with one amendment: G4 starts at once, in parallel with G1's close-out. The dates below are the plan of record.

Status: proposed 20 September 2026 for the founder's decision; nothing here is a commitment until accepted and written into the Flight Plan. Inputs: the Flight Plan's gate criteria (19 Sep update), the 20 Sep decisions package (`docs/FOUNDER_DECISIONS_2026-09-20.md`), the G1 completion plan, and one engineering session plus Cowork and the founder as the whole team.

## The constraints the dates sit inside

- **G1 closes the week of 2 to 6 November** (FD-2026-09-20-05), with the additions of D4 (queued retry with dedupe), A9 (owner horse documents), A10 (Stead) and A11 to A17 (the WS-C fails). The close holds if WS-E stays at 24 rows; the mid-October checkpoint says otherwise in writing.
- **The pilot opens only when G1 to G7 are closed or deferred in writing** (FD-2026-09-20-26), including the B1 to B7 live activations after the 2 October freeze. G6 is live before the pilot. G4 and G5 builds precede the pilot as before.
- **The cohort is three facilities** (FD-2026-09-20-17), which is also the "3 to 5 signed paying pilot customers" G7 asks for before G8.
- **One engineering session.** Two gates cannot be built in the same week at full width; the dates below serialize the build work and let founder-side work (marketing, hiring, counsel) run alongside.

## Proposed close dates

| Gate | What still closes it (from the plan's exit criteria and the 20 Sep revisions) | Engineering | Founder or Cowork | Proposed close | Depends on |
| --- | --- | --- | --- | --- | --- |
| **G1** Core functionality | Per `docs/G1_COMPLETION_PLAN.md`: D4, A9, A10, A11 to A17, WS-E 24 rows, SMS on A2P, activations B1 to B7 in order after the freeze | 6 weeks | founder proofs per activation | **6 Nov** (decided) | A2P approval; cohort provider not required (FD-2026-09-19-01) |
| **G2** Admin command center | The single-screen account health view (usage, billing state, support history, facility status); the feature-health view (which features are used, by whom); flagging of legacy name-only staff and rider records; the F-5 stuck-webhook count fix. The dunning view is done. | 1 week | none | **13 Nov** | G1 close (shared session) |
| **G3** Exceptional UX/UI | The signup wizard's real Checkout step; branded loading and empty states; the one-thumb, tap-target and safe-area mobile-web audit; EquineSync Stead functional before the pilot (FD-2026-09-20-09, options note delivered); the F-8 concierge percentage fix; the usability pass with 3 to 5 real barn staff or owners on the five daily workflows | 1.5 weeks build, then the pass | founder recruits the pass participants from the cohort facilities; the pass runs on production in read-only walk-throughs the week of 17 Nov | **21 Nov** | G2 close; Stead answers from the founder by 10 Oct so the build lands inside G1's window |
| **G4** Native mobile pilot | iOS and Android build, launch and pass the native smoke path (login, role landing, dashboard, Horse Ledger, logout); the native privacy and route-guard checklist; the founder's on-device push proof (A7); smartwatch classified (done: parallel readiness, FD-2026-09-20-10) | 1 week | founder's device proof on TestFlight and the Play internal track | **21 Nov**, in parallel with the G3 pass | G1 and G3 stable; the RF16 Capacitor shell already built |
| **G5** Store submission and distribution | TestFlight and Play internal builds are what the pilot runs on, so the pilot-relevant half closes with G4. "Both apps live or in final store review" with the privacy labels, Data Safety answers, support and deletion URLs and the store billing policy filed is store-review latency the team does not control. | 0.5 week for the filings | founder files; review latency | **Internal distribution 21 Nov; store-live written deferral to G8** (FD-2026-09-20-25 template) unless review completes before the pilot opens | G4 |
| **G6** Marketing engine | Imagery rights and safeguarding checklist in place before G6 starts (FD-2026-09-20-22, P0); Instagram and Facebook at sustained cadence with LinkedIn active (FD-2026-09-20-23); the landing page leading with the built trust differentiators; the lead-capture flow on the public site; first case-study content, which can only come from the pilot itself | 2 days for the lead-capture flow, 2 days for the landing-page trust section | founder and the part-time content contractor; checklist by Cowork before any imagery is shot | **21 Nov**, live before the pilot; the case-study criterion moves to G8 by written deferral | checklist approved by 15 Oct; contractor engaged by 1 Nov |
| **G7** Client acquisition and revenue operations | A working pipeline in the smallest CRM chosen on capability (FD-2026-09-20-24); at least 10 barns in active conversation and 3 to 5 signed paying pilot customers before G8 (the cohort meets the signed count); a documented CAC and LTV assumption; the onboarding funnel instrumented | 2 days for funnel instrumentation | founder: CRM chosen and populated, the conversations, the CAC and LTV note | **28 Nov** for tooling and instrumentation; the 10-conversation count is a G8 criterion, deferred in writing if short at pilot open | G6 lead capture |

## What the dates mean downstream

| Milestone | Proposed | Reason |
| --- | --- | --- |
| B1 to B7 live activations | 6 to 31 October, one surface per step on the founder's go after the 2 Oct freeze | each waits on its own proof, not a date |
| Mid-October checkpoint | 16 Oct | G1 close confirmed or a slip reported with the written-deferral option |
| G2 to G7 closed or deferred in writing | 28 Nov | the last of the dates above |
| Pilot opens | **week of 1 December**, three weeks | FD-2026-09-20-26; the package's "early to mid November" assumed G2 to G7 needed no build time after G1, which the criteria above do not support |
| Pilot closes | 19 December | three weeks from 1 December |
| Close-of-pilot review | week of 5 January 2027 | the holiday fortnight is not a week to review evidence or ask a barn for it |
| Hard launch (G8) | **mid-January 2027**, on the founder's signed GO | after the review and any written deferrals; the package's "earliest December" remains possible only if the pilot opens in mid-November, which needs G2 to G7 deferred rather than closed |

## The two ways to pull the pilot forward, if the founder wants November

1. **Defer G2 and the G3 usability pass in writing** at pilot open (FD-2026-09-20-25 template): the admin account-health screen and the feature-health view are useful to the team, not to a pilot barn, and the usability pass can run during the pilot's first week. That brings G2 to G7 closed or deferred to 14 November and the pilot to the week of 17 November, hard launch late December at the earliest, with the holiday-fortnight review problem intact.
2. **Accept the dates above.** Every gate closes on its own criteria, the review happens in a working week, and January launch follows.

Engineering recommends option 2. The pilot is the first time real barns use the platform for real work; opening it with two gates deferred to save a fortnight trades evidence for calendar.

## What this proposal does not do

It does not change any decided date (G1's close, the freeze, the activation order), does not authorize any deferral (each is the founder's, in writing, at pilot open), and does not set the pilot open date, which FD-2026-09-20-17 leaves TBD until G1 to G7 are closed or deferred.
