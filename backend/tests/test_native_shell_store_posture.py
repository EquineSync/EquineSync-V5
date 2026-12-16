"""FD-2026-09-11-02 / FD-2026-09-11-03 — the Capacitor shell's store posture and
wiring, pinned at source.

The shell is the single shipping app. Inside it the membership page sells
the priced tiers through store billing (RevenueCat: a paywall per tier,
restore, Customer Center as the manage action, app user id = EquineSync user
id, the backend confirmed through the webhook), never through a web checkout
and never with a link-out to buy elsewhere. One account holds one active
subscription from one source: a web-bought subscription shows a neutral note
inside the shell, a store-bought one shows the store note on the web with no
Stripe portal. The shell also registers a Firebase Cloud Messaging token on
every live session and reports its web errors through the Sentry Capacitor
SDK, with the native reporter off; the Expo application is a proof harness. These are static pins over the
frontend sources, the shell dependencies, and the documents; the behaviour
behind them is exercised by test_store_subscriptions_webhook.py,
test_fcm_push_notifications.py, and the founder's device proofs.
"""
from __future__ import annotations

import json
from pathlib import Path

from core.rf16_pwa_native_app_store_readiness import ROOT as RF16_ROOT, build_rf16_pwa_native_app_store_readiness

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "frontend"

# Copy the shell must never carry: a direction to buy or manage on the web.
LINK_OUT_TERMS = ("checkout.stripe", "billing.stripe", "on our website", "cheaper on the web",
                  "subscribe on the web", "visit our website")


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Dependencies
# ---------------------------------------------------------------------------

def test_the_shell_depends_on_the_revenuecat_firebase_and_sentry_capacitor_packages():
    package = json.loads(_read("frontend/package.json"))
    deps = package["dependencies"]
    assert deps["@revenuecat/purchases-capacitor"] == "13.5.1"
    assert deps["@revenuecat/purchases-capacitor-ui"] == "13.5.1"
    assert "@capacitor-firebase/messaging" in deps
    assert "firebase" in deps  # the plugin's declared peer
    assert "@sentry/capacitor" in deps and "@sentry/react" in deps
    assert "@capacitor/push-notifications" not in deps  # one push plugin, not two
    lock = json.loads(_read("frontend/package-lock.json"))
    packages = lock["packages"]
    for name in (
        "node_modules/@revenuecat/purchases-capacitor",
        "node_modules/@revenuecat/purchases-capacitor-ui",
        "node_modules/@revenuecat/purchases-typescript-internal-esm",
        "node_modules/@capacitor-firebase/messaging",
        "node_modules/@sentry/capacitor",
        "node_modules/firebase",
    ):
        assert name in packages, name
    assert packages[""]["dependencies"]["@revenuecat/purchases-capacitor"] == "13.5.1"
    assert packages[""]["dependencies"]["@revenuecat/purchases-capacitor-ui"] == "13.5.1"
    # The UI package pins the core package exactly; both resolve to the same version.
    ui = packages["node_modules/@revenuecat/purchases-capacitor-ui"]
    assert ui["version"] == packages["node_modules/@revenuecat/purchases-capacitor"]["version"] == "13.5.1"
    assert ui["peerDependencies"]["@revenuecat/purchases-capacitor"] == "13.5.1"
    assert packages["node_modules/@revenuecat/purchases-capacitor"]["dependencies"] == {
        "@revenuecat/purchases-typescript-internal-esm": "18.36.1"}
    assert packages["node_modules/@revenuecat/purchases-typescript-internal-esm"]["version"] == "18.36.1"
    # The Capacitor SDK's install-time sibling check requires @sentry/react at
    # exactly the version it was built against; a caret range drifts past it and
    # fails `npm ci`. package.json pins the exact version the lockfile resolves.
    capacitor_pin = packages["node_modules/@sentry/capacitor"]["peerDependencies"]["@sentry/react"]
    assert deps["@sentry/react"] == capacitor_pin, (deps["@sentry/react"], capacitor_pin)
    assert packages["node_modules/@sentry/react"]["version"] == capacitor_pin


# ---------------------------------------------------------------------------
# Store billing inside the shell
# ---------------------------------------------------------------------------

