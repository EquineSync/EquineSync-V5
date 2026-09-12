# Cowork directive: place the native-proof items in the vault (FD-OPS-036)

Status: `OPEN` — written 12 September 2026 after the Mac native-proofs session (PR #99) found none of
the items below on the founder's Mac. Paste this into a Cowork session, or work it by hand. It creates
no code and touches no repository file. Every value it handles is a secret under the vault policy
(FD-OPS-036): it goes into the vault and the on-Mac mirror only, never into a chat message, a ticket,
a PR, a commit, a shared drive, or an AI session transcript.

## Outcome

When this directive is done, a Claude Code session on the founder's Mac can run the native-proofs
prompt end to end: `~/EquineSync-secrets/firebase/` holds the three Firebase files, the RevenueCat
Test Store key is retrievable from the vault, and the report below is in the pilot tracker.

## Items

| # | Vault entry name | What it is | Where to get it | On-Mac mirror path |
| --- | --- | --- | --- | --- |
| 1 | `firebase/google-services.json` | Android app config for `com.equinesync.app` | Firebase console › project `equinesync-pilot` › Project settings › Your apps › Android app `com.equinesync.app` › Download `google-services.json` | `~/EquineSync-secrets/firebase/google-services.json` |
| 2 | `firebase/GoogleService-Info.plist` | iOS app config for `com.equinesync.app` | same page › iOS app `com.equinesync.app` › Download `GoogleService-Info.plist` | `~/EquineSync-secrets/firebase/GoogleService-Info.plist` |
| 3 | `firebase/fcm-service-account.json` | Service-account key the backend uses to send through Firebase Cloud Messaging (`FCM_SERVICE_ACCOUNT_FILE`) | Firebase console › Project settings › Service accounts › Firebase Admin SDK › Generate new private key | `~/EquineSync-secrets/firebase/fcm-service-account.json` (placed only for the duration of a push proof, then deleted) |
| 4 | `REVENUECAT_SDK_KEY_TEST_STORE` | RevenueCat public SDK key for the Test Store (a public key, still vault-managed) | RevenueCat › project `EquineSync` › API keys › Test Store app › Public app-specific API key | none: the session exports it into one shell for one build and unsets it |

Also confirm these already exist in the vault; add them if not, and report only their names:

- `REVENUECAT_KEY_IOS` and `REVENUECAT_KEY_ANDROID` (public SDK keys per platform), `REVENUECAT_WEBHOOK_SECRET` (FD-2026-09-11-03).
- `FCM_PROJECT_ID` (the Firebase project id; not secret, but the pilot service reads it beside item 3).

Prerequisites in the Firebase console (runbook section 9, Cowork workstream A): the Android and iOS apps
for `com.equinesync.app` exist, and the APNs authentication key is uploaded to the iOS app. If either is
missing, do that first; item 1 and item 2 cannot be downloaded otherwise.

## Steps

1. Download items 1 to 3 from the consoles named above and copy item 4 from the RevenueCat page. Do
   not rename the files; the runbook and the Xcode project expect the names as downloaded.
2. Store each as a vault entry under the name in the table. For the three files, attach the file to
   the entry; for item 4, store the value as a password field.
3. On the founder's Mac, create the mirror folder and place the three files:

   ```bash
   mkdir -p ~/EquineSync-secrets/firebase && chmod 700 ~/EquineSync-secrets ~/EquineSync-secrets/firebase
   ```

   Then copy the three files in and set `chmod 600` on each. The folder is outside every repository
   clone; nothing under it is tracked by git.
4. Verify without printing contents:

   ```bash
   ls -l ~/EquineSync-secrets/firebase/
   python3 -c "import json,sys; json.load(open(sys.argv[1])); print('google-services.json parses')" ~/EquineSync-secrets/firebase/google-services.json
   plutil -lint ~/EquineSync-secrets/firebase/GoogleService-Info.plist
   python3 -c "import json,sys; d=json.load(open(sys.argv[1])); print('service account for project', d.get('project_id'))" ~/EquineSync-secrets/firebase/fcm-service-account.json
   ```

   The expected results: three files, the JSON files parse, the plist lints `OK`, and the service
   account's project id is the Firebase project. If the project id is not `equinesync-pilot`, record
   the actual id in the report; the Mac session sets `FCM_PROJECT_ID` to match.
5. Delete the browser downloads of the three files from `~/Downloads` and empty the Trash, so the
   only copies are the vault and the mirror.
6. Report, in the pilot tracker, the vault entry names placed, the Firebase project id, the date, and
   who did it. Nothing else: no file contents, no key values, no screenshots of the console pages.

## Never

- Paste any of the four values into a chat, a ticket, a PR body, a commit message, or a Cowork or
  Claude session. The Mac session reads them from the mirror and the vault, not from a message.
- Put the files under `~/EquineSync-V5` or any other clone. Both Firebase paths inside the repository
  are git-ignored, but the mirror is the only sanctioned place outside it.
- Share the service-account key (item 3) with any service other than the pilot Render service's secret
  file and the on-Mac proof. It grants send rights for the whole Firebase project.

## Related, not in this directive

The Mac's system volume was within a few GiB of full on 12 September and blocked the iOS simulator
build. Freeing roughly 10 GiB on that machine is a founder action, not a vault item.
