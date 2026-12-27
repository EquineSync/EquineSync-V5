# `mobile/` is a proof harness, not the product (FD-2026-09-11-02)

The founder's decision of 11 September 2026 confirms the **Capacitor shell** under `frontend/ios` and `frontend/android` as the single shipping app (`EquineSync`, `com.equinesync.app`; FD-2026-09-09-23). This Expo application is retired to a proof harness: it proved native push registration and a native Sentry event against the backend, and those proofs now live in the shell.

- Push: the shell registers Firebase Cloud Messaging tokens through `frontend/src/native/pushRegistration.js` (provider `fcm`); the backend accepts them beside this harness's Expo tokens (`backend/notifications.py`, `backend/core/fcm_push.py`).
- Error reports: the shell initialises the Sentry Capacitor SDK in `frontend/src/monitoring.js` for errors in the web app it carries, with native crash reports off, and the web monitoring-proof page sends the same native proof event this harness's Maestro flows asserted.
- Builds and store uploads: `docs/MOBILE_BUILD_RUNBOOK.md`. Nothing here is built, submitted, or listed.

What stays: the source and its Maestro flows, as a record of the proofs and a fallback harness for an Expo-only experiment. What must not happen: this app must not be uploaded under the shell's identity; the store records for `com.equinesync.app` belong to the Capacitor shell.
