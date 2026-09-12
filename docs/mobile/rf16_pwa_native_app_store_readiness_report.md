# RF16 PWA, Native App, App Store, and Google Play Readiness Report

Phase: `RF16`
Generated at: `2026-09-11T23:54:26.492363+00:00`
Overall status: `ready`

## Source Evidence

| Key | Label | Status | Evidence |
| --- | --- | --- | --- |
| web_manifest | Web/PWA manifest metadata | ready | Web manifest remains available for web/PWA metadata evidence. |
| capacitor_config | Capacitor config | ready | Capacitor config defines native shell identity and build web directory. |
| capacitor_dependencies | Capacitor package dependencies | ready | Frontend package declares Capacitor core, CLI, iOS, and Android packages. |
| ios_project_shell | iOS native project shell | ready | Capacitor iOS Xcode project shell exists. |
| ios_app_config | iOS app config | ready | iOS app plist exists with launch storyboard and main storyboard references. |
| ios_storyboards | iOS bridge storyboards | ready | iOS bridge storyboard exists and points at Capacitor's bridge controller. |
| ios_launch_assets | iOS launch assets | ready | iOS launch asset catalog exists for the generated shell. |
| ios_spm_source | iOS Swift Package shell | ready | iOS Swift Package source exists for Capacitor shell integration. |
| android_project_shell | Android native project shell | ready | Capacitor Android Gradle project shell exists. |
| android_identity | Android app identity | ready | Android app namespace and application id match the RF16 identity default. |
| android_manifest | Android manifest | ready | Android manifest declares only the shell-required internet permission and launch activity. |
| android_main_activity | Android MainActivity | ready | Android MainActivity exists under the EquineSync package. |
| android_resources | Android app resources | ready | Android resource strings carry the EquineSync app name and package identity. |
| android_gradle_wrapper | Android Gradle wrapper | ready | Android Gradle wrapper metadata exists for local native builds once Java/JDK is available. |
| android_test_identity | Android generated test identity | ready | Android generated instrumentation test identity matches the EquineSync package. |
| native_billing_present | Store billing purchase flow (RevenueCat) | ready | The shell sells subscriptions through RevenueCat (FD-2026-09-11-03): paywall, restore, Customer Center, app user id = EquineSync user id. |

## Local Build Evidence

| Key | Label | Status | Evidence |
| --- | --- | --- | --- |
| web_build_output | Frontend production build output | ready | frontend/build/index.html exists after RF16 web build. |
| ios_local_build_toolchain | iOS local build toolchain | ready | Xcode 16.4 |
| ios_simulator_build_output | iOS simulator build output | ready | /Users/runner/Library/Developer/Xcode/DerivedData/App-bpfxwzbtgspfycdygtjbrmwmuyql/Build/Products/Debug-iphonesimulator/App.app exists after RF16 iOS simulator build. |
| android_local_build_toolchain | Android local build toolchain | ready | openjdk version "21.0.12.1" 2026-08-18 LTS |
| android_debug_build_output | Android debug build output | ready | frontend/android/app/build/outputs/apk/debug/app-debug.apk exists after RF16 Android debug build. |

## Overclaim Guards

| Key | Label | Status | Evidence |
| --- | --- | --- | --- |
| store_submission_absent | App-store submission artifacts | absent | RF16 does not add App Store Connect or Google Play submission automation. |
| direct_store_billing_absent | Direct StoreKit or Play Billing code | absent | Store billing goes through RevenueCat (FD-2026-09-11-03); the shell sources carry no direct StoreKit or Play Billing implementation. |
| native_billing_link_out_absent | Link-outs from the shell to web checkout | absent | The shell never directs a user to buy on the web (FD-2026-09-11-03; store review posture). |
| broad_offline_native_absent | Broad native/offline claims | absent | RF16 does not add native background sync, service-worker offline shell, or universal IndexedDB storage. |

## Issues

| Severity | Category | Key | Message |
| --- | --- | --- | --- |
| - | - | - | - |

## Founder Decision Rows

| Decision | Status | Phase | Notes |
| --- | --- | --- | --- |
| Approve Capacitor as the native shell strategy. | decided 2026-09-09 | RF16, RF18 | FD-2026-09-09-23: Capacitor approved. Previously: RF16 creates shell readiness evidence but does not submit to stores. |
| Approve app identity values. | decided 2026-09-09 | RF16, RF18 | FD-2026-09-09-23: EquineSync / com.equinesync.app. Previously: RF16 defaults to EquineSync / com.equinesync.app pending final founder/legal approval. |
| Approve native billing and subscriber-access posture. | decided 2026-09-09 | RF16, RF18 | FD-2026-09-09-13 (web Stripe only, no in-app purchase) was superseded on 11 Sep 2026 by FD-2026-09-11-03: subscriptions are sold inside the apps through RevenueCat (Apple In-App Purchase, Google Play Billing), every priced tier, at web parity. The shell purchase flow is built (native_billing_present) and never links out to web checkout (native_billing_link_out_absent); store review and the founder's sandbox purchase proof (FD-2026-09-11-04) establish compliance, not this report. Previously: RF16 does not implement Apple/Google in-app purchase. |
| Approve TestFlight and Play internal-test timing. | decided 2026-09-09 | RF16, RF18 | FD-2026-09-09-23: TestFlight first, Play internal testing after the G4 window; public store release waits for launch evidence. Previously: Local Android debug and iOS simulator builds pass; TestFlight and Play internal-test timing remain founder/store decisions. |

## RF16 Boundary

- RF16 creates Capacitor native shell readiness evidence for iOS and Android.
- RF16 does not submit to App Store Connect or Google Play Console.
- RF16 does not create live Apple/Google listings, mutate providers, complete privacy labels/Data safety, or create review accounts.
- Store billing inside the shell goes through RevenueCat (FD-2026-09-11-03): this report checks that the purchase flow is present and that the shell never links out to web checkout; store review and the founder's sandbox purchase proof establish compliance.
- RF16 does not broaden RF15 offline claims or claim full offline/native behavior.
- Current launch claims may say a Capacitor shell exists only to the extent supported by this report. They must not say EquineSync is available in the App Store or Google Play, submitted for review, approved for TestFlight/Play internal testing, or approved by store review for in-app purchase.
