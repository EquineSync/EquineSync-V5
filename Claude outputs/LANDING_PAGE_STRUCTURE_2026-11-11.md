# Landing page — proposed structure

Written 2026-11-11T07:23Z. Corrected 2026-11-12 after an independent review of
commit 3fa69c3c; the corrections are listed at the end. Companion to
`MARKETING_FEATURE_TRANSLATION_2026-11-11.md` (PR #1372), which holds the
plain-language version of all 48 families.

This is a record of the page as it stood on 11 Nov and of what was proposed.
Since then PR #1374 proposes a reworked capability matrix and PR #1392 a rebuilt
page. Neither had merged when this was corrected.

Current page: `frontend/src/pages/Landing.jsx`, 776 lines, 7 sections.

---

## What constrains this design

Before proposing anything I read **FF-45**, the build plan's own marketing family.
It is not advice; it is six requirements governing how claims get made. They
decide most of the structure:

| | Rule | Effect on the page |
|---|---|---|
| **R001** | Offer distinct Horse Owner, Trainer/lesson program, facility and professional-provider journeys, each with its current eligible signup or contact route. Self-signup, invited access and pending review must be explicit. Personas grant no private capability. | Four audience paths are **required**. Each must state which route applies. |
| **R002** | Public comparison uses the approved current catalogue version, exact periods and currency, scoped trial rules. Do not resurrect Free/Premium marketing or invented universal discounts. | Pricing is read from the catalogue, never hardcoded. No "Free tier" framing. No invented discounts. |
| **R003** | Every material claim records feature/scope, audience, evidence/build/date, exact proposed copy and approver. Documentary intent, prototype, source code, sandbox, pilot and public availability are **different claim categories**. Approval expires when the evidence changes. | The page needs a **claims register** alongside it. See below. |
| **R004** | A demo uses a labelled synthetic/scoped environment. A demo booking cannot create subscription or production access. | Only offer a "demo" if a labelled synthetic environment exists. Otherwise offer contact. |
| **R005** | Testimonials require permission for the specific person, media, use and audience, plus approved claim language. | **No testimonials section.** The product has a consent record for testimonials (`backend/core/testimonial_consents.py`, behind a switch); nothing in the repository shows whether any permission has been given. Until one exists for a specific person, media, use and audience, there is nothing to publish. |
| **R006** | Pilot records track goals, setup status, issues, observed use, feedback. Scorecards distinguish unmeasured from zero. | Out of scope for the page; relevant once pilots start. |

### A correction to what I said earlier

In the translation document and in PR #1372 I wrote that "four role cards and five
module names cannot carry 44 sellable families." **The four role cards half of that
is wrong.** FF-45-R001 requires four audience journeys, so the role cards are an
obligation, not a weakness.

The real gap is that the page has an audience layer and a module layer and **no
capability layer** — nowhere that says what you actually get. The fix is to add
that layer, not to replace the paths.

---

## The bigger problem: the capability matrix is now wrong in the other direction

`PUBLIC_CAPABILITY_MATRIX` in `frontend/src/lib/businessWorkflow.js` drives the
section headed *"Straight answers about what's ready now, and what still needs
setting up."* Five of its eight rows say some form of "not yet":

| Row | Says | But |
|---|---|---|
| Multi-Facility | "Unavailable — moving between two barns in one account is not available yet" | **Live.** Multi-barn sign-in went live at promotion 64 (`docs/V5_PRODUCTION_CUTOVER_PLAN.md`); `active_barn` logic is in `backend/core/auth.py` and `backend/routes/auth.py` |
| Data Export & Portability | "Not yet available — downloading your own records is planned" | **Built, no screen on 11 Nov.** The plan's FF-43 covers own-data export; the route is `GET /account/export` in `backend/routes/account.py`. No screen called it on 11 Nov (an Account page download is proposed in PR #1381) |
| Provider Access | "Not yet available — inviting a provider, and ending that access, are not switched on yet" | **Built.** Granting and ending a provider's access to a horse is `backend/routes/horse_ledger_grants.py`. Of the wider provider modules (about 20 route files), credentials, visits, dormancy and service closure are behind a `PROVIDER_FEATURES` switch, and others are behind their own switches or a plan capability |
| Documents & Signatures | "Signing them in EquineSync is not switched on yet" | **Built behind a switch.** `backend/routes/document_signatures.py` holds templates and requests; `docusign_sending.py` is dormant behind `COMMS_FEATURES=docusign_send` |
| Owner Requests | "Pilot — longer request history is still being finished" | **Built behind a switch.** `backend/routes/care_owner_requests.py` is mounted when `CARE_OWNER_REQUESTS_ENABLED` is on |

**This section was built to be honest and has quietly become the opposite.** It is
now the single most damaging thing on the page: a visitor reads it and concludes
five capabilities don't exist. One is live in production. Of the other four,
granting and ending a provider's access is mounted and has screens, and the rest
are built behind a switch or have no screen. That is worse than the page being
thin.

A route file existing does not make a capability "shipped". FF-45-R003 treats
prototype, source code, sandbox, pilot and public availability as different kinds
of claim.
What lets the page describe all five as available is the 11 Nov direction (they
are in the build plan), not their state in production today.

Two ways to handle it, and I recommend the second:

1. **Remove the section.** Its purpose — disclosing what isn't ready — is gone under
   the 11 Nov direction.
2. **Repurpose it** (recommended). Keep the honest framing, change what it's honest
   *about*: from *what we haven't built* to *what you have to do*. A barn genuinely
   must connect a payment provider, invite its staff, and enter its horses. That's
   real, useful, and not a feature-readiness claim. The section becomes "What you
   set up, and what's there the moment you sign in."

Either way `backend/tests/test_trust_workflow_tw9.py` must be amended in the same
PR — it pins the matrix's presence, its `data-testid`, the eyebrow "What you can use
today" and the headline verbatim. It also pins the status "Needs setup", the
multi-barn "not available yet" sentence, the "We would rather tell you plainly"
sentence, and a list of forbidden phrases.

**The gate document still says the opposite.**
`docs/trust_workflow/TW9_BUSINESS_MARKETING_PORTABILITY_GATE.md` (founder approved
30 Aug 2026) says data export, signature and multi-facility claims "remain blocked",
and its stop rules say to stop before release if public copy claims them. The same
test pins phrases from that document. The 11 Nov direction is later and governs
marketing copy, but the gate document has not been changed, and the 11 Nov
direction is not yet recorded anywhere under `docs/`. The founder should confirm
that it supersedes the gate document for public copy, and that should be written
down where the gate document lives.

---

## Proposed structure

| # | Section | Status | What it does |
|---|---|---|---|
| 1 | Header — Primary Logo | keep | Unchanged. |
| 2 | **Hero** | rewrite | The one-line pitch, not a paragraph of eight clauses. The current hero paragraph is about 75 words and names seven audience groups; that belongs further down. |
| 3 | **The three promises** | **new** | Replaces the current four-icon band. Stated once: in the horse's record, care and facilities families that carry them, each area has a way in and a safe way back, and interruption and collision have defined outcomes (those two are 24 requirements in twelve families, not every screen); gaps are stated, not guessed (the translation document's point 2 lists the seven families that carry this). Architectural; in our view hard to imitate, which is an opinion and not copy. |
| 4 | **Never invents, never guesses** | **new** | The seven families that independently refuse to fabricate: no health score or diagnosis drawn from observations (FF-11), no invented score (FF-16), no diagnosis or treatment change by the AI (FF-38), no invented diagnosis in an incident report (FF-41), unknowns and thin evidence stated as such (FF-06, FF-24, FF-37). A position, not a feature, and timely. |
| 5 | **What you get** | **new — the body of the page** | The ten capability groups from the translation: getting started and your account; the horse's record; day-to-day care; training, lessons and showing; running a facility; vets, farriers and service businesses; messages, documents and reports; money; works in the barn; AI and devices. This is where the 44 families finally live. |
| 6 | **What you set up** | repurpose | The capability matrix section, reframed per above. |
| 7 | **Four paths** | keep, upgrade | Required by R001. Each path gains: what you get, which route applies (self-signup / invited / pending review), and a link into the relevant part of section 5. |
| 8 | **Pricing** | keep | Already reads the catalogue through `subscriptionBilling` and the API, which is what R002 requires. Verify no Free/Premium language survives. The section also carries fixed lines a writer must check against the catalogue: "14-day free trial", "Start free", "30-50% discount or custom quote" (which traces to `backend/core/billing_provisioning.py`) and "Custom onboarding, API access and migration" (which sits badly with `docs/DEVELOPER_API_STATUS.md`: no developer API is offered today). |
| 9 | **Get in touch** | keep | `LeadForm`. Per R004, call it a demo only if a labelled synthetic environment exists; otherwise it is contact. The form's own heading and button already say "Request a demo" (`frontend/src/components/LeadForm.jsx`), the form is dormant behind `EXPERIENCE_FEATURES=lead_form`, and no labelled synthetic demo environment was found in the repository, so that label is in question. |
| 10 | Footer — Primary Logo | keep | Unchanged. |

