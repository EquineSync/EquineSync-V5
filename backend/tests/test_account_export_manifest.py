"""FF-43-R001 (own-data export), PR 1: the export says what it holds and what it leaves out
(IDENTITY_FEATURES=export_manifest; core/export_manifest.py).

With the switch on, ``GET /api/account/export`` carries a ``manifest`` right after ``generated_at``: its version, every
section in the file's order with its record count, the barns its records come from and whether it reached the limit,
and the kinds of record left out, each with its reason. With the switch off the file is exactly as before.

The real app over a real MongoDB, on the synthetic barn and people of test_account_export_scope.py.
"""
from __future__ import annotations

import pytest

from core import account_lifecycle, export_manifest
import test_account_export_scope as scope

barn = scope.barn    # the scope test's synthetic barn and people, as a fixture of this file
_export = scope._export

# The owner's file today (test_account_export_scope.py pins the same keys).
TODAY = {"generated_at", "account", "cut_off", "owners", "riders", "invoices", "student_profiles", "guardian_links",
         "guardian_workflow_consents", "incidents", "horses_owned_reference", "audit_log_about_me",
         "subscription_history", "note"}
DESCRIBES_THE_FILE = ("generated_at", "manifest", "cut_off", "note")

WITHHELD = [
    {"category": "records_about_others",
     "reason": "Records you created about other people, such as a student's profile or a bill you raised. They are "
               "kept for the person they are about."},
    {"category": "what_others_wrote",
     "reason": "What other people wrote about you or in your records, such as staff notes, the reasons they gave and "
               "who made a change. Your records are here without it."},
    {"category": "other_barns",
     "reason": "In some sections, records about you that a barn other than your current one keeps. The list of "
               "sections says which hold your current barn's records and which hold those from every barn."},
    {"category": "messages", "reason": "Messages you sent or received. They are not in this export yet."},
    {"category": "horse_records",
     "reason": "Horses' full records. The horses you own are listed by name and record id only, because a horse's "
               "record is not your personal data."},
    {"category": "correction_history",
     "reason": "The history of corrections to records. It stays with the record that was corrected."},
    {"category": "activity_details",
     "reason": "The details kept with each entry in your activity log, which can be about other people's records. "
               "The log says what you did and when."},
    {"category": "sign_in_secrets",
     "reason": "Your password, two-step sign-in codes and sign-in sessions. They are never exported."},
]


def _switch(monkeypatch, on):
    monkeypatch.setenv("IDENTITY_FEATURES", export_manifest.FEATURE if on else "")


def _index(body):
    return {entry["section"]: entry for entry in body["manifest"]["sections"]}


def test_the_switch_is_its_own_token():
    assert export_manifest.enabled({"IDENTITY_FEATURES": "audit_context, export_manifest"}) is True
    assert export_manifest.enabled({"IDENTITY_FEATURES": "audit_context"}) is False
    assert export_manifest.enabled({}) is False


def test_with_the_switch_off_the_export_is_as_before(client, barn, monkeypatch):
    _switch(monkeypatch, False)
    body = _export(client, barn["owner"])
    assert set(body) == TODAY


def test_the_manifest_comes_right_after_the_time_with_its_version(client, barn, monkeypatch):
    _switch(monkeypatch, True)
    body = _export(client, barn["owner"])
    assert list(body)[:2] == ["generated_at", "manifest"]
    assert set(body) == TODAY | {"manifest"}
    assert body["manifest"]["manifest_version"] == 1


def test_the_index_lists_every_section_in_the_files_order_with_its_count(client, barn, monkeypatch):
    _switch(monkeypatch, True)
    body = _export(client, barn["owner"])
    sections = [name for name in body if name not in DESCRIBES_THE_FILE]
    assert [entry["section"] for entry in body["manifest"]["sections"]] == sections
    index = _index(body)
    assert {name: index[name]["records"] for name in sections if isinstance(body[name], list)} == {
        name: len(body[name]) for name in sections if isinstance(body[name], list)}
    assert {name: index[name]["records"] for name in ("account", "owners", "invoices", "incidents", "riders")} == {
        "account": 1, "owners": 1, "invoices": 3, "incidents": 1, "riders": 0}
    assert {name: index[name]["cut_off"] for name in sections} == dict.fromkeys(sections, False)


