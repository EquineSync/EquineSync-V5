# Mobile build runbook (Capacitor shell, FD-2026-09-09-23)

Status: `IN FORCE` — written 11 September 2026 for the closed production pilot. This is the script for a Claude Code session, or a person, on the founder's MacBook: it takes the repository from a checkout to an iOS simulator build, an Android debug build, the RF16 evidence package, installs on the founder's devices, and TestFlight and Google Play internal-testing uploads. The Windows laptop can do the Android half only.

The shipping app is the **Capacitor shell** under `frontend/ios` and `frontend/android`, app name `EquineSync`, identity `com.equinesync.app`, wrapping the production web build. The Expo application under `mobile/` is not the product and is not built here. Store billing posture is web Stripe only (FD-2026-09-09-13): the shell carries no purchase or upgrade call to action.

Secrets never enter the repository or this document. The vault policy (FD-OPS-036) applies to every key, certificate, keystore, and Firebase file named below.

## 0. Prerequisites (once per machine)

| Need | How |
| --- | --- |
| Xcode 26 with the iOS and watchOS platforms (dictation needs the iOS 26 SDK; the embedded Apple Watch app needs watchOS) | Mac App Store, then `xcodebuild -downloadPlatform watchOS` if it's missing; check with `xcodebuild -version` and `xcrun simctl list runtimes` |
| Apple Developer Program team on this Mac | Xcode › Settings › Accounts, signed in with the founder's Apple ID |
| Android Studio with SDK Platform 36 and build tools, and a JDK 21 | `java -version` prints 21 (Capacitor 8's Android library compiles for Java 21; a 17 JDK fails with "invalid source release: 21"); `ANDROID_HOME` set |
| Node 22 | `node -v`; use `nvm use 22` if needed. The Capacitor CLI (`cap sync`) refuses Node below 22; the web CI jobs still run on 20 |
| Python 3.11 with the backend dev requirements | `python3.11 -m venv .venv && source .venv/bin/activate && pip install -r backend/requirements-dev.txt` (see `CLAUDE.md`) |
| Maestro, for screenshot and Sentry-proof flows | `curl -Ls "https://get.maestro.mobile.dev" \| bash` |
| Devices | iPhones and iPads in Developer Mode and trusted by this Mac; Android devices with USB debugging on |

Vault entries the later steps read: the App Store Connect API key (key id, issuer id, and the `.p8` file), the Android upload keystore and its passwords, the Google Play service-account JSON, and, once FD-2026-09-11-02 is recorded, the Firebase `google-services.json` and `GoogleService-Info.plist`.

### Google account sign-in

The iPhone app uses the iOS OAuth client registered to `com.equinesync.app`. Its public client ID is in the App target’s `Info.plist`. The Google account callback and the Gmail import callback use the same registered URL scheme and different paths. Keep the separate Firebase messaging plist in place when building the app.

Configure `GOOGLE_SIGN_IN_WEB_CLIENT_ID` on the EquineSync API with a **Web application** client ID from the same Google Cloud project as the iOS client. The browser and iPhone request identity proofs for that server audience. In Google Auth Platform, register the exact HTTPS origin of the website that will show the button, including its port if applicable. The web button uses the JavaScript callback. This flow needs only the public client ID. With the API setting absent, password sign-in remains available. [Google web setup](https://developers.google.com/identity/gsi/web/guides/get-google-api-clientid) · [Google iOS backend authentication](https://developers.google.com/identity/sign-in/ios/backend-auth)

To verify a deployment, use an existing synthetic account. Sign in normally, open Account, and link Google using the account password. Sign out, choose Google, complete EquineSync MFA if enrolled, and confirm the expected account and barn. Check cancellation, then unlink from Account and verify that Google can no longer open that account. Verify the browser and a signed iPhone build separately and record the revisions and outcomes. Keep account passwords, Google tokens, and challenge responses out of the evidence.

## 1. Web build

The shell wraps `frontend/build`. Build it against the API the pilot uses.

```bash
cd frontend
npm ci --legacy-peer-deps            # React 19 against packages declaring React 18; the flag is required
REACT_APP_BACKEND_URL="https://<pilot-api-host>" npm run build
```

`REACT_APP_BACKEND_URL` is baked into the bundle at build time. For the staging rehearsal use the staging API; for the pilot build use the production API. Never point a store build at localhost.

## 2. Sync the shell

```bash
cd frontend
npx cap sync ios
npx cap sync android
```

`cap sync` copies `build/` into both native projects and installs the native plugins declared in `package.json`. Run it after every web build and after any plugin change.

## 3. iOS simulator build (RF16 evidence)

```bash
cd frontend
xcodebuild -project ios/App/App.xcodeproj -scheme App -configuration Debug \
  -destination 'generic/platform=iOS Simulator' \
  CODE_SIGNING_ALLOWED=NO build
```

Don't add `-sdk iphonesimulator` (or `-sdk iphoneos` to an archive). Since 2 Nov 2026 the iPhone app embeds the Apple Watch app (FF-48-R004), and `-sdk` forces every target onto the iOS SDK, so the watch's icon catalog fails with "did not have any applicable content". The `-destination` picks the right SDK for each target. For a release archive use `-destination 'generic/platform=iOS'`.

Leave DerivedData at its default location: the RF16 report looks for `~/Library/Developer/Xcode/DerivedData/App-*/Build/Products/Debug-iphonesimulator/App.app`.

## 4. Android debug build (RF16 evidence)

```bash
cd frontend/android
./gradlew assembleDebug --no-daemon
ls app/build/outputs/apk/debug/app-debug.apk
```

## 5. RF16 evidence package

With the web build, the simulator build, and the debug APK present:

```bash
cd <repo root>
source .venv/bin/activate
python backend/scripts/build_rf16_pwa_native_app_store_readiness.py \
  --output outputs/rf16_pwa_native_app_store_readiness_report.md \
  --zip-output outputs/rf16_pwa_native_app_store_readiness_package.zip \
  --fail-on-source-blockers
```

The report's overall status should read `ready` on the Mac (every build row present). Commit the report as `docs/mobile/rf16_pwa_native_app_store_readiness_report.md` through a pull request (`outputs/` is git-ignored); the zip is an artifact, not a commit. The committed copy from 11 Sep 2026 came from the workflow's run 34637819822. The same script runs on the GitHub Actions macOS workflow (`.github/workflows/native-builds.yml`, manual dispatch) so the evidence is reproducible without this machine.

## 6. Run on the founder's devices

```bash
cd frontend
npx cap run ios --list          # simulators and connected iPhones and iPads
npx cap run ios --target "<udid>"
npx cap run android --list      # emulators and connected Android devices
npx cap run android --target "<serial>"
```

For a physical iPhone or iPad the first run needs a development signing team: open `ios/App/App.xcodeproj` in Xcode once, select the team under Signing & Capabilities, and let Xcode create the development profile. The bundle identifier stays `com.equinesync.app`.

Walk the pilot surfaces on each device class (phone, tablet, Android) and record findings as tickets per `docs/PILOT_SUPPORT_RUNBOOK.md`. Screenshots for the BN2 mobile matrix and the store listings are taken here; keep them redacted per `docs/PILOT_EVIDENCE_PRIVACY_PROTOCOL.md` (test accounts only).

## 7. TestFlight

**Since 2 Nov 2026 the usual route is GitHub** (founder decision): Actions › **iOS TestFlight** › Run workflow, on `main`. An archive needs about 11 GB free, more than the founder's Mac can spare. The workflow (`.github/workflows/ios-testflight.yml`) runs on a macOS runner with Xcode 26.3. It builds the web bundle for the server you pick (staging or production), syncs the iOS shell, and archives with automatic signing through the App Store Connect API key. The upload step signs with Apple's cloud-managed distribution certificate. The archive step uses Xcode's development signing, which on a fresh runner creates a development certificate each run ("Created via API" in Certificates) and needs development profiles for the iPhone and watch apps. Since 3 Nov 2026 a late step revokes that certificate again, found by serial number among the certificates whose private key is in the runner's keychain (`.github/scripts/revoke_run_dev_cert.py`, standard library and the runner's openssl, nothing downloaded), so they don't pile up. It never touches any other certificate, and a revoke that fails, or a successful archive after which no such certificate is found, only adds a warning to the run. If a run shows that warning, revoke the leftover "Created via API" development certificate in the developer portal by hand. The two made by the first runs on 3 Nov predate this step and are revoked by hand the same way. If the archive can't get a watch development profile, the follow-up is to sign the archive with one stored certificate instead. **Run it with upload off first** after any signing change. It then checks the archive (the watch app is embedded, both apps carry the build number you gave, the bundle points at the chosen server) and uploads only when **upload** is ticked.

- **Build number:** higher than the last upload of the same version. Read it in App Store Connect › TestFlight. The workflow sets it for the iPhone and watch apps together, so don't edit the project for it.
- **Launch wave (`launch_wave`):** off by default. On, the web bundle is built with the mascot's two switches set to `true` (see the workflow's Web build step), so this build shows the once-a-day launch wave and the mascot's badge on its two approved cards, the empty-barn card and the setup-complete panel, as production web already does. The phone app bundles the web build, so this is chosen per build; the web never shows the wave.
- **Protected environment `testflight`**, set up once, **in this order, before the workflow is first run**. A dispatch before setup would create the environment with no rules.
  1. Settings › Environments › New environment `testflight`.
  2. Deployment branches: selected branches, `main` only.
  3. Required reviewers: the founder. Leave **Prevent self-review** off: the founder's account both starts and approves runs, so with it on nobody could approve.
  4. Turn off **Allow administrators to bypass**. The founder's account is an admin, and agent sessions use the same GitHub login.
  5. Add the four secrets below as **environment secrets** of `testflight`.
  6. Confirm that no repository or organization secret has these names or holds these values. GitHub never shows secret values, so check the names; the founder confirms nothing else holds them. A copy there could be read by any workflow outside the environment.

  **Who does what (founder decision, 2 Nov 2026).** At the founder's request, Cowork may do steps 1–4 and 6 in the founder's signed-in browser, start runs, and type each secret's *name* in step 5. **The founder pastes every secret value and approves every run in person.** GitHub's secret Value box shows a pasted value in plain text, so after typing a name Cowork hands the browser to the founder, who pastes and clicks **Add secret**; Cowork takes no screenshot and does nothing in the browser until the founder says the secret is saved. No agent session pastes, reads or prints a secret value, or approves or rejects a run. No agent session changes the environment's rules unless the founder asks. Agent sessions share the founder's admin GitHub login, so these rules hold only by that discipline: the founder checks the saved rules after setup. While they hold, only jobs on `main` that the founder approves can read the secrets.
- **The environment secrets** (never printed):
  - `ASC_API_KEY_ID`: the Admin App Store Connect key's id. In 1Password it's `APPLE_ASC_API_KEY_ID` in the Employee vault.
  - `ASC_API_ISSUER_ID`: the issuer id. In 1Password it's `APPLE_ASC_API_ISSUER_ID` in EquineSync Development.
  - `ASC_API_KEY_P8_B64`: that key's `.p8` file, base64. In 1Password it's the document `APPLE_ASC_API_KEY_P8` in the Employee vault.
  - `IOS_GOOGLE_SERVICE_INFO_PLIST_B64`: `frontend/ios/App/App/GoogleService-Info.plist` from the founder's Mac, base64.

  To paste a value without it appearing in a terminal, the founder runs these from the main checkout (`~/EquineSync-V5`; the Firebase config is gitignored and isn't in worktrees), pastes into the secret's Value box, then copies something harmless before handing the browser back:

  ```bash
  op read "op://Employee/APPLE_ASC_API_KEY_ID/credential" | tr -d '\n' | pbcopy
  op read "op://EquineSync Development/APPLE_ASC_API_ISSUER_ID/credential" | tr -d '\n' | pbcopy
  op document get APPLE_ASC_API_KEY_P8 --vault Employee | base64 | tr -d '\n' | pbcopy
  base64 -i frontend/ios/App/App/GoogleService-Info.plist | tr -d '\n' | pbcopy
  ```
- **What happens to the private files:** the workflow writes the key and the Firebase config to the runner, uses them, and deletes them in its last step even if a step fails. Runners are discarded after each job.
- **Cost:** macOS runner minutes are billed at a multiple of Linux minutes, and one run takes about 20–30 minutes.

The local route below still works on a Mac with enough disk.

1. Create the App Store Connect record for `com.equinesync.app` once (Cowork workstream A). Bump `MARKETING_VERSION` and `CURRENT_PROJECT_VERSION` in the Xcode project for every upload.
2. Archive and export with the App Store Connect API key from the vault (never the Apple ID password):

```bash
cd frontend
xcodebuild -project ios/App/App.xcodeproj -scheme App -configuration Release \
  -destination 'generic/platform=iOS' -archivePath build/App.xcarchive archive
xcodebuild -exportArchive -archivePath build/App.xcarchive \
  -exportOptionsPlist ios/ExportOptions.plist -exportPath build/export \
  -allowProvisioningUpdates \
  -authenticationKeyPath "<path to AuthKey_XXXX.p8 from the vault>" \
  -authenticationKeyID "<key id>" -authenticationKeyIssuerID "<issuer id>"
xcrun altool --upload-app --type ios --file build/export/App.ipa \
  --apiKey "<key id>" --apiIssuer "<issuer id>"
```

`ios/ExportOptions.plist` uses `method` `app-store-connect` and `destination` `export`; create it once and commit it (it holds no secret).
3. In App Store Connect, add the build to the `Pilot` internal tester group. Internal testers need no review; external groups do.

## 8. Google Play internal testing

1. Create the Play Console app and the `Pilot` internal testing track once (Cowork workstream A). Bump `versionCode` and `versionName` in `android/app/build.gradle` for every upload.
2. Sign with the upload keystore from the vault. Keep the keystore and its passwords out of the repository; reference them through `~/.gradle/gradle.properties` or environment variables that `android/app/build.gradle`'s signing config reads.

```bash
cd frontend/android
./gradlew bundleRelease --no-daemon
ls app/build/outputs/bundle/release/app-release.aab
```

3. Upload the AAB to the internal testing track in the Play Console (or with `fastlane supply` using the service-account JSON from the vault) and add the pilot testers' Google accounts.

## 9. Push notifications and error reports (FD-2026-09-11-02)

The shell delivers push through **Firebase Cloud Messaging on both platforms** (`@capacitor-firebase/messaging`, which returns an FCM token on iOS and Android) and reports errors in the web app it carries through the **Sentry Capacitor SDK**. Both packages are in `frontend/package.json`; `npm ci --legacy-peer-deps` installs them and `npx cap sync` adds the native code.

What a report may contain is set in `frontend/src/lib/monitoringContent.js`, for the website and the shell alike: the error's type, its stack, the route, the kind and time of each step before it, and the browser's user agent, which names the system. Error text, element labels, query strings and other typed words are dropped. Screen recordings are off for sessions and for errors (`REACT_APP_SENTRY_REPLAY_SESSION_SAMPLE_RATE` and `REACT_APP_SENTRY_REPLAY_ON_ERROR_SAMPLE_RATE`, both 0 when unset); those rules do not reach inside a recording, so leave both unset unless a privacy review approves one. Native crash reports are off: `frontend/src/monitoring.js` passes `enableNative: false`, because the native SDK would send its own reports (crash text, native button and screen titles, native requests) without passing that file. So a crash, a hang or a forced stop in native code does not reach Sentry; look for it in App Store Connect and the Play Console. Set `REACT_APP_SENTRY_RELEASE` for a shell build, or its reports carry no version: nothing fills it from the native app any more. Turning native reports on needs rules written in the iOS and Android projects first.

Firebase files, from the vault, never committed (both paths are ignored by git):

- `frontend/android/app/google-services.json`
- `frontend/ios/App/App/GoogleService-Info.plist` (add it to the App target in Xcode once: File › Add Files to "App", copy if needed, target App)

One-time native steps:

- Firebase console: the Android app `com.equinesync.app` and the iOS app `com.equinesync.app` exist, and the APNs authentication key is uploaded to the iOS app (Cowork workstream A).
- Xcode: enable the **Push Notifications** capability and **Background Modes › Remote notifications** on the App target; this writes the entitlement file, which is committed.
- Android: nothing beyond the file; `android/app/build.gradle` applies the Google services plugin when `google-services.json` is present.
- iOS, beyond the file and the capability: `App/AppDelegate.swift` forwards the two APNs registration callbacks through the Capacitor notification names (`capacitorDidRegisterForRemoteNotifications`, `capacitorDidFailToRegisterForRemoteNotifications`), which `@capacitor-firebase/messaging` needs to pair the APNs token with an FCM token (plugin README, iOS section). Committed on 12 Sep 2026; without it the shell never obtains a token. The README's third callback (silent data-only messages) is deliberately not wired: RF16 adds no native background processing.
- Firebase keeps two APNs authentication key slots per iOS app, Development and Production, and picks
  one by the push environment of the build that registered the token. A Debug build installed from Xcode
  uses a development profile (`aps-environment` = development), so it needs the Development slot; TestFlight
  and App Store builds use the Production slot. Upload the same `.p8` to both. Firebase does not verify that
  an uploaded file matches the typed Key ID: on 13 Sep 2026 a wrong file in the Development slot produced
  `401 UNAUTHENTICATED / THIRD_PARTY_AUTH_ERROR` on every send while Apple accepted the vault key directly;
  re-uploading the vault file (`APPLE_APNS_KEY_P8`, Key ID LSU9MK656R, Team D9UV2ZSFR5) fixed it at once.
  Signing out and in does not always mint a new FCM token; a reinstall does.
- API CORS for the shells: the iOS shell's origin is `capacitor://localhost` and the Android shell's is `https://localhost`. Neither is in `CANONICAL_PRODUCTION_CORS_ORIGINS` (`backend/core/config.py`) or the Render `CORS_ORIGINS` value (`render.yaml`), so the pilot API rejects the shells' requests at the preflight until both origins are added. Found on 12 Sep 2026 against the local API; the local proof set `CORS_ORIGINS` explicitly.
- Android emulator proofs need a Google APIs system image (`system-images;android-36;google_apis;arm64-v8a`): on the plain AOSP image Firebase Cloud Messaging logs "Google Play services missing" and never returns a token. The emulator may also still carry the retired Expo harness under the same package id `com.equinesync.app`; `adb uninstall com.equinesync.app` before installing the shell, since the debug signatures differ and `adb install -r` fails.
- The web app has no `appUrlOpen` handler, so no route inside the shell can be reached by URL; the monitoring-proof route is opened for the proof by pointing Capacitor's `server.url` at a local web server for that build only (never committed).

Backend, on the pilot service (vault values): `FCM_PROJECT_ID` (the Firebase project id) and `FCM_SERVICE_ACCOUNT_FILE` (path to the service-account JSON placed on the service as a secret file). Until both are set, the founder's push proof answers 503 `fcm_not_configured`; delivery beyond the proof stays gated by the notification flags.

Proof on a device: sign in on an iPhone and an Android as a barn manager, confirm the notification permission prompt, then run the founder's push proof (`POST /api/notifications/push-proof/send-me`, the same generic body the Expo harness used) and confirm the banner arrives on both. The Sentry proof is the web monitoring-proof page opened inside the shell; the event carries `service=equinesync-shell` and the platform tag.

### 9.1 The shells' origin (founder decisions, 12 and 14 Sep 2026)

`frontend/capacitor.config.json` sets `server.hostname` to `www.equine-sync.com` (the canonical web host
from cutover, cutover plan section 4.6; it was `app.equine-sync.com` until 16 Sep 2026), so the shells serve
the bundled web app as the canonical web host instead of `localhost`. The Android shell's origin is therefore
`https://www.equine-sync.com`, the first entry of `CANONICAL_PRODUCTION_CORS_ORIGINS`. iOS cannot use `http`
or `https` as its local scheme (WKWebView reserves them), so the iOS shell's origin is
`capacitor://www.equine-sync.com`, also canonical; only a Capacitor iOS app can present that scheme. The
previous `app.equine-sync.com` origins stay in the list for one release so an installed shell built before
the change keeps working; remove them once the first `www`-origin build is on TestFlight and Play. Because
the hostname is baked into the build, `npx cap sync` and a fresh build of both shells are required after
this change (the synced copies under `ios/` and `android/` are gitignored). No per-service `CORS_ORIGINS`
edit is needed, and no generic `localhost` origin is allowed. A side
effect worth knowing: `window.location.origin` inside the shell is now the real web host, so return and
share URLs the app builds from it are valid. Links to the web host open inside the shell.

## 10. What to commit and what never to

- Commit: the RF16 report under `outputs/`, `ios/ExportOptions.plist`, version bumps, and any shell change made through `cap sync`.
- Never commit: `frontend/build`, `frontend/android/local.properties`, `frontend/android/app/build`, DerivedData, `.ipa`, `.aab`, `.apk`, keystores, `.p8` keys, Firebase config files, or screenshots that show a real account.

## 11. Store subscriptions (FD-2026-09-11-03)

Subscriptions are sold inside the shell through Apple In-App Purchase and Google Play Billing with RevenueCat as the store-billing layer; every priced tier at web parity, product ids `com.equinesync.app.<tier>.<monthly|six_month|annual>` identical on both stores (`backend/core/store_subscriptions.py` lists them: `python -c "from core.store_subscriptions import store_product_catalog; print(store_product_catalog())"` from `backend/`). Apple's price list ends at $1,000.00, so the three tiers whose annual price exceeds it sell a different term in the stores (FD-2026-09-14-01): Advanced Barn and Trainer + Lesson Program 50 sell monthly and **six-month** (the web sells the same six-month term at the same price), Elite Barn sells monthly only; their annual prices stay web-only. Sandbox during the pilot (FD-2026-09-11-04).

### 11.1 The webhook (built, slice 2)

The backend receives RevenueCat events at `POST /api/webhook/store-subscriptions` (`backend/routes/store_subscriptions_webhook.py`). Configure it once in the RevenueCat dashboard, Integrations › Webhooks:

- URL: `https://<api host>/api/webhook/store-subscriptions`.
- Authorization header value: the vault entry `REVENUECAT_WEBHOOK_SECRET`, set on the same service as an environment variable. Set `REVENUECAT_WEBHOOK_ENABLED=true` for an enabled receiver. An enabled receiver requires a usable secret at startup in every environment. A wrong header returns 401. An explicit `false` disables deliveries (503). Existing installations with only the secret set remain enabled.
- Send all event types; the receiver acknowledges and ignores the ones it does not act on.

The app user id RevenueCat carries must be the EquineSync user id: the shell calls `Purchases.logIn(user.id)` after sign-in and before any purchase (slice 4). A purchase that started anonymously resolves through RevenueCat's aliases. An event for a user the backend does not know answers 503 and RevenueCat retries.

What the receiver does with each event is documented at the top of the route module; the states it writes are the ones the Stripe webhook writes (`active`, `trialing`, `past_due`, `paused`, `canceled` with `cancel_at_period_end`), so nothing downstream learns which source sold the subscription. A store event that would activate an account already holding an active Stripe subscription does not displace it: the store row is written with `source_conflict`, the audit entry `store_subscription.source_conflict` is recorded, and support refunds through the store (`docs/PILOT_SUPPORT_RUNBOOK.md`). Raw store transaction identifiers are hashed before they land anywhere.

### 11.2 The shell purchase flow (built, slice 4)

`frontend/src/native/storeBilling.js` wraps the RevenueCat Capacitor SDK (`@revenuecat/purchases-capacitor` and `@revenuecat/purchases-capacitor-ui`, exact pins in `frontend/package.json`); `cap sync` adds the native code, as it does for push and Sentry. Nothing runs in a plain browser.

- **Keys, at build time from the vault, never on the service and never committed**: `REACT_APP_REVENUECAT_KEY_IOS` and `REACT_APP_REVENUECAT_KEY_ANDROID` (the apps' public SDK keys). For a build against RevenueCat's Test Store (no store agreements needed; simulators and devices), set `REACT_APP_REVENUECAT_KEY_TEST_STORE` and `REACT_APP_REVENUECAT_USE_TEST_STORE=true`. A build without a key shows "In-app subscriptions are not available in this build" and offers nothing to buy.
- **Identity**: the SDK is configured once per app run and `logIn(user.id)` runs whenever a session is live, before any purchase; logout calls `logOut`. This is the app user id contract the webhook receiver relies on.
- **Purchase**: the membership page (`/billing/subscription`) lists the priced tiers; choosing one presents RevenueCat's paywall for the offering named after the plan code, which shows the packages the store sells for that tier (monthly and annual; monthly and six-month for Advanced Barn and Trainer + Lesson Program 50; monthly only for Elite Barn) and runs the native purchase sheet. The backend maps a six-month purchase from the product id suffix, not from the RevenueCat package identifier, so `$rc_six_month` needs no receiver change. Sign-up inside the shell hands the chosen tier to that page (`?store_tier=`). Enterprise and Community Program never appear in the shell.
- **After the purchase** the backend is the source of truth: the shell polls `/subscriptions/me` until the webhook has written the store row (usually seconds), then reloads.
- **Restore** ("Restore purchases", always visible in the shell) calls `restorePurchases`; **manage** ("Manage subscription", on a store-bought row) opens RevenueCat's Customer Center, which hands off to the store's own subscription management.
- **One source at a time**: a subscription bought on the web shows "This subscription is managed outside the app" inside the shell with no purchase or portal action; a subscription bought in the app shows "managed through the App Store / Google Play" on the web with no Stripe portal, and a web checkout for that account answers 409 (slice 1).
- **Pins**: `backend/tests/test_native_shell_store_posture.py` (the flow, the notes, no link-out) and RF16's `native_billing_present` / `native_billing_link_out_absent` / `direct_store_billing_absent` checks.

### 11.3 Products, testers, and the sandbox purchase proof (founder side)

- **Products**: one auto-renewable subscription per priced tier and cycle the stores sell, identifiers `com.equinesync.app.<tier>.<monthly|six_month|annual>`, prices at web parity; the list below is `python -c "from core.store_subscriptions import store_product_catalog; print(store_product_catalog())"` run in `backend/` on 14 Sep 2026. In RevenueCat: one entitlement and one offering per tier, identifier = plan code, packages `$rc_monthly` and `$rc_annual`, or `$rc_monthly` and `$rc_six_month` for Advanced Barn and Trainer + Lesson Program 50, or `$rc_monthly` only for Elite Barn (Cowork directive 4, FD-2026-09-14-01). Service Provider Premium annual is $179.99 on the web and in the stores ($180.00 is not an Apple price point; D-13, FD-2026-09-14-01). The three annual products created before the ceiling was known (Advanced Barn, Elite Barn, Trainer + Lesson Program 50) stay in App Store Connect unpriced and unattached in RevenueCat: never delete them, a deleted product id can never be reused. App Store Connect requires the first subscription to be submitted together with a new app version, so the first TestFlight build after the products exist carries them through App Review.

  | Tier | Cycle | Product id (both stores) | Price |
  | --- | --- | --- | --- |
  | `individual_owner` | monthly | `com.equinesync.app.individual_owner.monthly` | $14.99 |
  | `individual_owner` | annual | `com.equinesync.app.individual_owner.annual` | $149.00 |
  | `service_provider_premium` | monthly | `com.equinesync.app.service_provider_premium.monthly` | $15.00 |
  | `service_provider_premium` | annual | `com.equinesync.app.service_provider_premium.annual` | $179.99 |
  | `private_owner_plus` | monthly | `com.equinesync.app.private_owner_plus.monthly` | $29.99 |
  | `private_owner_plus` | annual | `com.equinesync.app.private_owner_plus.annual` | $299.00 |
  | `starter_barn` | monthly | `com.equinesync.app.starter_barn.monthly` | $69.99 |
  | `starter_barn` | annual | `com.equinesync.app.starter_barn.annual` | $699.00 |
  | `advanced_barn` | monthly | `com.equinesync.app.advanced_barn.monthly` | $149.99 |
  | `advanced_barn` | six_month | `com.equinesync.app.advanced_barn.six_month` | $749.99 |
  | `elite_barn` | monthly | `com.equinesync.app.elite_barn.monthly` | $299.99 |
  | `trainer_no_lesson` | monthly | `com.equinesync.app.trainer_no_lesson.monthly` | $59.99 |
  | `trainer_no_lesson` | annual | `com.equinesync.app.trainer_no_lesson.annual` | $599.00 |
  | `trainer_lesson_15` | monthly | `com.equinesync.app.trainer_lesson_15.monthly` | $99.99 |
  | `trainer_lesson_15` | annual | `com.equinesync.app.trainer_lesson_15.annual` | $999.00 |
  | `trainer_lesson_50` | monthly | `com.equinesync.app.trainer_lesson_50.monthly` | $179.99 |
  | `trainer_lesson_50` | six_month | `com.equinesync.app.trainer_lesson_50.six_month` | $899.99 |
- **Testers**: App Store Connect › Users and Access › Sandbox testers for the founder and pilot testers; Play Console › License testing for the same accounts on the `Pilot` internal track. Test Store builds need neither.
- **The sandbox purchase proof (FD-2026-09-11-04)**: on an iPhone and an Android, signed in as a test account, open Membership, choose a plan, complete the sandbox purchase sheet, and confirm the page shows the plan active with "Manage subscription"; then `GET /api/subscriptions/me` (with the account's token) shows `billing_provider` `apple` or `google`, `store_environment` `sandbox`, and the plan. Record the plan, state, and amount only, never a transaction identifier or a screenshot of the store sheet with account details. Then "Restore purchases" on a second device signed in as the same account shows the plan there too. This proof moves the rubric item `store_subscriptions` to gated; the live activation proof at the public release moves it to launch-ready.

