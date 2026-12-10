# Gmail inbox import (FF-05-R009)

Founder decision, 27 Oct 2026 (FOUNDER_ROW_DECISIONS row 8): **Gmail OAuth**. "Direct Gmail connection. Smoother for Gmail barns, but it means a CASA assessment every year and fixing the scan's findings first."

Code: `backend/core/inbox_gmail.py`, `backend/routes/inbox_gmail.py`. Built dormant.

## Switches and configuration

| Setting | Effect |
|---|---|
| `HLC_FEATURES` names `inbox_gmail` | Mounts the feature. When it is unset, every route except `capabilities` returns 404. |
| `GOOGLE_INBOX_CLIENT_ID`, `GOOGLE_INBOX_CLIENT_SECRET`, `GOOGLE_INBOX_REDIRECT_URI` | The Google OAuth web client. If any is missing, the feature reports "not configured" and nothing contacts Google. |
| `GOOGLE_INBOX_IOS_CLIENT_ID` (optional) | The iOS OAuth client (bundle `com.equinesync.app`). It has no secret: the iOS app signs in with PKCE, and Google returns to the app through the client's reversed-id URL scheme, `com.googleusercontent.apps.<id>:/oauth2redirect`. Without it, only the website sign-in is offered. A connection records which client made it, because Google only lets that client refresh its token; if that client is later removed, the connection is marked `needs_reconnect` (`client_unconfigured`). The app registers its return scheme at build time (`ios/App/App/Info.plist`, pinned by a test to `IOS_RETURN_SCHEME` in `frontend/src/native/gmailSignIn.js`), and `capabilities` reports the scheme this value produces (`ios_return_scheme`). The app refuses to start sign-in when the two differ, so changing this id needs a new app build. |
| `INBOX_TOKEN_KEYRING_JSON` (`{"key-id": "<base64 32 bytes>"}`) and `INBOX_TOKEN_ACTIVE_KEY_ID` | Encrypts stored refresh tokens. This keyring is separate from input recovery. If it is missing or invalid, the feature is unavailable. Old key ids can stay in the ring so stored tokens can still be decrypted after rotation. |
| `ENABLE_INBOX_RECURRENCE=true` | Starts the daily recurring check (`inbox_recurrence` in `core/background_jobs.py`). Off unless set. While the feature switch or configuration is off, each pass does nothing at all: no one's opt-in is paused and no candidate is deleted. |

## What a person can do (proposed defaults)

The founder's decision named the provider only. These defaults follow existing rules and can be narrowed later.

| Topic | Default | Basis |
|---|---|---|
| Who may connect | The roles that may already create AI drafts (`AI_DRAFT_ALLOWED_ROLES`) | The import ends in the existing AI draft review |
| Whose mailbox | One personal connection per EquineSync user. Items are imported into the barn that is active when they import. | No shared barn mailbox exists |
| Access requested | `gmail.readonly` only. The app never sends, labels or deletes mail. | Least access for import |

Each level needs its own action:

1. **Connect.** The person starts Google sign-in from EquineSync and approves read-only access. The connection records the Gmail address and the scope Google actually granted. If read-only access was not granted, nothing is stored.
2. **Search, started by the person.** Senders (addresses or `@domain`), date range, attachments and subject words are optional refinements. To search without refinements, clear the attachment checkbox and choose **Search Gmail**. A one-time search without refinements requires the requester’s current barn access and active read-only connection. If access ends during that unfiltered search, EquineSync withholds its results. EquineSync builds the Gmail query from these and returns at most 25 messages: sender address, subject, date and the importable parts (attachment name, type and size). Search asks Gmail for message structure only (a `fields` mask), so message bodies are never fetched for search. Nothing from a search is stored. The audit record holds counts only.
3. **Import, chosen by the person.** One attachment, or the plain-text body, becomes a private AI source in the active barn. From there the existing draft flow and its review apply, so nothing becomes an official record until someone reviews it. Importing the same part again returns the source already created (deduplicated by person, barn, message and part).
4. **Recurring check: a separate opt-in.** Turning it on needs at least one sender filter. Once a day it re-runs the saved filters for messages newer than the last run. It only **lists candidates**: message id, sender address, subject, date and part names and sizes, kept for 30 days. Like search, it fetches message structure only. It never imports and never reads a body. If more than 25 messages match, the run says so (`last_truncated`) instead of silently dropping them; the person can then search directly. The person imports from the list or dismisses items.
5. **Stop and disconnect.** Turning the recurring check off stops it at once. Disconnecting:
   - revokes the token with Google;
   - deletes the stored token and any pending candidates;
   - records whether Google confirmed the revocation.

   Sources already imported stay, because they are the person's AI sources under their own retention.