**Not included, deliberately:** testimonials or logos (R005 — each needs a recorded
permission, and none is assumed), a free tier (R002), and any invented discount (R002).

---

## The claims register

FF-45-R003 is the requirement with the most work in it. Every material claim on the
page needs a record: feature and scope, target audience, evidence with build and
date, the exact proposed copy, and an approver. Claim categories are distinct, and
approval expires when the underlying evidence changes.

So the page cannot ship as copy alone. It ships as copy **plus** a register —
roughly one row per claim in sections 3, 4 and 5. The founder's 11 Nov direction is
what makes the category "public availability at launch" legitimate, and it is the
approval basis for every row. It was given in conversation and is not yet recorded
under `docs/`; the register should quote it with its date.

This is worth building as a file in the repo rather than a document, so that a claim
whose evidence changes can be found later. Proposal: `docs/marketing/claims.json`,
checked by a test that every claim row has all five fields.

---

## Tests that will need amending

| Test | Why |
|---|---|
| `test_trust_workflow_tw9.py` | Pins the capability matrix section, its test-id, eyebrow and headline. |
| `test_landing_horse_passport_copy.py` | Pins six hero phrases including "lifetime record for modern horse care", plus the sign-up sentence, and forbids eight claims. |
| `test_legal_pages.py` | Reads the legal pages, not the landing page. Forbids three liveness phrases and `"certified"`. **Keep `"certified"` forbidden** — that is a compliance claim, not a feature-timing one, and the 11 Nov direction does not cover it. |