def test_the_shell_sells_through_revenuecat_and_identifies_the_user():
    src = _read("frontend/src/native/storeBilling.js")
    assert 'await import("@revenuecat/purchases-capacitor")' in src
    assert 'await import("@revenuecat/purchases-capacitor-ui")' in src
    assert src.count("if (!isNativeShell()) return null;") == 2  # never runs in a browser
    # keys at build time from the vault, per platform, or the Test Store key
    for name in ("REACT_APP_REVENUECAT_KEY_IOS", "REACT_APP_REVENUECAT_KEY_ANDROID",
                 "REACT_APP_REVENUECAT_KEY_TEST_STORE", "REACT_APP_REVENUECAT_USE_TEST_STORE"):
        assert f"process.env.{name}" in src, name
    assert "sk_" not in src and "test_" not in src.replace("TEST_STORE", "")  # no key values, ever
    # configure once, logIn(user.id) before any purchase, logOut with the session
    assert "await purchases.configure({ apiKey: storeBillingKey(), appUserID: userId || undefined });" in src
    assert "await purchases.logIn({ appUserID: userId });" in src
    assert "await purchases.logOut();" in src
    # one offering per tier, identifier = plan code; the paywall is the purchase step
    assert "offerings.all[planCode]" in src
    assert "await ui.presentPaywall({ offering, displayCloseButton: true });" in src
    # restore and manage
    assert "await purchases.restorePurchases();" in src
    assert "await ui.presentCustomerCenter();" in src
    # the backend is the source of truth through the webhook
    assert 'api.get("/subscriptions/me", requestConfig)' in src
    assert src.count("if (!isCurrent()) return null;") == 2  # before and after the scoped read
    assert 'export const STORE_PROVIDERS = new Set(["apple", "google"]);' in src
    auth = _read("frontend/src/context/AuthContext.jsx")
    assert 'import { configureStoreBilling, logOutStoreBilling } from "../native/storeBilling";' in auth
    assert "configureStoreBilling(data?.id);" in auth and "configureStoreBilling(data.user?.id);" in auth
    # Initial/history identity validation and refreshMe both request a fresh
    # identity. Keep the current-session guard before native identification.
    identity_request = 'const { data } = await api.get("/auth/me", currentIdentityRequest());'
    assert auth.count(identity_request) == 2
    request_options = auth[auth.index("const currentIdentityRequest ="):auth.index("export const AuthProvider")]
    assert '"Cache-Control": "no-cache, no-store"' in request_options
    assert 'Pragma: "no-cache"' in request_options
    assert '_session_check: `${Date.now()}-${++identityReadSequence}`' in request_options
    restored = auth[auth.index(identity_request):]
    assert restored.index("if (!current()) return;") < restored.index("configureStoreBilling(data?.id);")
    assert "await logOutStoreBilling();" in auth


def test_the_billing_page_sells_manages_and_restores_in_the_shell_and_keeps_one_source():
    ui = _read("frontend/src/pages/SubscriptionBilling.jsx")
    assert 'import { isNativeShell, NATIVE_BILLING_NOTE, STORE_BILLING_UNAVAILABLE_NOTE, storeManagedNote } from "../lib/nativeShell";' in ui
    assert 'from "../native/storeBilling";' in ui
    assert "const nativeShell = isNativeShell();" in ui
    assert "const storeBilling = nativeShell && storeBillingAvailable();" in ui
    # only the Stripe portal refuses inside the shell; checkout routes to the store
    assert ui.count("if (nativeShell || !current()) return;") == 1
    assert "if (nativeShell) {\n      await launchStorePurchase(tier);" in ui
    assert "await presentStorePaywall(tier);" in ui
    assert "await waitForStoreSubscription({ planCode: tier, isCurrent: current, requestConfig });" in ui
    assert "await waitForStoreSubscription({ isCurrent: current, requestConfig });" in ui
    # the priced tiers only; Enterprise and Community Program never appear in the shell
    assert ".filter((p) => SUBSCRIBABLE_TIERS.has(p.tier_code))" in ui
    assert 'data-testid="subscription-store-plan-grid"' in ui
    assert "storeMode" in ui and "const checkoutable = storeMode || isPlanCheckoutable(plan, cycle);" in ui
    # restore is always reachable in the shell; manage opens Customer Center for a store row
    assert 'data-testid="subscription-store-restore-btn"' in ui and "await restoreStorePurchases();" in ui
    assert 'data-testid="subscription-store-manage-btn"' in ui and "await openStoreCustomerCenter();" in ui
    assert "subscription-store-resume-" in ui
    # sign-up hands the chosen tier over
    assert 'params.get("store_tier")' in ui
    # one source at a time
    assert "const storeSourced = Boolean(sub && STORE_PROVIDERS.has(sub.billing_provider));" in ui
    assert "const webSourcedInShell = nativeShell && Boolean(sub) && !storeSourced && !manualOrFreeSubscription;" in ui
    assert "const canManageStripe = Boolean(sub && !manualOrFreeSubscription && !storeSourced);" in ui
    for testid in ("subscription-native-billing-note", "subscription-native-portal-note", "subscription-native-plan-note",
                   "subscription-store-managed-note", "subscription-store-managed-plan-note",
                   "subscription-store-managed-resume-note", "subscription-store-unavailable-note"):
        assert f'data-testid="{testid}"' in ui, testid
    # a build without a key offers nothing to buy
    assert "toast.error(STORE_BILLING_UNAVAILABLE_NOTE);" in ui
    # the web posture (Gate 7 pins) stays: Stripe portal for a paid web subscription
    assert 'data-testid="subscription-manage-stripe-btn"' in ui and "canManageStripe ? (" in ui
    # the quick-facts copy never mentions Stripe inside the shell
    assert 'nativeShell\n                  ? "Plans bought in the app renew, change, and cancel through your device\'s subscription settings."' in ui
    signup = _read("frontend/src/pages/Signup.jsx")
    assert 'import { isNativeShell } from "../lib/nativeShell";' in signup
    assert "navigate(`/billing/subscription?store_tier=${encodeURIComponent(tier)}`);" in signup
    assert "const cycleOk = nativeShell || isPlanCheckoutable(selectedPlan, signupCycle);" in signup


