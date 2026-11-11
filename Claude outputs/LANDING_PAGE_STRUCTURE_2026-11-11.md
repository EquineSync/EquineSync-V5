# Landing page — proposed structure

Written 2026-11-11T07:23Z. Companion to `MARKETING_FEATURE_TRANSLATION_2026-11-11.md`
(PR #1372), which holds the plain-language version of all 48 families.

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
| **R003** | Every material claim records feature/scope, audience, evidence/build/date, exact proposed copy and approver. Documentary intent, prototype, sandbox, pilot and public availability are **different claim categories**. Approval expires when the evidence changes. | The page needs a **claims register** alongside it. See below. |
| **R004** | A demo uses a labelled synthetic/scoped environment. A demo booking cannot create subscription or production access. | Only offer a "demo" if a labelled synthetic environment exists. Otherwise offer contact. |
| **R005** | Testimonials require permission for the specific person, media, use and audience, plus approved claim language. | **No testimonials section.** There are no customers yet, so there can be no permissions. |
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
| Multi-Facility | "Unavailable — moving between two barns in one account is not available yet" | Multi-barn sign-in and horse moves went live at promotion 64; `active_barn` logic is in `backend/core/auth.py` and `backend/routes/auth.py` |
| Data Export & Portability | "Not yet available — downloading your own records is planned" | FF-43 is own-data export; it has routes in `backend/routes/account.py` |
| Provider Access | "Not yet available — inviting a provider, and ending that access, are not switched on yet" | **20 provider route modules** exist, including `provider_credentials.py`, `provider_visits.py`, `provider_dormancy.py` and `provider_service_closure.py` — that is granting *and* ending access |
| Documents & Signatures | "Signing them in EquineSync is not switched on yet" | `backend/routes/document_signatures.py` and `docusign_sending.py` |
| Owner Requests | "Pilot — longer request history is still being finished" | `backend/routes/care_owner_requests.py` |

**This section was built to be honest and has quietly become the opposite.** It is
now the single most damaging thing on the page: a visitor reads it and concludes
five shipped capabilities don't exist. That is worse than the page being thin.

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
today" and the headline verbatim.

---

## Proposed structure

| # | Section | Status | What it does |
|---|---|---|---|
| 1 | Header — Primary Logo | keep | Unchanged. |
| 2 | **Hero** | rewrite | The one-line pitch, not a paragraph of eight clauses. The current hero paragraph is 90 words and names thirteen signup types; that belongs further down. |
| 3 | **The three promises** | **new** | Replaces the current four-icon band. The 36-requirement block stated once: every screen has a way in and a safe way back; interruption and collision have defined outcomes; gaps are stated, not guessed. Architectural, and the hardest thing here for a competitor to copy. |
| 4 | **Never invents, never guesses** | **new** | The seven families that independently refuse to fabricate: no diagnosis (FF-08, FF-41), no invented score (FF-16), no health score (FF-38), uncertainty stated (FF-06, FF-24, FF-37). A position, not a feature, and timely. |
| 5 | **What you get** | **new — the body of the page** | The ten capability groups from the translation: getting started and your account; the horse's record; day-to-day care; training, lessons and showing; running a facility; vets, farriers and service businesses; messages, documents and reports; money; works in the barn; AI and devices. This is where the 44 families finally live. |
| 6 | **What you set up** | repurpose | The capability matrix section, reframed per above. |
| 7 | **Four paths** | keep, upgrade | Required by R001. Each path gains: what you get, which route applies (self-signup / invited / pending review), and a link into the relevant part of section 5. |
| 8 | **Pricing** | keep | Already reads the catalogue through `subscriptionBilling` and the API, which is what R002 requires. Verify no Free/Premium language survives. |
| 9 | **Get in touch** | keep | `LeadForm`. Per R004, call it a demo only if a labelled synthetic environment exists; otherwise it is contact. |
| 10 | Footer — Primary Logo | keep | Unchanged. |

**Not included, deliberately:** testimonials or logos (R005 — no permissions can
exist yet), a free tier (R002), and any invented discount (R002).

---

## The claims register

FF-45-R003 is the requirement with the most work in it. Every material claim on the
page needs a record: feature and scope, target audience, evidence with build and
date, the exact proposed copy, and an approver. Claim categories are distinct, and
approval expires when the underlying evidence changes.

So the page cannot ship as copy alone. It ships as copy **plus** a register —
roughly one row per claim in sections 3, 4 and 5. The founder's 11 Nov direction is
what makes the category "public availability at launch" legitimate, and that
direction is the recorded approval basis for every row.

This is worth building as a file in the repo rather than a document, so that a claim
whose evidence changes can be found later. Proposal: `docs/marketing/claims.json`,
checked by a test that every claim row has all five fields.

---

## Tests that will need amending

| Test | Why |
|---|---|
| `test_trust_workflow_tw9.py` | Pins the capability matrix section, its test-id, eyebrow and headline. |
| `test_landing_horse_passport_copy.py` | Pins six hero phrases including "lifetime record for modern horse care", plus the thirteen-signup-types sentence, and forbids eight liveness claims. |
| `test_legal_pages.py` | Forbids four liveness claims. **Keep `"certified"` forbidden** — that is a compliance claim, not a feature-timing one, and the 11 Nov direction does not cover it. |

Several other backend tests read `Landing.jsx` and pin individual source lines;
grep for a line before changing it.

---

## Suggested order of work

1. Fix the capability matrix. It is actively misleading and independent of
   everything else — it could ship on its own, today.
2. Build the claims register skeleton, so sections 3–5 have somewhere to land.
3. Write sections 3, 4 and 5 against the translation.
4. Upgrade the four paths and verify pricing.
5. Rewrite the hero last — it is easiest to write once the body exists.

The marketing plan, channels and content calendar are a separate piece of work.
Nothing for them exists in the repo.
