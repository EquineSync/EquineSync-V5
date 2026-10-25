# Cowork Directive 37: A7, the founder's on-device push proof (G4 step 4)

Issued 12 October 2026 by the engineering session. A7 (push at parity on
both platforms, FD-2026-09-11-02) closes on the founder receiving the
generic proof notification on a TestFlight iPhone and a Play-internal
Android device, read back as hashes. Standing rules SR-01 to SR-05. No
token value, no device id and no message body beyond the fixed generic
proof text appears in any record; the app stores a token hash and so do you.

Runs on the commit the session names (promotion 71 or later: it carries the
Settings **Push proof** card and the startup line's `push_send=` field).
Record on a new `directive 37` tab; evidence under `evidence/directive37/`.

## How push works here, so the reads make sense

Both shells register through Firebase Cloud Messaging: when the native app
signs in, it asks for notification permission, obtains an FCM token (on iOS
Firebase pairs it with the APNs token, which needs the APNs authentication
key in the Firebase project) and posts it to `POST /notifications/push-token`
with `provider: fcm`, `platform: ios|android`. The row in
`push_device_tokens` holds `token_hash`, `token_hash_short`, `platform`,
`enabled`, `permission_status`, `user_id`, `barn_id`, `role`; the token
itself sits under `push_token` and is never read by you. The founder's
proof, `POST /notifications/push-proof/send-me` (barn admin or manager, or a
platform role), sends the fixed generic text to the caller's most recently
registered enabled device and writes `push_send_attempts` with `purpose:
founder_push_proof`, `provider: fcm`, `token_hash`, `provider_ok` and the
provider's message name. The server needs `FCM_PROJECT_ID` and a
service-account file path in `FCM_SERVICE_ACCOUNT_FILE` (or
`GOOGLE_APPLICATION_CREDENTIALS`); `push_send=True` on the startup line means
both are present.

## Cast

The founder only: their super admin account (`rian@`), their iPhone with
the TestFlight build 1.0.1 (2) or later, and an Android device or the Mac's
Play-Store emulator with the Play internal build 1.0.1 (2) or later.

## Part 0: pre-state (read only; the first of the two reads)

- 37.1 Production service variables, **names and presence only**:
  `FCM_PROJECT_ID`, `FCM_SERVICE_ACCOUNT_FILE`, `GOOGLE_APPLICATION_CREDENTIALS`;
  and whether a Render secret file exists at the path the variable names
  (presence only). The startup line of the serving instance: `push_send=`.
  If it reads `False`, stop and report which name is missing; the founder
  installs the Firebase service-account JSON as a Render secret file from
  the vault (title to be agreed) and the session redeploys. Nothing is
  activated by flag here: push has no kill switch beyond the configuration.
- 37.2 `push_device_tokens`: count, and count with `provider: fcm`; list
  by `user_id`, `platform`, `enabled`, `permission_status`,
  `token_hash_short`, `updated_at`. Expect the founder's rows only, or none
  before Part A.
- 37.3 `push_send_attempts`: count (expect 0, or only earlier staging-era
  rows; say which).
- 37.4 Founder, Firebase console → Project settings → Cloud Messaging → the
  iOS app: an **APNs authentication key** (`.p8`) is uploaded with its key
  id and team id. Record "present" or "absent". Without it iOS registration
  completes but delivery fails at APNs.

## Part A: registration (the second read)

- 37.5 Founder signs in to the TestFlight build on the iPhone and accepts
  the notification permission prompt. Cowork re-reads 37.2: one new row,
  `platform: ios`, `provider: fcm`, `enabled: true`, `permission_status`
  granted, `user_id` the founder's. Record `token_hash_short` and the time.
- 37.6 Same on the Android build. One new row, `platform: android`.
- 37.7 Neither row contains a device id in clear beyond `device_id` if the
  shell sent one (record presence, not the value), and no field other than
  `push_token` holds the token.

## Part B: delivery

- 37.8 Founder, on the web as super admin, Settings → **Push proof** → Send
  proof notification. The route picks the most recently registered device,
  so do this once per platform: sign in on the Android device last, send,
  confirm arrival on Android; then sign in on the iPhone (or re-open the
  app so it re-registers), send again, confirm arrival on iOS. The card
  shows `fcm` and the device hash.
- 37.9 After each send Cowork reads `push_send_attempts`: one new row,
  `purpose: founder_push_proof`, `provider: fcm`, `provider_ok: true`,
  `token_hash` equal to the device row's, the provider message name present,
  no token and no body. The founder confirms the notification arrived and
  reads "EquineSync" with the generic text.
- 37.10 Negative: a sign-in on the web (not the shell) registers nothing;
  37.2's count is unchanged after a web sign-in.

## Part C: read-back

- 37.11 `push_device_tokens`: the founder's two rows and nothing else new;
  `push_send_attempts`: the two proof rows; no row anywhere holds a token
  value (search the rows' string form for the `token_hash_short` prefix only
  to confirm the hash is what is stored).
- 37.12 Request log for the window: `/notifications/push-token` and
  `/notifications/push-proof/send-me` answered 200 (one 404 is acceptable if
  the founder pressed send before a device had registered; record it).

Then **A7 closes** and G1's exit criterion for push is met.

## What would be a finding

iOS registration row present but delivery `provider_ok: false` (APNs key
or the aps-environment of the build); Android delivery failing with the
service account present (FCM API not enabled on the project); a token value
in any record; the card refusing the super admin.

## Hand-back

`evidence/directive37/d37_push_proof.md`: the 37.1 names, the 37.4 reading,
the two registration rows by hash and platform, the two send rows, the log
lines, and the close.

## Amendment, 12 October 21:20Z: Part 0 findings, the install, the cast

Cowork's Part 0 on promotion 70 (21:05Z and 21:13Z): no push variable and
no secret file on the production API service; five device-token rows, none
the founder's (four V4-era Expo rows, one iOS FCM row `cc78a905fe1d`
registered to the UAT owner on 10 Oct, which is the session's simulator
smoke that day, residue and harmless, a simulator token never delivers);
five August Expo send attempts. 37.4 confirmed by the founder: the APNs key
`LSU9MK656R` is present in both slots of `equinesync-pilot`.

