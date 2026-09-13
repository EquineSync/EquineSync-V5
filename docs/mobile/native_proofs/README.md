# Native proofs, 12 Sep 2026 (founder's Mac)

Evidence for the FD-2026-09-11-02 push and crash-monitoring proofs and the FD-2026-09-11-04 sandbox
purchase run, captured on the local V5 build against the local API, signed in as seeded local test
accounts only (`backend/scripts/seed_local_demo_test_accounts.py`). No production or pilot data.
Full account of the run: PR #99 and `docs/MOBILE_BUILD_RUNBOOK.md` section 9.

| File | Surface | What it shows |
| --- | --- | --- |
| `android-emulator-push-proof.jpg` | Android 16 Google APIs emulator, barn manager | the founder's push proof delivered through Firebase Cloud Messaging (API 200, FCM 200) in the notification shade |
| `ios-simulator-sentry-proof.jpg` | iPhone 17 Pro Max simulator, iOS 26.5 | the monitoring-proof page inside the shell after sending; Sentry issue `EQUINESYNC-WEB-6`, `service=equinesync-shell`, `environment=native-proof` |
| `android-emulator-test-store-purchase-sheet.jpg` | Android emulator, individual owner | RevenueCat Test Store sheet for `com.equinesync.app.individual_owner.monthly` (simulated, no money moves) |
| `android-emulator-test-store-purchased.jpg` | same | the shell after the simulated purchase resolved `purchased` |

Not proven here: push delivery to an iOS device. The iOS shell registered an FCM token from the
simulator, but Firebase answered `401 UNAUTHENTICATED / THIRD_PARTY_AUTH_ERROR` on send, which is
Firebase failing to authenticate with Apple's push service for this app (the APNs authentication key
upload in the Firebase console, Cowork workstream A). The iPhone install itself waits on an Apple ID
signed into Xcode for automatic provisioning. Plan activation after the Test Store purchase is not
shown because RevenueCat's webhook targets the pilot API, not the local one.
