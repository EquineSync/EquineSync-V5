# Mobile build runbook (Capacitor shell, FD-2026-09-09-23)

Status: `IN FORCE` — written 11 September 2026 for the closed production pilot. This is the script for a Claude Code session, or a person, on the founder's MacBook: it takes the repository from a checkout to an iOS simulator build, an Android debug build, the RF16 evidence package, installs on the founder's devices, and TestFlight and Google Play internal-testing uploads. The Windows laptop can do the Android half only.

The shipping app is the **Capacitor shell** under `frontend/ios` and `frontend/android`, app name `EquineSync`, identity `com.equinesync.app`, wrapping the production web build. The Expo application under `mobile/` is not the product and is not built here. Store billing posture is web Stripe only (FD-2026-09-09-13): the shell carries no purchase or upgrade call to action.

Secrets never enter the repository or this document. The vault policy (FD-OPS-036) applies to every key, certificate, keystore, and Firebase file named below.

## 0. Prerequisites (once per machine)

| Need | How |
| --- | --- |
| Xcode 16 or later with the iOS simulator runtime | Mac App Store, then `xcodebuild -version` and `xcrun simctl list runtimes` |
| Apple Developer Program team on this Mac | Xcode › Settings › Accounts, signed in with the founder's Apple ID |
| Android Studio with SDK Platform 35 and build tools, and a JDK 17 | `java -version` prints 17; `ANDROID_HOME` set |
| Node 20 | `node -v`; use `nvm use 20` if needed |
| Python 3.11 with the backend dev requirements | `python3.11 -m venv .venv && source .venv/bin/activate && pip install -r backend/requirements-dev.txt` (see `CLAUDE.md`) |
| Maestro, for screenshot and Sentry-proof flows | `curl -Ls "https://get.maestro.mobile.dev" \| bash` |
| Devices | iPhones and iPads in Developer Mode and trusted by this Mac; Android devices with USB debugging on |

Vault entries the later steps read: the App Store Connect API key (key id, issuer id, and the `.p8` file), the Android upload keystore and its passwords, the Google Play service-account JSON, and, once FD-2026-09-11-02 is recorded, the Firebase `google-services.json` and `GoogleService-Info.plist`.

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
  -sdk iphonesimulator -destination 'generic/platform=iOS Simulator' \
  CODE_SIGNING_ALLOWED=NO build
```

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

The report's overall status should read `ready` on the Mac (every build row present). Commit the report through a pull request; the zip is an artifact, not a commit. The same script runs on the GitHub Actions macOS workflow (`.github/workflows/native-builds.yml`, manual dispatch) so the evidence is reproducible without this machine.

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

## 9. Push notifications and crash monitoring (after FD-2026-09-11-02)

When the founder records FD-2026-09-11-02, the shell gains the Capacitor push-notifications plugin (Firebase Cloud Messaging on both platforms) and the Sentry Capacitor SDK. That change adds `google-services.json` to `android/app/` and `GoogleService-Info.plist` to `ios/App/App/`, both from the vault and both ignored by git, and an APNs key uploaded to the Firebase project. Until then the shell builds and runs without push; the backend's push delivery stays gated.

## 10. What to commit and what never to

- Commit: the RF16 report under `outputs/`, `ios/ExportOptions.plist`, version bumps, and any shell change made through `cap sync`.
- Never commit: `frontend/build`, `frontend/android/local.properties`, `frontend/android/app/build`, DerivedData, `.ipa`, `.aab`, `.apk`, keystores, `.p8` keys, Firebase config files, or screenshots that show a real account.