def test_a_section_made_of_parts_counts_each_part(client, barn, isolated_app_database, monkeypatch):
    _switch(monkeypatch, True)
    db = isolated_app_database
    db.subscriptions.insert_one({"id": "sub_1", "owner_user_id": barn["owner"]["id"], "barn_id": barn["barn_id"],
                                 "billing_provider": "apple", "status": "active"})
    db.store_billing_events.insert_many(
        [{"id": f"ev_{n}", "event_id": f"ev_{n}", "account_id": barn["barn_id"]} for n in (1, 2)])
    entry = _index(_export(client, barn["owner"]))["subscription_history"]
    assert (entry["records"], entry["parts"]) == (3, {"subscriptions": 1, "store_billing_events": 2})


def test_a_section_that_reached_the_limit_says_so_in_the_index(client, barn, isolated_app_database, monkeypatch):
    _switch(monkeypatch, True)
    monkeypatch.setattr(account_lifecycle, "EXPORT_CAP", 1)
    isolated_app_database.incidents.insert_one({**isolated_app_database.incidents.find_one({"id": "inc_1"}, {"_id": 0}),
                                                "id": "inc_2"})
    index = _index(_export(client, barn["owner"]))
    assert (index["incidents"]["records"], index["incidents"]["cut_off"]) == (1, True)
    assert index["owners"]["cut_off"] is False


def test_each_section_says_which_barns_its_records_come_from(client, barn, monkeypatch):
    _switch(monkeypatch, True)
    index = _index(_export(client, barn["owner"]))
    assert {name: index[name]["scope"] for name in ("account", "owners", "incidents", "audit_log_about_me",
                                                    "invoices", "subscription_history")} == {
        "account": "account", "owners": "current_barn", "incidents": "current_barn",
        "audit_log_about_me": "current_barn", "invoices": "every_barn", "subscription_history": "every_barn"}
    assert all(entry["scope"] for entry in index.values())


def test_every_section_the_export_can_hold_has_a_scope():
    assert set(export_manifest.SCOPES) == {
        "account", "owners", "riders", "invoices", "student_profiles", "guardian_links", "guardian_workflow_consents",
        "guardian_terms_agreements_given", "guardian_terms_agreements_about_me", "incidents", "horses_owned_reference",
        "audit_log_about_me", "subscription_history", "rider_health", "owner_tack", "recurring_orders",
        "report_settings", "provider_credentials", "emergency_care_clause_approvals",
        "emergency_care_clause_approvals_about_me", "assistant_daily_counts", "assistant_answer_reports"}


def test_the_kinds_of_record_left_out_are_named_with_their_reasons(client, barn, monkeypatch):
    _switch(monkeypatch, True)
    assert _export(client, barn["owner"])["manifest"]["withheld"] == WITHHELD


def test_a_section_that_could_not_be_read_says_so_with_no_count(client, barn, monkeypatch):
    _switch(monkeypatch, True)
    from core import rider_health

    async def unavailable(db, user_id):
        raise RuntimeError("synthetic: the rider health store is down")
    monkeypatch.setattr(rider_health, "export_for_account", unavailable)
    entry = _index(_export(client, barn["owner"]))["rider_health"]
    assert entry == {"section": "rider_health", "scope": "every_barn", "records": None, "unavailable": True}


@pytest.mark.parametrize("complete, cut_off", [(False, True), (True, False)])
def test_a_section_of_parts_that_was_capped_says_it_was_cut_off(complete, cut_off):
    manifest = export_manifest.build({"generated_at": "t", "cut_off": {}, "note": "n",
                                      "rider_health": {"sessions": [{}, {}], "samples": [], "complete": complete}})
    assert manifest["sections"] == [{"section": "rider_health", "scope": "every_barn", "records": 2,
                                     "parts": {"sessions": 2, "samples": 0}, "cut_off": cut_off}]
