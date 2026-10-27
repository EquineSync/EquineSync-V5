# Gmail inbox import (FF-05-R009)

Founder decision, 27 Oct 2026 (FOUNDER_ROW_DECISIONS row 8): **Gmail OAuth**. "Direct Gmail connection. Smoother for Gmail barns, but it means a CASA assessment every year and fixing the scan's findings first."

Code: `backend/core/inbox_gmail.py`, `backend/routes/inbox_gmail.py`. Built dormant.

## Switches and configuration

| Setting | Effect |
|---|---|
| `HLC_FEATURES` names `inbox_gmail` | Mounts the feature. When it is unset, every route except `capabilities` returns 404. |
| `GOOGLE_INBOX_CLIENT_ID`, `GOOGLE_INBOX_CLIENT_SECRET`, `GOOGLE_INBOX_REDIRECT_URI` | The Google OAuth web client. If any is missing, the feature reports "not configured" and nothing contacts Google. |
| `INBOX_TOKEN_KEYRING_JSON` (`{"key-id": "<base64 32 bytes>"}`) and `INBOX_TOKEN_ACTIVE_KEY_ID` | Encrypts stored refresh tokens. This keyring is separate from input recovery. If it is missing or invalid, the feature is unavailable. Old key ids can stay in the ring so stored tokens can still be decrypted after rotation. |
| `ENABLE_INBOX_RECURRENCE=true` | Starts the daily recurring check (`inbox_recurrence` in `core/background_jobs.py`). Off unless set. It also needs the feature switch. |

## What a person can do (proposed defaults)

The founder's decision named the provider only. These defaults follow existing rules and can be narrowed later.

| Topic | Default | Basis |
|---|---|---|
| Who may connect | The roles that may already create AI drafts (`AI_DRAFT_ALLOWED_ROLES`) | The import ends in the existing AI draft review |
| Whose mailbox | One personal connection per EquineSync user. Items are imported into the barn that is active when they import. | No shared barn mailbox exists |
| Access requested | `gmail.readonly` only. The app never sends, labels or deletes mail. | Least access for import |

Each level needs its own action:

1. **Connect.** The person starts Google sign-in from EquineSync and approves read-only access. The connection records the Gmail address and the scope Google actually granted. If read-only access was not granted, nothing is stored.
2. **Search, started by the person.** Search uses structured filters only: senders (addresses or `@domain`), date range, has-attachment and subject words. EquineSync builds the Gmail query from these and returns at most 25 messages: sender, subject, date and the importable parts (attachment name, type and size). It does not return message bodies and stores no search result. The audit record holds counts only.
3. **Import, chosen by the person.** One attachment, or the plain-text body, becomes a private AI source in the active barn. From there the existing draft flow and its review apply, so nothing becomes an official record until someone reviews it. Importing the same part again returns the source already created (deduplicated by person, barn, message and part).
4. **Recurring check: a separate opt-in.** Turning it on needs at least one sender filter. Once a day it re-runs the saved filters for messages newer than the last run. It only **lists candidates**: message id, sender, subject, date and part names and sizes, kept for 30 days. It never imports or reads content beyond that. The person imports from the list or dismisses items.
5. **Stop and disconnect.** Turning the recurring check off stops it at once. Disconnecting:
   - revokes the token with Google;
   - deletes the stored token and any pending candidates;
   - records whether Google confirmed the revocation.

   Sources already imported stay, because they are the person's AI sources under their own retention.

## Checks before every recurring run

The run is paused, with the reason recorded, if any of these fails:
- the person's account is still current (`principal_is_current`);
- their role may still create AI drafts;
- the barn the opt-in was made in is still their active barn;
- the feature and configuration are still on;
- Google still accepts the refresh token and still grants `gmail.readonly`.

If Google refuses the token, the connection is marked `needs_reconnect`. A paused run never resumes on its own; the person turns it on again.

## What is kept

| Record | Fields |
|---|---|
| Connection (`inbox_connections`) | user, Gmail address, granted scope, encrypted refresh token, status, connected time, recurrence settings and last-run summary. The access token is never stored. |
| Sign-in state (`inbox_oauth_states`) | the hash of the state value, the PKCE verifier, user and barn. Single use; expires after 10 minutes. |
| Import ledger (`inbox_imports`) | person, barn, connection, Gmail message id and part id, sender address, message date, filename hash, type, size, SHA-256 and the resulting AI source id |
| Recurring candidates (`inbox_candidates`) | the metadata listed above, deleted after 30 days, on dismissal or on disconnect |

Tokens never appear in API responses, logs or audit metadata.

## External and founder steps (not done in code)

These go through the lead session:

1. Create the Google Cloud OAuth client: a web application with the redirect URI `<frontend>/settings/inbox/gmail/callback`, and set up the consent screen.
2. Google OAuth verification for the restricted `gmail.readonly` scope, plus the yearly **CASA** assessment. First, fix the readiness-scan findings in `CASA_readiness_scan_2026-10-25.md`: front-end security headers, CSP, and dependency/CI scanning. The reachable backend dependencies are already upgraded in #575.
3. Generate the token keyring and set the variables above, on staging first. Production needs the founder's approval.
4. Until verification is complete, Google limits an unverified app to 100 test users and shows an "unverified app" warning.

## API

All routes are under `/api/inbox/gmail` and use the barn-facility dependency.

- `GET /capabilities`
- `POST /connect/start`: returns the Google authorization URL
- `POST /connect/complete` `{code, state}`: called by the front-end callback page
- `GET /connection`, `DELETE /connection`
- `POST /search` `{senders?, after?, before?, has_attachment?, subject_contains?}`
- `POST /import` `{request_id, message_id, part_id, source_type}`
- `PUT /recurrence` `{enabled, senders, subject_contains?, has_attachment?}`
- `GET /candidates`, `POST /candidates/{id}/dismiss`