def test_native_shell_helpers_read_the_bridge_and_carry_neutral_notes():
    src = _read("frontend/src/lib/nativeShell.js")
    assert "window.Capacitor" in src and "isNativePlatform" in src and "getPlatform" in src
    assert 'export const NATIVE_BILLING_NOTE = "This subscription is managed outside the app."' in src
    assert 'export const STORE_BILLING_UNAVAILABLE_NOTE = "In-app subscriptions are not available in this build."' in src
    assert "export const storeManagedNote = (manageThrough) =>" in src
    # The in-shell notes are neutral: no link, no instruction to buy elsewhere, no web pricing.
    for const in ("NATIVE_BILLING_NOTE = ", "STORE_BILLING_UNAVAILABLE_NOTE = "):
        note = src.split(const)[1].split("\n")[0].lower()
        for forbidden in ("http", "www.", "upgrade", "purchase", "buy", "subscribe", "web", "stripe", "$"):
            assert forbidden not in note, (const, forbidden)


def test_the_banners_lead_to_the_membership_page_inside_the_shell():
    shell = _read("frontend/src/components/AppShell.jsx")
    assert 'import { isNativeShell } from "../lib/nativeShell";' in shell
    assert shell.count('href={isNativeShell() ? "/billing/subscription" : "/dashboard?upgrade=1"}') == 2
    assert 'data-testid="trial-banner-upgrade"' in shell and 'data-testid="cancelled-banner-resume"' in shell


def test_the_shell_never_links_out_to_web_checkout_and_rf16_guards_it():
    for rel in ("frontend/src/native/storeBilling.js", "frontend/src/lib/nativeShell.js",
                "frontend/src/pages/SubscriptionBilling.jsx", "frontend/src/components/AppShell.jsx",
                "frontend/src/pages/Signup.jsx"):
        text = _read(rel).lower()
        for term in LINK_OUT_TERMS:
            assert term not in text, (rel, term)
    report = build_rf16_pwa_native_app_store_readiness(RF16_ROOT)
    source = {row["key"]: row for row in report["source_rows"]}
    absence = {row["key"]: row for row in report["absence_rows"]}
    assert source["native_billing_present"]["status"] == "ready"
    assert absence["native_billing_link_out_absent"]["status"] == "absent"
    assert absence["direct_store_billing_absent"]["status"] == "absent"
    assert "native_billing_absent" not in absence


# ---------------------------------------------------------------------------
# Push, crash monitoring, and the backend side (unchanged posture)
# ---------------------------------------------------------------------------

def test_push_registration_uses_firebase_messaging_and_the_fcm_provider():
    push = _read("frontend/src/native/pushRegistration.js")
    assert 'await import("@capacitor-firebase/messaging")' in push
    assert 'const PROVIDER = "fcm";' in push
    assert 'api.post("/notifications/push-token", {' in push and "provider: PROVIDER," in push and "push_token: token," in push
    assert 'api.post("/notifications/push-token/disable", { device_id: deviceId() })' in push
    assert "requestPermissions()" in push and "getToken()" in push and "deleteToken" in push
    assert "if (!isNativeShell()) return null;" in push  # never runs in a browser
    auth = _read("frontend/src/context/AuthContext.jsx")
    assert 'import { disableNativePush, registerNativePush } from "../native/pushRegistration";' in auth
    assert auth.count("registerNativePush();") == 3  # restored session, fresh login, and signup / invite acceptance (setSession)
    assert "await disableNativePush();" in auth  # before the session ends


def test_the_shell_reports_web_errors_through_the_capacitor_sdk_and_leaves_native_reporting_off():
    mon = _read("frontend/src/monitoring.js")
    assert 'import * as SentryCapacitor from "@sentry/capacitor";' in mon
    assert "SentryCapacitor.init({ ...config, enableNative: false }, Sentry.init)" in mon
    assert '"equinesync-shell"' in mon and "Sentry.captureMessage(native ? PROOF_MESSAGES.native : PROOF_MESSAGES.web);" in mon
    assert 'native: "EquineSync native Sentry proof event"' in _read("frontend/src/lib/monitoringContent.js")


def test_the_backend_receives_the_store_and_push_sides_and_the_expo_app_is_a_retired_harness():
    webhook = _read("backend/routes/store_subscriptions_webhook.py")
    assert 'WEBHOOK_PATH = "/webhook/store-subscriptions"' in webhook
    assert "revenuecat_webhook_secret()" in webhook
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
    assert "### 11.2 The shell purchase flow (built, slice 4)" in runbook
    assert "REACT_APP_REVENUECAT_KEY_IOS" in runbook and "REACT_APP_REVENUECAT_USE_TEST_STORE=true" in runbook
    assert "logIn(user.id)" in runbook and "Customer Center" in runbook
    env = _read("backend/.env.example")
    assert "FCM_PROJECT_ID=" in env and "FCM_SERVICE_ACCOUNT_FILE=" in env and "REVENUECAT_WEBHOOK_SECRET=" in env
