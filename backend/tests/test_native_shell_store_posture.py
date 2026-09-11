"""FD-2026-09-11-02 — the Capacitor shell's store posture and wiring, pinned at source.

The shell is the single shipping app; inside it the web app offers no
purchase, upgrade, or Stripe portal call to action (FD-2026-09-09-13), it
registers a Firebase Cloud Messaging token on every live session and
disables it on logout, and native crashes reach Sentry through the Capacitor
SDK. The Expo application is a proof harness, not a product. These are
static pins over the frontend sources, the shell dependencies, and the
retirement note; the behaviour behind them is exercised by
test_fcm_push_notifications.py and by the founder's device runs.

FD-2026-09-11-03 (11 Sep 2026) supersedes the no-purchase posture: the shell
will sell subscriptions through store billing (RevenueCat). The no-purchase
pins below stay true of the source until the store-subscriptions slice lands
and rewrites them; they are not a claim about the decided product.
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "frontend"


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_the_shell_depends_on_the_firebase_messaging_and_sentry_capacitor_packages():
    package = json.loads(_read("frontend/package.json"))
    deps = package["dependencies"]
    assert "@capacitor-firebase/messaging" in deps
    assert "firebase" in deps  # the plugin's declared peer
    assert "@sentry/capacitor" in deps and "@sentry/react" in deps
    assert "@capacitor/push-notifications" not in deps  # one push plugin, not two
    lock = json.loads(_read("frontend/package-lock.json"))
    for name in ("node_modules/@capacitor-firebase/messaging", "node_modules/@sentry/capacitor", "node_modules/firebase"):
        assert name in lock["packages"], name
    # The Capacitor SDK's install-time sibling check requires @sentry/react at
    # exactly the version it was built against; a caret range drifts past it and
    # fails `npm ci`. package.json pins the exact version the lockfile resolves.
    capacitor_pin = lock["packages"]["node_modules/@sentry/capacitor"]["peerDependencies"]["@sentry/react"]
    assert deps["@sentry/react"] == capacitor_pin, (deps["@sentry/react"], capacitor_pin)
    assert lock["packages"]["node_modules/@sentry/react"]["version"] == capacitor_pin


def test_native_shell_helpers_read_the_bridge_and_carry_a_neutral_billing_note():
    src = _read("frontend/src/lib/nativeShell.js")
    assert "window.Capacitor" in src and "isNativePlatform" in src and "getPlatform" in src
    assert 'export const NATIVE_BILLING_NOTE = "Subscription changes are not available in the app."' in src
    # The user-facing note is neutral: no link, no instruction to buy elsewhere.
    note = src.split("NATIVE_BILLING_NOTE = ")[1].split("\n")[0].lower()
    for forbidden in ("http", "www.", "upgrade", "purchase", "buy", "subscribe", "web"):
        assert forbidden not in note, forbidden


def test_the_billing_page_offers_no_purchase_or_portal_action_inside_the_shell():
    ui = _read("frontend/src/pages/SubscriptionBilling.jsx")
    assert 'import { isNativeShell, NATIVE_BILLING_NOTE } from "../lib/nativeShell";' in ui
    assert "const nativeShell = isNativeShell();" in ui
    # the two actions refuse inside the shell, and the UI never renders them there
    assert ui.count("if (nativeShell) return;") == 2
    assert "{!nativeShell && SUBSCRIBABLE_TIERS.has(planTier) && !resumePending && (" in ui
    assert "{nativeShell ? (" in ui and ") : canManageStripe ? (" in ui
    assert 'data-testid="subscription-native-billing-note"' in ui
    assert 'data-testid="subscription-native-portal-note"' in ui
    assert 'data-testid="subscription-native-plan-note"' in ui
    # the web posture (Gate 7 pins) is untouched
    assert "const canManageStripe = Boolean(sub && !manualOrFreeSubscription);" in ui
    assert 'data-testid="subscription-manage-stripe-btn"' in ui


def test_the_trial_and_cancelled_banners_drop_their_membership_links_inside_the_shell():
    shell = _read("frontend/src/components/AppShell.jsx")
    assert 'import { isNativeShell } from "../lib/nativeShell";' in shell
    assert shell.count("{!isNativeShell() && (") == 2
    assert 'data-testid="trial-banner-upgrade"' in shell  # still offered on the web


def test_push_registration_uses_firebase_messaging_and_the_fcm_provider():
    push = _read("frontend/src/native/pushRegistration.js")
    assert 'await import("@capacitor-firebase/messaging")' in push
    assert 'const PROVIDER = "fcm";' in push
    assert 'api.post("/notifications/push-token", {' in push and "provider: PROVIDER," in push and "push_token: token," in push
    assert 'api.post("/notifications/push-token/disable")' in push
    assert "requestPermissions()" in push and "getToken()" in push and "deleteToken" in push
    assert "if (!isNativeShell()) return null;" in push  # never runs in a browser
    auth = _read("frontend/src/context/AuthContext.jsx")
    assert 'import { disableNativePush, registerNativePush } from "../native/pushRegistration";' in auth
    assert auth.count("registerNativePush();") == 2  # restored session and fresh login
    assert "await disableNativePush();" in auth  # before the session ends


def test_native_crashes_reach_sentry_through_the_capacitor_sdk():
    mon = _read("frontend/src/monitoring.js")
    assert 'import * as SentryCapacitor from "@sentry/capacitor";' in mon
    assert "SentryCapacitor.init(config, Sentry.init)" in mon
    assert '"equinesync-shell"' in mon and '"EquineSync native Sentry proof event"' in mon


def test_the_backend_accepts_fcm_tokens_and_the_expo_app_is_a_retired_harness():
    notifications = _read("backend/notifications.py")
    assert "from core import fcm_push" in notifications
    assert 'provider: str = Field(default="expo", max_length=16)' in notifications
    assert "if token_doc.get(\"provider\") == fcm_push.PROVIDER:" in notifications
    core = _read("backend/core/fcm_push.py")
    assert "FD-2026-09-11-02" in core and "fcm.googleapis.com/v1/projects/{project_id}/messages:send" in core
    readme = _read("mobile/README.md")
    assert "FD-2026-09-11-02" in readme and "proof harness" in readme and "not the product" in readme
    runbook = _read("docs/MOBILE_BUILD_RUNBOOK.md")
    assert "@capacitor-firebase/messaging" in runbook and "GoogleService-Info.plist" in runbook
    assert "FCM_PROJECT_ID" in runbook and "FCM_SERVICE_ACCOUNT_FILE" in runbook
    env = _read("backend/.env.example")
    assert "FCM_PROJECT_ID=" in env and "FCM_SERVICE_ACCOUNT_FILE=" in env
