from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

from core.rf16_pwa_native_app_store_readiness import (
    ROOT,
    build_rf16_pwa_native_app_store_readiness,
    render_rf16_report,
)


def test_rf16_source_shell_evidence_is_present():
    report = build_rf16_pwa_native_app_store_readiness(ROOT)

    assert {row["status"] for row in report["source_rows"]} == {"ready"}
    source_keys = {row["key"] for row in report["source_rows"]}
    assert {
        "web_manifest",
        "capacitor_config",
        "capacitor_dependencies",
        "ios_project_shell",
        "ios_app_config",
        "ios_storyboards",
        "ios_launch_assets",
        "ios_spm_source",
        "android_project_shell",
        "android_identity",
        "android_manifest",
        "android_main_activity",
        "android_resources",
        "android_gradle_wrapper",
        "android_test_identity",
        "native_billing_present",
    }.issubset(source_keys)


def test_rf16_records_local_native_toolchain_blockers_without_source_blockers():
    report = build_rf16_pwa_native_app_store_readiness(ROOT)

    assert report["overall_status"] in {"ready", "blocked_by_local_native_toolchain"}
    assert not [
        issue for issue in report["issues"]
        if issue["category"] in {"source_evidence", "overclaim_guard"}
    ]
    build_statuses = {row["key"]: row["status"] for row in report["build_rows"]}
    assert build_statuses["web_build_output"] == "ready"
    assert "ios_local_build_toolchain" in build_statuses
    assert "ios_simulator_build_output" in build_statuses
    assert "android_local_build_toolchain" in build_statuses
    assert "android_debug_build_output" in build_statuses


def test_rf16_overclaim_guards_are_absent():
    report = build_rf16_pwa_native_app_store_readiness(ROOT)

    assert {row["status"] for row in report["absence_rows"]} == {"absent"}
    # FD-2026-09-11-03: store billing is present through RevenueCat, so the
    # guards are "no direct StoreKit/Play Billing code" and "no link-out".
    assert {row["key"] for row in report["absence_rows"]} == {
        "store_submission_absent", "direct_store_billing_absent",
        "native_billing_link_out_absent", "broad_offline_native_absent",
    }


def test_rf16_capacitor_identity_values_match_native_shells():
    config = (ROOT / "frontend/capacitor.config.json").read_text(encoding="utf-8")
    android = (ROOT / "frontend/android/app/build.gradle").read_text(encoding="utf-8")
    pbxproj = (ROOT / "frontend/ios/App/App.xcodeproj/project.pbxproj").read_text(encoding="utf-8")
    android_test = (ROOT / "frontend/android/app/src/androidTest/java/com/getcapacitor/myapp/ExampleInstrumentedTest.java").read_text(encoding="utf-8")

    assert '"appId": "com.equinesync.app"' in config
    assert '"appName": "EquineSync"' in config
    assert '"hostname": "www.equine-sync.com"' in config  # shells present the canonical web host as their origin
    assert 'namespace = "com.equinesync.app"' in android
    assert 'applicationId "com.equinesync.app"' in android
    assert "com.equinesync.app" in pbxproj
    assert "package com.equinesync.app;" in android_test
    assert 'assertEquals("com.equinesync.app"' in android_test


def test_rf16_rendered_report_has_boundaries_and_no_secret_shapes():
    rendered = render_rf16_report(build_rf16_pwa_native_app_store_readiness(ROOT))

    assert "## Source Evidence" in rendered
    assert "## Local Build Evidence" in rendered
    assert "does not submit to App Store Connect or Google Play Console" in rendered
    assert "does not broaden RF15 offline claims" in rendered
    assert not re.search(r"sk_(live|test)_[A-Za-z0-9]{16,}", rendered)
    assert not re.search(r"rk_(live|test)_[A-Za-z0-9]{16,}", rendered)
    assert not re.search(r"mongodb(\\+srv)?://[^\\s<]+:[^\\s<]+@", rendered)