Several other backend tests read `Landing.jsx` and pin individual source lines;
grep for a line before changing it.

---

## Suggested order of work

1. Fix the capability matrix. It is actively misleading and independent of
   everything else, so it can be changed on its own (PR #1374).
2. Build the claims register skeleton, so sections 3–5 have somewhere to land.
3. Write sections 3, 4 and 5 against the translation.
4. Upgrade the four paths and verify pricing.
5. Rewrite the hero last — it is easiest to write once the body exists.

The marketing plan, channels and content calendar are a separate piece of work.
Nothing for them exists in the repo.

---

## Corrections made on 12 Nov 2026

An independent review of commit 3fa69c3c found these, and each was checked against
the code on `main` before it was changed here:

- **"Five shipped capabilities".** One of the five was live. The other four were
  built behind switches or had no screen. The table now says which, and the
  evidence for provider access now names the file that grants and ends access.
- **The gate document.** The 30 Aug gate document still blocks the claims the
  matrix now makes, and this document had named only the test.
- **The demo label and the fixed pricing lines** were not mentioned.
- **Small facts:** the hero's length and audience count, what `test_legal_pages.py`
  reads and forbids, and "no customers yet", which nothing in the repository
  shows either way.

A second independent review, of commit 25e370c5, found these:

- The first correction said PR #1374 and PR #1392 had already changed the page.
  They were open, not merged.
- "Source code" was missing from the FF-45-R003 claim categories, and it is the
  category the route-file argument turns on.
- Not every provider module is behind `PROVIDER_FEATURES`, and provider access
  grants are mounted with screens, so "behind a switch or without a screen" did
  not fit that row.
- The "never invents" row cited FF-08, which does not mention diagnosis, and
  FF-38 for a health score it keeps for later; the translation document explains
  the corrected list.
- A fourth fixed pricing line, "Custom onboarding, API access and migration".

A third independent review, of commit 3e63af26, found these:

- The second correction said no FF-41 requirement mentions diagnosis. FF-41-R001
  is titled "Report and triage without invented diagnosis", so FF-41 is back in
  the "never invents" row.
- "No permission of this kind is on record" was something the repository cannot
  show either way; the testimonials rows now say what the product has and what
  is needed.

A fourth independent review, of commit d970c8f4, passed the document and found
that row 3 of the proposed structure still said "every screen has a way in and a
safe way back". The two repeated requirements cover twelve families, which the
translation document had already corrected; the row now says so.