**The install (Part 0b, founder's "apply").** No new credential is needed:
the vault already holds `firebase/fcm-service-account.json` (a service
account of `equinesync-pilot`, verified by the session from its `project_id`
and client domain without printing the key) and `FCM_PROJECT_ID`
(`equinesync-pilot`). Through the vault → Render path, sight-unseen:

- secret file `fcm-service-account.json` on the production API service from
  the vault document (Render serves it at
  `/etc/secrets/fcm-service-account.json`; API: `PUT
  /v1/services/{service}/secret-files` with the existing list plus this
  entry, the same merge care as env vars);
- `FCM_PROJECT_ID=equinesync-pilot`;
- `FCM_SERVICE_ACCOUNT_FILE=/etc/secrets/fcm-service-account.json`.

No redeploy of promotion 70: promotion 71's deploy picks the variables up
and its startup line reads `push_send=True`. If Cowork's path cannot write a
secret file, the founder pastes the document's content into Render →
Environment → Secret Files under that name and Cowork reads back presence
by name. Record the deploy id as the witness, as in Directive 36 Part B.

**The cast is `rian@equine-sync.com`.** Directive 24 (25 Sep) named `rian@`
the super admin and demoted `info@`; Directive 23's record is superseded.
Evidence on production: the Directive 36 proof sends on 11 Oct were accepted
by `require_platform_role` for user `5c13fa5c-2309-4fb1-92e9-8a757f60a5d6`,
barn role `horse_owner`, which is `rian@`. Cowork may confirm by reading that
user's `platform_role` with an inclusion-only projection. Both phones and the
web card sign in as `rian@`.

**Project note.** A second Firebase project named "EquineSync" (sender
488320470089) exists under the founder's Workspace sign-in with no apps;
`equinesync-pilot` (sender 264520935306) is under the personal sign-in and
is the only project the apps and the API use.

## Record, 13 October: closed

Part 0b installed 12 Oct 21:17Z; promotion 71 (`a9b9cf2`, 05:15Z)
`push_send=True`. Part A: iOS and Android rows for `rian@` (iPhone
`79bd0f8e037e`; Fold `d9b4d01af7bf`, then `463d54534327` after a fresh
token). Part B: eight sends on promotion 72, all `provider_ok` with a
Firebase message id, each token hash matching a device row, no token or body;
the founder received the notification on both phones. Part C: every push
route 200 in the window. A7 closed. F-37-1 for the session: the Android
sign-out at 09:08:02Z disabled all three device rows (the disable route acts
on every enabled token of the account); and the proof route writes no audit
row. Hand-back `evidence/directive37/d37_push_proof.md`.