## Opening an imported PDF (FF-40-R002)

The person who imported a PDF can open the exact file the import kept, from the Gmail import page ("Open the imported PDF"), with or without a draft: `GET /api/inbox/gmail/imports/{source_id}/original`. It is a read of the stored private copy (`core.inbox_gmail.imported_original`). It writes nothing: no draft, record, usage or audit row. It contacts neither Google nor an AI provider.

- **Who and where.** Only the person who imported it, while working in the barn it was imported into. Their authority is read fresh, as the original-source reader reads it (`core.ai_workflows.current_actor`): account and session, membership and AI-draft role in the active barn, and that barn's facility. Anyone else in the barn, a manager included, and the importer working in another barn, are told the file is unavailable and nothing about it.
- **Which file.** Only a source that came from a Gmail import, is labelled as a PDF, and has its private copy stored (`uploaded`, not deleted or discarded). The recorded size bounds the read. The stored bytes must start with `%PDF-`, and their size and SHA-256 must match the import.
- **During the fetch.** After the copy is read, the source row and the person's authority are read again. Nothing is released if either changed meanwhile: access withdrawn, or the source removed, replaced or used for a draft that started. These rechecks cannot lock every account writer against the HTTP delivery itself.
- **How it is served.** The API serves the bytes itself, as `application/pdf` with `Cache-Control: private, no-store`, `Vary: Authorization, X-Active-Barn`, `X-Content-Type-Options: nosniff` and the neutral name `imported.pdf`. No signed storage link is handed out. The page displays the sender's attachment name and saves the file as `imported.pdf`.
- **Refusals.** A refusal is either the authority check's own, or `inbox_gmail_original_unavailable`. That code is 404 when there is nothing of this person's here, 409 when the source changed during the read, and 503 when the stored copy can't be read or doesn't match. No refusal names anything about the file. With the switch off, the route answers 404.
- **Not part of this read:** reviewers other than the importer, comparing duplicates, and confirming a destination.

## Inside guided migration (FF-05-R005)

Setup's migration guide (`/setup/facility`; `components/AiWorkflowPanel.jsx` with `guidedMigration`) offers the same connection and search on a source. It is front-end only (`components/onboarding/MigrationInbox.jsx`): no new route, collection or switch.

- The guide reads `GET /capabilities` once when it opens and does not read it again. What the server says later already tells what became of the connection, so the guide changes its own copy: the connection that a sign-in finished on Setup returned; "must be connected again" when a search or import answers `409 inbox_reconnect_required`; none when one answers `404 inbox_not_connected`. (One refusal, a stored token that can't be opened, leaves the stored status `active`, so a second read would not show it.)
- **Unavailable** (the switch is off, the answer can't be read, or the role may not import): the guide says what it said before this step existed and offers nothing. If a connection made earlier exists but can't be used (the switch is on but Gmail import isn't configured, or the person's role changed), it says that connection can't be searched from the guide, not that no account is connected.
- **Available, not connected.** It says inbox search needs the person's own permission and offers Connect Gmail. This is the sign-in described above (`startGmailConnect` in `lib/inboxGmail.js`, shared with the Gmail import page: the same device rules and the same check that the address is Google's).
- **A connection that needs reconnecting.** It says so and offers Connect Gmail again; no search is offered.
- **Connected.** A source whose kind Gmail import allows gets "Search Gmail for <source>". The person searches (senders, subject words, has-attachment) and chooses one part. That part is imported as in level 3 above, as the source's own kind, and becomes the source's file. While it is being imported the source's text, file, instructions and Request extraction are off (its cancel controls stay on). Extraction is still a separate request by the person (the workflow's `generate` command with `source_id`).
- A part already imported as another kind is not attached, because extraction refuses a source of another kind. The guide says so.
- When a search or an import is refused because of the connection itself, the guide offers the sign-in again (Connect Gmail again, or Connect Gmail when the connection is gone), the search goes away, and the workflow's outcome line carries the server's words.
- The assistant never searches the inbox. It receives only the source the person chose.

