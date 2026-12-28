# Native capability matrix (FF-39-R010)

Source: `main` at `854ad6d1`, 27 December 2026. It is the native companion to
`docs/WEB_PWA_CAPABILITY_MATRIX.md` (FF-39-R011). A capability is listed only when
the source provides it. `backend/tests/test_native_capability_matrix.py` pins
each figure below to the file it comes from, so a change to a floor, a build
number or a native module fails until this matrix changes with it.

**No device run is recorded for any row.** "Supported" rests on the source alone.
The row also asks for one approved iOS run and one approved Android run at the
release build. Those are owed, and each needs a signed build on a real device
(`docs/MOBILE_BUILD_RUNBOOK.md`). A simulator or emulator run counts only as
that, and is labelled so where it is recorded.

## The shells

The shipping app is the Capacitor shell (`frontend/capacitor.config.json`,
`appId` `com.equinesync.app`). It loads the web build bundled into the app
(`webDir: build`). The Expo project under `mobile/` is not the product.

| | iOS | Android | Source |
| --- | --- | --- | --- |
| Lowest OS | iOS 15.0 | Android 7.0 (API 24) | `frontend/ios/App/App.xcodeproj/project.pbxproj` (`IPHONEOS_DEPLOYMENT_TARGET`); `frontend/android/variables.gradle` (`minSdkVersion`) |
| Built against | The iOS 26 SDK (Xcode 26, `docs/MOBILE_BUILD_RUNBOOK.md` section 0) | API 36 (`compileSdkVersion`, `targetSdkVersion`) | runbook; `frontend/android/variables.gradle` |
| App build in source | 1.0.2 (build 2) | 1.0.1 (version code 2) | `project.pbxproj` (`MARKETING_VERSION`, `CURRENT_PROJECT_VERSION`); `frontend/android/app/build.gradle` (`versionName`, `versionCode`) |
| Companion | Apple Watch app, watchOS 10.0 (`EquineSyncWatch`) | none | `project.pbxproj` (`WATCHOS_DEPLOYMENT_TARGET`) |
| Background mode | `remote-notification` only | None in the app's own manifest, which asks only for `INTERNET`; plugins merge their own | `frontend/ios/App/App/Info.plist` (`UIBackgroundModes`); `frontend/android/app/src/main/AndroidManifest.xml` |

The build in source is what the next build from this commit carries. Which
store build counts as "the release" for the device runs is a release-owner
decision, recorded with the runs.

## Native actions, and what replaces each elsewhere

Each row names the module under `frontend/src/native/` that offers it. A module
outside the shell does nothing, so the web build never depends on it.

| Action | iOS app | Android app | Web, or the other app | Module and gate |
| --- | --- | --- | --- | --- |
| Phone notifications (FCM) | Supported. Registered at each sign-in, turned off at sign-out (`frontend/src/context/AuthContext.jsx`) | Supported, the same | No push in the browser (web matrix). A notice's other channels follow the person's notification settings | `pushRegistration.js`; needs the Firebase files in the build (runbook section 9); a shell without the plugin does nothing |
| Google account sign-in | Supported, through the native Google sign-in plugin | Not offered | The website's Google button; password sign-in everywhere | `googleAccountSignIn.js` (`GoogleAccountSignInPlugin.swift`); iOS only |
| Gmail import sign-in | Supported, in the system browser sheet, returning through the app's URL scheme | Not offered | The website opens Google in the browser | `gmailSignIn.js` (scheme in `Info.plist`); `HLC_FEATURES=inbox_gmail` on the server |
| On-device dictation | Supported on iOS 26 and later only (`#available(iOS 26.0, *)`); the audio never leaves the phone | Not offered: the keyboard's own dictation | The keyboard's own dictation | `dictation.js` (`Voice/DictationPlugin.swift`); offered only while `GET /ai/voice-capture` answers, which is 404 unless `AI_FEATURES` names `voice_capture` |
| Siri voice actions (App Intents) | Supported on iOS 16 and later (`@available(iOS 16.0, *)`) | None | None: the same work is done in the app | `voiceSession.js` (`Voice/`); `VOICE_FEATURES=siri` on the server (`docs/SIRI_VOICE_ACTIONS.md`) |
| Apple Watch glance and acknowledgement | Supported through the paired iPhone; the watch holds no sign-in | None | None | `Voice/WatchBridge.swift`; `AI_FEATURES=watch` on the server |
| Store subscriptions | Offered only in a build made with a RevenueCat key | The same | Stripe Checkout and the Stripe portal, web only. A shell build without the key offers nothing to buy | `storeBilling.js` (`REACT_APP_REVENUECAT_KEY_IOS` / `_ANDROID`, read at build time) |
| Open or reload with no connection | The bundled app opens; anything that needs the server waits | The same | Web only: reloading needs a connection (no service worker) | Capacitor `webDir` |
| Queued field work while offline | Supported, as on the web | Supported, as on the web | Supported while the page stays open | `frontend/src/lib/writeQueue.js` (web matrix) |

Two shell behaviours are presentation only, with no action of their own:
`shellViewport.js` pins the viewport scale inside the shell, and `systemBars.js`
sets the system bar style.

## What the device runs must show

For each platform, at the build the release owner names:

1. The app opens on the lowest OS listed above, or the run records the lowest OS it was tried on.
2. A phone notification arrives after sign-in and stops after sign-out.
3. Each iOS-only row either works or, where its server switch is off, is not offered.
4. With the connection off, the bundled app opens and queued field work waits, then sends when the connection returns.
5. Each row the run did not cover is listed as not run.

Record the exact build, device, OS version, date, and each outcome.
