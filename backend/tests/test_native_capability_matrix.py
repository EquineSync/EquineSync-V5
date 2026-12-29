"""FF-39-R010: docs/NATIVE_CAPABILITY_MATRIX.md gives each native shell's lowest OS, its build in source, and
each native action with what replaces it elsewhere. These tests read the figures from the files they come
from, so a change to a floor, a build number or a native module fails until the matrix changes with it."""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MATRIX = (ROOT / "docs" / "NATIVE_CAPABILITY_MATRIX.md").read_text()
PBXPROJ = (ROOT / "frontend" / "ios" / "App" / "App.xcodeproj" / "project.pbxproj").read_text()
GRADLE_VARS = (ROOT / "frontend" / "android" / "variables.gradle").read_text()
APP_GRADLE = (ROOT / "frontend" / "android" / "app" / "build.gradle").read_text()
INFO_PLIST = (ROOT / "frontend" / "ios" / "App" / "App" / "Info.plist").read_text()
MANIFEST = (ROOT / "frontend" / "android" / "app" / "src" / "main" / "AndroidManifest.xml").read_text()
NATIVE = ROOT / "frontend" / "src" / "native"


def _one(pattern: str, text: str) -> str:
    values = set(re.findall(pattern, text))
    assert len(values) == 1, f"{pattern}: expected one value, found {sorted(values)}"
    return values.pop()


def _row(label: str) -> str:
    rows = [line for line in MATRIX.splitlines() if line.startswith(f"| {label} |")]
    assert len(rows) == 1, f"the matrix has {len(rows)} rows labelled {label!r}"
    return rows[0]


def test_the_lowest_os_on_each_platform_is_the_one_the_projects_build_for():
    ios = _one(r"IPHONEOS_DEPLOYMENT_TARGET = ([0-9.]+);", PBXPROJ)
    android = _one(r"minSdkVersion = (\d+)", GRADLE_VARS)
    watch = _one(r"WATCHOS_DEPLOYMENT_TARGET = ([0-9.]+);", PBXPROJ)
    assert (ios, android, watch) == ("15.0", "24", "10.0")
    assert f"| iOS {ios} | Android 7.0 (API {android}) |" in _row("Lowest OS")
    assert f"watchOS {watch}" in _row("Companion")


def test_android_is_built_against_the_api_level_the_matrix_names():
    compile_sdk = _one(r"compileSdkVersion = (\d+)", GRADLE_VARS)
    target_sdk = _one(r"targetSdkVersion = (\d+)", GRADLE_VARS)
    assert compile_sdk == target_sdk == "36"
    assert f"API {compile_sdk} (`compileSdkVersion`, `targetSdkVersion`)" in _row("Built against")


def test_the_app_build_in_source_is_the_one_the_matrix_names():
    ios_version = _one(r"MARKETING_VERSION = ([0-9.]+);", PBXPROJ)
    ios_build = _one(r"CURRENT_PROJECT_VERSION = (\d+);", PBXPROJ)
    android_name = _one(r'versionName "([0-9.]+)"', APP_GRADLE)
    android_code = _one(r"versionCode (\d+)", APP_GRADLE)
    assert f"| {ios_version} (build {ios_build}) | {android_name} (version code {android_code}) |" in _row("App build in source")


def test_the_shell_identity_and_bundled_web_build_are_as_stated():
    config = json.loads((ROOT / "frontend" / "capacitor.config.json").read_text())
    assert config["appId"] == "com.equinesync.app" and "`appId` `com.equinesync.app`" in MATRIX
    assert config["webDir"] == "build" and "(`webDir: build`)" in MATRIX
    assert 'applicationId "com.equinesync.app"' in APP_GRADLE


def test_the_background_modes_and_android_permissions_are_as_stated():
    modes = re.search(r"<key>UIBackgroundModes</key>\s*<array>(.*?)</array>", INFO_PLIST, re.S).group(1)
    assert re.findall(r"<string>([^<]+)</string>", modes) == ["remote-notification"]
    assert re.findall(r'<uses-permission android:name="([^"]+)"', MANIFEST) == ["android.permission.INTERNET"]
    row = _row("Background mode")
    assert "`remote-notification` only" in row and "asks only for `INTERNET`" in row


def test_every_native_module_is_in_the_matrix():
    modules = sorted(p.name for p in NATIVE.glob("*.js") if not p.name.endswith(".test.js"))
    assert modules == ["dictation.js", "gmailSignIn.js", "googleAccountSignIn.js", "pushRegistration.js",
                       "shellViewport.js", "storeBilling.js", "systemBars.js", "voiceSession.js"]
    missing = [name for name in modules if f"`{name}`" not in MATRIX]
    assert missing == [], f"add these native modules to docs/NATIVE_CAPABILITY_MATRIX.md: {missing}"


def test_the_ios_only_actions_are_ios_only_in_source():
    for name in ("dictation.js", "googleAccountSignIn.js", "voiceSession.js"):
        assert re.search(r'nativePlatform\(\) !== "ios"', (NATIVE / name).read_text()), name
    assert 'nativePlatform() === "ios" ? "ios" : null' in (NATIVE / "gmailSignIn.js").read_text()
    for label in ("Google account sign-in", "Gmail import sign-in", "On-device dictation"):
        assert "| Not offered" in _row(label), label
    assert "| None |" in _row("Siri voice actions (App Intents)")


def test_the_os_floors_inside_the_app_are_the_ones_the_matrix_names():
    dictation = (ROOT / "frontend" / "ios" / "App" / "App" / "Voice" / "DictationPlugin.swift").read_text()
    assert "#available(iOS 26.0, *)" in dictation and "iOS 26 and later only" in _row("On-device dictation")
    intents = (ROOT / "frontend" / "ios" / "App" / "App" / "Voice" / "VoiceReadIntents.swift").read_text()
    assert "@available(iOS 16.0, *)" in intents and "iOS 16 and later" in _row("Siri voice actions (App Intents)")


def test_the_server_switches_named_in_the_matrix_exist():
    ai = (ROOT / "backend" / "core" / "ai_features.py").read_text()
    assert 'VOICE_CAPTURE = "voice_capture"' in ai and 'WATCH = "watch"' in ai
    assert 'SIRI = "siri"' in (ROOT / "backend" / "core" / "voice_features.py").read_text()
    assert 'INBOX_GMAIL = "inbox_gmail"' in (ROOT / "backend" / "core" / "hlc_features.py").read_text()
    assert "`AI_FEATURES` names `voice_capture`" in _row("On-device dictation")
    assert "`AI_FEATURES=watch`" in _row("Apple Watch glance and acknowledgement")
    assert "`VOICE_FEATURES=siri`" in _row("Siri voice actions (App Intents)")
    assert "`HLC_FEATURES=inbox_gmail`" in _row("Gmail import sign-in")


def test_store_billing_is_offered_only_with_a_build_time_key():
    store = (NATIVE / "storeBilling.js").read_text()
    assert "isNativeShell() && Boolean(storeBillingKey())" in store
    assert "REACT_APP_REVENUECAT_KEY_IOS" in store and "REACT_APP_REVENUECAT_KEY_ANDROID" in store
    assert "Offered only in a build made with a RevenueCat key" in _row("Store subscriptions")


def test_the_matrix_records_no_device_run_and_says_the_runs_are_owed():
    assert "**No device run is recorded for any row.**" in MATRIX
    assert "Those are owed" in MATRIX