def test_rf16_script_writes_report(tmp_path):
    output = tmp_path / "rf16_report.md"
    package = tmp_path / "rf16_package.zip"
    result = subprocess.run(
        [
            sys.executable,
            "backend/scripts/build_rf16_pwa_native_app_store_readiness.py",
            "--output",
            str(output),
            "--zip-output",
            str(package),
            "--fail-on-source-blockers",
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert output.exists()
    assert package.exists()
    assert "RF16 PWA, Native App, App Store, and Google Play Readiness Report" in output.read_text(encoding="utf-8")
    assert "source_blockers=0" in result.stdout
    assert "RF16 package written:" in result.stdout

    with ZipFile(package) as zf:
        names = set(zf.namelist())
    assert "frontend/android/app/src/main/java/com/equinesync/app/MainActivity.java" in names
    assert "frontend/android/gradle/wrapper/gradle-wrapper.properties" in names
    assert "frontend/android/gradle/wrapper/gradle-wrapper.jar" in names
    assert "frontend/android/app/src/main/res/values/strings.xml" in names
    assert "frontend/ios/App/App/Base.lproj/Main.storyboard" in names
    assert "frontend/ios/App/App/Base.lproj/LaunchScreen.storyboard" in names
    assert "frontend/ios/App/CapApp-SPM/Sources/CapApp-SPM/CapApp-SPM.swift" in names
    assert not any("/public/" in name for name in names)
    assert not any("/node_modules/" in name for name in names)
    # Firebase project config is gitignored and never packaged, real or CI placeholder.
    assert not any(name.endswith(("GoogleService-Info.plist", "google-services.json")) for name in names)


def test_rf16_proof_code_does_not_mutate_external_state():
    files = [
        ROOT / "backend/core/rf16_pwa_native_app_store_readiness.py",
        ROOT / "backend/scripts/build_rf16_pwa_native_app_store_readiness.py",
    ]
    joined = "\n".join(path.read_text(encoding="utf-8") for path in files)

    forbidden_tokens = [
        "MongoClient",
        "AsyncIOMotorClient",
        "insert_one",
        "update_one",
        "delete_one",
        "replace_one",
        "requests.",
        "httpx.",
        "stripe.",
        "founder_accepted",
    ]
    for token in forbidden_tokens:
        assert token not in joined

def test_rf16_private_journal_does_not_hide_native_background_or_other_storage(tmp_path):
    from core.rf16_pwa_native_app_store_readiness import ABSENCE_CHECKS, _evaluate_absence_check
    check = next(row for row in ABSENCE_CHECKS if row.key == "broad_offline_native_absent")
    journal = tmp_path / "frontend/src/lib/protectedDraftJournal.js"
    journal.parent.mkdir(parents=True)
    journal.write_text("indexedDB.open('private-journal'); createObjectStore('ciphertext')")
    assert _evaluate_absence_check(tmp_path, check)["status"] == "absent"
    journal.write_text("indexedDB.open('private-journal'); BGTaskScheduler")
    assert _evaluate_absence_check(tmp_path, check)["status"] == "present"
    journal.write_text("indexedDB.open('private-journal')")
    (journal.parent / "unreviewedCache.js").write_text("indexedDB.open('all-horses')")
    assert _evaluate_absence_check(tmp_path, check)["status"] == "present"


def test_rf16_only_the_approved_testflight_workflow_may_name_the_app_store_connect_key(tmp_path):
    """Founder decision, 2 Nov 2026: TestFlight uploads run from one manual, environment-protected workflow."""
    from core.rf16_pwa_native_app_store_readiness import ABSENCE_CHECKS, _evaluate_absence_check
    check = next(row for row in ABSENCE_CHECKS if row.key == "store_submission_absent")
    workflows = tmp_path / ".github/workflows"
    workflows.mkdir(parents=True)
    approved = workflows / "ios-testflight.yml"
    guard = "    if: github.ref == 'refs/heads/main'\n    environment: testflight\n"
    approved.write_text("# ASC_API_KEY_ID  App Store Connect API key id\n" + guard)
    assert _evaluate_absence_check(tmp_path, check)["status"] == "absent"
    approved.write_text("# App Store Connect API key\n    environment: testflight\n")
    assert _evaluate_absence_check(tmp_path, check)["status"] == "present"  # the main-only guard removed
    approved.write_text("# App Store Connect API key\n    if: github.ref == 'refs/heads/main'\n")
    assert _evaluate_absence_check(tmp_path, check)["status"] == "present"  # the protected environment removed
    approved.write_text("# App Store Connect API key\nrun: fastlane deliver\n" + guard)
    assert _evaluate_absence_check(tmp_path, check)["status"] == "present"  # other submission automation still blocks
    approved.write_text("# App Store Connect API key\n" + guard)
    (workflows / "another.yml").write_text("# App Store Connect API key")
    assert _evaluate_absence_check(tmp_path, check)["status"] == "present"  # only the approved workflow


def test_the_lost_device_clear_is_excused_only_while_it_deletes_and_opens_nothing():
    """FF-39-R009: deviceClear.js deletes the app's IndexedDB databases on a lost-device clear, so the three IndexedDB
    guards (RF15, RF16, BN18D) list it beside the draft journal. The exception holds only while it opens and creates
    nothing: a store opened there would be storage the guards no longer see."""
    from core.field_reliability_proof import CAPABILITY_PROBES
    from core.rf15_offline_lock_screen_field_reliability import ABSENCE_CHECKS as RF15_ABSENCE_CHECKS
    from core.rf16_pwa_native_app_store_readiness import ABSENCE_CHECKS

    path = "frontend/src/lib/deviceClear.js"
    text = (ROOT / path).read_text(encoding="utf-8")
    assert "indexedDB.deleteDatabase(" in text
    assert [term for term in ("openDB", "createObjectStore", ".open(") if term in text] == []
    guards = [
        next(row for row in RF15_ABSENCE_CHECKS if row.key == "indexeddb_universal_outbox"),
        next(row for row in CAPABILITY_PROBES if row.key == "indexeddb_outbox"),
        next(row for row in ABSENCE_CHECKS if row.key == "broad_offline_native_absent"),
    ]
    assert all(path in guard.bounded_paths for guard in guards)
