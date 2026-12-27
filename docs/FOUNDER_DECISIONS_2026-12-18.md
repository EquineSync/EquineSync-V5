# Product decisions — 18 December 2026

## FD-2026-12-18-01 — The in-app AI assistant: Stead may be its face, and the model may use a fixed list of tools

**Decision owner:** Product owner
**Decision status:** Confirmed. The assistant plan this decision belongs to was approved on 19 December 2026.
**Implementation status:** Rules only: this record, `docs/STEAD_DECISION_NOTE.md` section 5, `docs/AI_ASSISTANT_PACKAGES.md` and the Stead file-scan test in `backend/tests/test_service_register_and_stead.py`. No assistant code exists yet. Each step of the assistant is its own pull request behind its own switch, off by default.
**Supersedes:**

- FD-2026-09-20-29's "decorative only" and "Nothing beyond this scope is authorized", for the assistant only (`docs/FOUNDER_DECISIONS_2026-09-09.md`, `docs/STEAD_OPTIONS_NOTE_2026-09-20.md`).
- The 27 October 2026 rule "No tools" for AI use cases (`docs/AI_ASSISTANT_PACKAGES.md`, "Rules every use case follows"), for the assistant only.

**Source:** answers given in a planning session, one question at a time, each question carrying a recommendation (UTC; each time is when the clock was read just after the answer arrived, so the answer came at or before it):

1. By 02:55Z on 18 December 2026, asked whether to retire both rules and use the plan's safety rules instead: "Retire both (Recommended)".
2. By 05:42Z on 19 December 2026, asked whether to approve the assistant plan so building can start: "Yes, approve it".

The other answers given on 18 December 2026 (who gets the assistant, how long a conversation is kept, the limits, which actions it may take, which AI provider) are recorded with the pull requests that build them.

### Record identity

This ID was allocated after checking `origin/main` for existing `FD-2026-12-18-*` records; none existed. The latest dated record before it is `FD-2026-11-12-01`. The ID carries the date of the decision itself (answer 1); the plan was approved the next day (answer 2).

### The decision

1. **Stead is the face of the in-app AI assistant:** on the chat button and at the top of the chat. The badge keeps FD-2026-09-20-29's other rules: one reveal per session, the reveal suppressed under reduced motion (the still badge shows), no durable cross-session state, never on a denied route or in a denied state (`frontend/src/lib/steadPolicy.js`), and a per-environment switch. The Stead image itself stays hidden from assistive technology, unfocusable, and with no name or handler of its own (`frontend/src/components/Stead.test.jsx`); the button around it carries the label and the action. Where `steadPolicy.js` refuses the badge, the image is left out and the button shows its label alone. Today `steadAllowed` admits only the two existing surfaces, so the step that builds the button adds its surface to `steadPolicy.js`, with tests. The two existing surfaces (onboarding completion and the loaded dashboard empty state) and the launch wave are unchanged.
2. **The model may call only tools on a fixed list.** Each tool is an existing route run as the signed-in person, with that route's own checks. A tool that would change anything only proposes. The change happens when the person confirms on a card the server writes, inside `audit.required_action`.
3. **The other 27 October rules stay:** the model reads only what the person can read, answers cite their records, the never-list (FF-38-R009), the provider guard and daily budget, and the minors rule.
4. **The AI drafts already built are unchanged** and keep their own `AI_FEATURES` switches.

### Conditions the build must meet

Set by the engineering lead on 18 December 2026, before any assistant code:

- **Same checks as the screens.** Calling a route's handler in-process runs only what its signature declares (`endpoint_parameters`, `backend/core/declared_routes.py`). With the assistant switched on, start-up fails if a listed tool route has any route or router dependency other than the signed-in `user` binding and the facility guard (`PRODUCT_FACILITY_DEPS`, `backend/server.py`).
- **Middleware.** An in-process call also skips the app's middleware. Today's stack in `backend/server.py` is `RequestBodyLimitMiddleware`, CORS, `SecurityHeadersMiddleware`, `VoiceOriginGate`, `RequestContextMiddleware`, `SendsAfterResponse` and `ClientIpMiddleware`. Before a route joins the tool list, each of these is either run by the tool runner for that call or recorded as not needed for that route, with the reason and a test. `SendsAfterResponse` (`backend/core/invite_holds.py`) starts the invitation sends a request queues for after its response, so a tool that queues a send in-process must still send it, or must refuse.
- **The facility guard runs per tool call.** It runs immediately before each tool's handler, with that tool route's own method and route template, for the same person, because its answer depends on both (`backend/core/tenancy.py`: read-only barns, a free period that ended unpaid). The guard is given a request that carries that tool's method and route template, because `backend/core/tenancy.py` treats a call without a request differently. One tool's answer is never reused for the next.
- **A parity test per tool:** the same person through HTTP and through the tool gets the same status and body, for one allowed and one refused person. The cases include a barn that is read-only for dunning (`ALLOWED_WHILE_READ_ONLY` is matched on the route template), a barn whose free period ended unpaid, and a horse owner in a read-only barn, who is exempt from read-only, each for a read and a write. All of them turn on the method and template the facility guard is given.
  - Step 1 tools are read-only: the read half is covered; the write half is required before any non-GET tool joins the list (lead, 19 Dec 2026).
- **Young riders' rows never reach the model:** a tested filter on every tool result, before the provider guard and before `backend/core/ai_minor_names.py`, covering single records and mixed lists.
- **Text written by other people is data.** Text read from records never starts an action. A proposal is built only from the person's own message plus structured fields, and the confirm card is written by the server from that proposal, never from model prose.

### What this decision does not do

- **It builds nothing.** No assistant route, tool, page or button exists after this record.
- **It switches nothing on.** The assistant's `AI_FEATURES` names (`assistant_chat`, `assistant_prepare`, `assistant_act`) do not exist yet, and each will be off by default.
- **It does not widen what anyone can read or change.** Every tool is bound by its route's own checks.
- **It does not put Stead on any other surface.** A file naming Stead outside the list in `test_repository_holds_no_stead_component` still fails that test.
