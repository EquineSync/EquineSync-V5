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