Where the sign-in returns:

- **Website.** The front end remembers the *name* of the place the sign-in started (`migration`) in `sessionStorage`, and the callback page looks that name up in a fixed table; a stored value is never used as an address. After a successful sign-in the callback page goes back to Setup. A refused or failed sign-in stays on the callback page, which then offers "Back to setup". Without `sessionStorage` the return goes to the Gmail import page.
- **iOS app.** Google opens in a sheet over Setup, so Setup finishes the sign-in itself (`finishGmailReturnAt` / `takeGmailFinisher` in `lib/inboxGmail.js`, used by `components/NativeGmailReturn.jsx`): it calls `POST /connect/complete` and takes the connection from that answer, with no route change and no second read. A route change would be stopped by Setup's unsaved-input guard, and choosing "Stay" there would drop Google's single-use code. If the guide is no longer on screen, the return goes to the callback page as before.
- If the website page is still there five seconds after leaving for Google (the browser's "Leave site?" prompt was declined), Connect Gmail can be pressed again.

## Checks before every recurring run

The run is paused, with the reason recorded, if any of these fails:
- the person's account is still current (`principal_is_current`);
- their role may still create AI drafts;
- they are still a member of the barn the opt-in was made in, and that barn's role may create AI drafts. This is the same rule a request uses for the active barn (`core.active_barn`); losing the membership pauses with `barn_membership_ended`;
- Google still accepts the refresh token and still grants `gmail.readonly`.

If Google refuses the token, or no longer reports the read-only scope, the connection is marked `needs_reconnect`. A temporary Gmail or database outage is not a reason to pause: that connection is retried on the next run, and a failure on one connection never stops the others. After 7 consecutive failed runs the opt-in pauses with `repeated_failure`, so a fault that never clears is visible instead of silently retried. A paused run never resumes on its own; the person turns it on again.

## What is kept

| Record | Fields |
|---|---|
| Connection (`inbox_connections`) | user, Gmail address, granted scope, encrypted refresh token, status, connected time, recurrence settings and last-run summary. The access token is never stored. |
| Sign-in state (`inbox_oauth_states`) | the hash of the state value, the PKCE verifier, user and barn. Single use, usable only by the person who started it, and removed by an expiry index 10 minutes after creation. |
| Import ledger (`inbox_imports`) | person, barn, connection, Gmail message id and part id, sender address, message date, filename hash, type, size, SHA-256 and the resulting AI source id |
| Recurring candidates (`inbox_candidates`) | the metadata listed above. Never listed after 30 days, and removed by an expiry index; also deleted on disconnect. Dismissed ones are kept until expiry so they are not listed again. |

Tokens never appear in API responses, logs or audit metadata. The configuration object hides its values when printed. For Google requests, Sentry breadcrumbs, spans and events keep only the host and path: the query string, which carries search filters, is removed (`core/monitoring.py`). A storage failure during import is reported as a plain 503 that carries none of the file. Network failures are re-raised without their original context. `core/monitoring.py` drops the local variables of every stack frame in the inbox modules and the HTTP client from Sentry events.

**Import details.** A part is claimed before it is fetched, so two attempts never create two sources; a claim left by a crashed attempt can be taken over after 10 minutes. The advisory AI budget check that the browser upload makes is not repeated here: the full budget admission still runs when a draft is created from the source. If an import fails after the private object is written, the object is deleted (best effort). Only if the process stops at that moment is it left unreferenced in private storage. A ledger row whose source was later removed is released, so the part can be imported again.

**Structure only.** Search and the recurring check read parts up to six levels deep (forwarded messages nest). Importing a plain-text body fetches that one message in full, because the body is what the person chose to import.

**Deleted accounts.** The four inbox collections are on the retention job's deleted-account list (`core/retention.py`), so their rows are removed 90 days after an account is deleted, like refresh tokens and notifications. Until then the opt-in is paused (the account is not current) and nothing is fetched. For revocation at the moment of deletion, `core.inbox_gmail.revoke_for_user(db, user_id)` is the hook for Identity's deletion path (`account_lifecycle`). It revokes the grant with Google (best effort), marks the connection `revoked` with `revocation_confirmed`, deletes the sealed token, turns the daily check off and removes pending candidates. It runs whether or not the switch is on (the switch gates new connections and imports, not clean-up of an existing grant). It never raises for a Google failure. Without a configured Google client and keyring it skips only the Google call: the row is still marked revoked (unconfirmed), the sealed token deleted and the candidates removed, because a keyring restored later would make a kept token readable again. It is a no-op only when there is no connection. `account_lifecycle.anonymize_and_deactivate_user` calls it as its `gmail_connection` step, so the grant ends at the moment of deletion. A database error there does not stop the deletion: the step is recorded in the user's `deletion_cleanup_incomplete`, and `backend/scripts/reconcile_grant_access.py` (through `account_lifecycle.revoke_gmail_of_deleted_accounts`) finishes it and clears the flag.

## External and founder steps (not done in code)

These go through the lead session:

1. Create the Google Cloud OAuth client: a web application with the redirect URI `<frontend>/settings/inbox/gmail/callback`, and set up the consent screen.
2. Google OAuth verification for the restricted `gmail.readonly` scope, plus the yearly **CASA** assessment. First, fix the readiness-scan findings in `CASA_readiness_scan_2026-10-25.md`: front-end security headers, CSP, and dependency/CI scanning. The reachable backend dependencies are already upgraded in #575.
3. Generate the token keyring and set the variables above, on staging first. Production needs the founder's approval.
4. Until verification is complete, Google limits an unverified app to 100 test users and shows an "unverified app" warning.

## API

All routes are under `/api/inbox/gmail` and use the barn-facility dependency.

- `GET /capabilities`: whether the feature is available, and the person's connection whenever the switch is on (also while unconfigured, so it can still be removed)
- `POST /connect/start`: returns the Google authorization URL
- `POST /connect/complete` `{code, state}`: called by the front-end callback page
- `GET /connection`, `DELETE /connection`
- `POST /search` `{senders?, after?, before?, has_attachment?, subject_contains?}`
- `POST /import` `{request_id, message_id, part_id, source_type}`
- `GET /imports/{source_id}/original`: the importer's own read of an imported PDF ("Opening an imported PDF" above)
- `PUT /recurrence` `{enabled, senders, subject_contains?, has_attachment?}`
- `GET /candidates`, `POST /candidates/{id}/dismiss`

### Reviewing a receipt destination

After importing a supplier or service invoice PDF, choose **Review receipt destination**. The page identifies the active barn, the private AI draft destination and the candidate type. It looks for an exact manual-upload match belonging to the importer in that barn. **Compare a manual PDF** also lets the importer upload a specific receipt for comparison. The review checks the retained bytes against each source's size and digest. It shows the two source references and whether their contents match. Each upload and Gmail import keeps its own history.

**Cancel receipt review** closes the proposal. **Confirm receipt destination** records the selected destination on the importer's private source. Confirmation rechecks current access, the source references and draft-lane availability, including provider configuration and the daily budget. Creating a draft is a separate action that rechecks the choice confirmed on that screen. If the selected comparison changes in another window or the receipt no longer fits the available budget, reopen receipt review. A definite refusal before job creation preserves the guided retry allowance. Receipt review does not post records, process payments, sync data or run extraction.
