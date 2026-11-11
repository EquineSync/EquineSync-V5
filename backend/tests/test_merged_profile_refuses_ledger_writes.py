"""FF-06-R005: a profile merged into another keeps its record as it was, so the horse ledger writes nothing new to it,
and no provider is granted it (the lead, 11 Nov 2026, from #1371's review: a grant on a merged-away profile let its
provider write notes there).

Every write route in routes/horse_ledger.py that names a horse, and every care editor command bound to one, answers
409 horse_merged and writes nothing, saying where to go: "This profile was merged into <kept horse>; add the provider
there." The kept horse is named only when the person can read it in their barn. Endings are never refused: ending a
provider's grant (it only takes access away) and closing an alert. A permission refusal still comes first. The barn's
visibility-template apply passes a merged profile by.

Real application, normal JWT, test DB; the provider-visits screen contract's world (pvs-h2 merged into Bella)."""
from __future__ import annotations

import pytest

from test_provider_visits_screen_contract import BARN, FREE, MANAGER, OWNER, h, seed

MERGED, KEPT = "pvs-h2", "pvs-h1"
TO_KEPT = "This profile was merged into Bella; make the change there."
TO_KEPT_PROVIDER = "This profile was merged into Bella; add the provider there."


def _merge(db):
    seed(db)
    db.horses.update_one({"id": MERGED}, {"$set": {"lifecycle_state": "merged", "merged_into_horse_id": KEPT}})


@pytest.fixture
def c72_on(monkeypatch):
    from core import turnout_approvals
    monkeypatch.setattr(turnout_approvals, "enabled", lambda: True)


# Each write route, its method, path tail and a body the route accepts up to the refusal, which comes after every
# permission check (and, for an owner's request, after the body is read).
WRITES = [
    ("post", "ledger-had/dismiss", {"section": "care_profile", "field": "feeding"}, MANAGER, TO_KEPT),
    ("post", "care-plan-changes", {"section": "feeding", "changes": {}}, MANAGER, TO_KEPT),
    ("patch", "care-profile", {"feeding": {}}, MANAGER, TO_KEPT),
    ("put", "owner-visibility-policy", {"sections": {}}, MANAGER, TO_KEPT),
    ("post", "equipment", {"name": "Saddle"}, MANAGER, TO_KEPT),
    ("patch", "equipment/eq-1", {"name": "Bridle"}, MANAGER, TO_KEPT),
    ("post", "service-providers", {"category": "vet", "name": "Pvs-Vet"}, MANAGER, TO_KEPT_PROVIDER),
    ("post", "provider-assignments", {"provider_id": "sp-1", "category": "vet"}, MANAGER, TO_KEPT_PROVIDER),
    ("patch", "provider-assignments/pvs-hpa-pvs-h2", {"notes": "x"}, MANAGER, TO_KEPT_PROVIDER),
    ("post", "daily-checks", {"check_type": "general"}, MANAGER, TO_KEPT),
    ("patch", "daily-checks/dc-1", {"notes": "x"}, MANAGER, TO_KEPT),
    ("patch", "alerts/al-1", {"status": "acknowledged"}, MANAGER, TO_KEPT),   # closing is an ending, below
    ("post", "owner-service-requests", {"request_type": "question", "message": "Is she eating well?"}, OWNER, TO_KEPT),
    ("patch", "owner-service-requests/sr-1", {"status": "approved"}, MANAGER, TO_KEPT),   # staff decide it
]
IDS = [f"{method}_{tail.split('/')[0]}{'_one' if '/' in tail else ''}" for method, tail, *_ in WRITES]


def _rows(db):
    """Every row the ledger keeps on the merged profile, whole, so an edit in place shows as well as a new row."""
    return {c: sorted(map(repr, db[c].find({"horse_id": MERGED}, {"_id": 0}))) for c in (
        "horse_equipment", "service_providers", "horse_provider_assignments", "horse_daily_check_logs",
        "horse_ledger_alerts", "horse_ledger_alert_events", "service_requests", "horse_care_plan_changes",
        "horse_care_profiles", "horse_owner_visibility_policy", "horse_ledger_audit")}


@pytest.mark.parametrize("method,tail,body,uid,said", WRITES, ids=IDS)
def test_a_write_to_a_merged_profile_is_refused_and_names_the_kept_horse(client, isolated_app_database, c72_on,
                                                                          method, tail, body, uid, said):
    db = isolated_app_database
    _merge(db)
    db.horse_daily_check_logs.insert_one({"id": "dc-1", "horse_id": MERGED, "barn_id": BARN, "check_type": "general",
                                          "checked_by_user_id": MANAGER})
    db.horse_ledger_alerts.insert_one({"id": "al-1", "horse_id": MERGED, "barn_id": BARN, "status": "open"})
    before = _rows(db)
    got = getattr(client, method)(f"/api/horse-ledger/{MERGED}/{tail}", headers=h(uid), json=body)
    assert got.status_code == 409, got.text
    assert got.json()["detail"] == {"code": "horse_merged", "message": said}
    assert _rows(db) == before   # nothing written


def test_the_kept_horse_is_named_only_where_the_person_can_read_it(client, isolated_app_database):
    db = isolated_app_database
    _merge(db)
    db.horses.update_one({"id": KEPT}, {"$set": {"barn_id": "pvs-other-barn"}})   # the kept horse moved on
    got = client.post(f"/api/horse-ledger/{MERGED}/equipment", headers=h(MANAGER), json={"name": "Saddle"})
    assert got.status_code == 409, got.text
    assert got.json()["detail"]["message"] == "This profile was merged into another horse; make the change there."


def test_ending_a_providers_grant_on_a_merged_profile_is_never_refused(client, isolated_app_database):
    db = isolated_app_database
    _merge(db)
    got = client.patch(f"/api/horse-ledger/{MERGED}/provider-assignments/pvs-hpa-pvs-h2", headers=h(MANAGER),
                       json={"status": "archived"})
    assert got.status_code == 200, got.text
    assert db.horse_provider_assignments.find_one({"id": "pvs-hpa-pvs-h2"})["status"] == "archived"


@pytest.mark.parametrize("uid", [FREE, OWNER], ids=["provider_without_a_grant", "owner_who_reads_it"])
def test_a_permission_refusal_still_comes_first(client, isolated_app_database, uid):
    """The farrier has no grant on the horse; its owner reads the profile but may not grant providers on it. Neither is
    told the profile was merged, nor into what."""
    db = isolated_app_database
    _merge(db)
    got = client.post(f"/api/horse-ledger/{MERGED}/provider-assignments", headers=h(uid),
                      json={"provider_id": "sp-1", "category": "vet"})
    assert got.status_code in (403, 404), got.text
    assert "merged" not in got.text and "Bella" not in got.text


def test_the_kept_horse_still_takes_writes(client, isolated_app_database):
    db = isolated_app_database
    _merge(db)
    got = client.post(f"/api/horse-ledger/{KEPT}/equipment", headers=h(MANAGER), json={"name": "Saddle", "category": "tack"})
    assert got.status_code != 409, got.text


def test_the_barns_template_apply_passes_a_merged_profile_by(client, isolated_app_database):
    db = isolated_app_database
    _merge(db)
    db.horse_owner_visibility_templates.insert_one({"barn_id": BARN, "sections": {"feeding": {"allowlist": []}}})
    whole = client.post("/api/horse-ledger/templates/owner-visibility/apply", headers=h(MANAGER), json={})
    assert whole.status_code == 200, whole.text
    assert db.horse_owner_visibility_policy.count_documents({"horse_id": MERGED}) == 0
    assert db.horse_owner_visibility_policy.count_documents({"horse_id": KEPT}) == 1
    named = client.post("/api/horse-ledger/templates/owner-visibility/apply", headers=h(MANAGER),
                        json={"horse_ids": [KEPT, MERGED]})
    assert named.status_code == 409, named.text
    assert named.json()["detail"]["code"] == "horse_merged"


def test_closing_an_alert_on_a_merged_profile_works_and_nothing_else_does(client, isolated_app_database):
    """Closing an alert is an ending, like ending a grant (the lead, 11 Nov 2026): with the move switch off a merge moves
    nothing, so an alert left open on the old profile must still close. Acknowledging it is refused."""
    db = isolated_app_database
    _merge(db)
    db.horse_ledger_alerts.insert_many([{"id": f"al-{n}", "horse_id": MERGED, "barn_id": BARN, "status": "open"}
                                        for n in (1, 2)])
    ack = client.patch(f"/api/horse-ledger/{MERGED}/alerts/al-1", headers=h(MANAGER), json={"status": "acknowledged"})
    assert ack.status_code == 409 and ack.json()["detail"]["code"] == "horse_merged", ack.text
    closed = client.patch(f"/api/horse-ledger/{MERGED}/alerts/al-2", headers=h(MANAGER),
                          json={"status": "closed", "resolution_note": "Duplicate profile"})
    assert closed.status_code == 200, closed.text
    assert db.horse_ledger_alerts.find_one({"id": "al-2"})["status"] == "closed"


# The care editor commands bound to these routes refuse the same way, before the command is claimed
# (core/care_editor_commands.validate_registered; the lead, 11 Nov 2026: two gates, one rule).
EDITOR = [("plan_change", "save", {"sections": {}, "reason": "x"}), ("profile", "save", {"feeding": {}}),
          ("equipment", "create", {"category": "saddle"}), ("equipment", "update", {"label": "x"}),
          ("provider", "create", {"category": "vet", "name": "x"}), ("assignment", "create", {"provider_id": "sp-1"}),
          ("assignment", "update", {"notes": "x"}), ("visibility", "save", {"sections": {}}),
          ("owner_status", "update", {"request_id": "sr-1", "status": "resolved"}),
          ("alert_close", "close", {"status": "acknowledged"}), ("alert_close", "close", {"status": "closed", "next_escalation_at": None})]
MANAGER_USER = {"id": MANAGER, "role": "barn_manager", "barn_id": BARN}


def _validate(db, name, action, data, horse_id):
    from fastapi import HTTPException
    from core import care_editor_commands
    from test_provider_recommendations_orders import _core
    context = {"adapter": f"care_editor_{name}", "subject_id": horse_id, "record_id": "rec-1"}

    async def call(mdb):
        try:
            await care_editor_commands.validate_registered(mdb, name, action, data, dict(MANAGER_USER), context)
        except HTTPException as error:
            return error.status_code, error.detail
        return None
    return _core(db, call)


@pytest.mark.parametrize("name,action,data", EDITOR, ids=[f"{n}_{a}" for n, a, _ in EDITOR])
def test_an_editor_command_on_a_merged_profile_is_refused_before_it_is_claimed(isolated_app_database, name, action, data):
    db = isolated_app_database
    _merge(db)
    said = TO_KEPT_PROVIDER if name in {"provider", "assignment"} else TO_KEPT
    assert _validate(db, name, action, data, MERGED) == (409, {"code": "horse_merged", "message": said})
    kept = _validate(db, name, action, data, KEPT)
    assert kept is None or "merged" not in repr(kept), kept   # later checks may refuse it, never as merged


@pytest.mark.parametrize("name,action,data", [("assignment", "update", {"status": "archived"}),
                                              ("alert_close", "close", {"status": "closed"})],
                         ids=["grant_archived", "alert_closed"])
def test_an_editor_ending_on_a_merged_profile_is_never_refused(isolated_app_database, name, action, data):
    db = isolated_app_database
    _merge(db)
    assert _validate(db, name, action, data, MERGED) is None


def test_the_barns_template_apply_by_the_editor_refuses_a_named_merged_profile_before_it_is_claimed(isolated_app_database):
    db = isolated_app_database
    _merge(db)
    got = _validate(db, "visibility_template", "apply", {"horse_ids": [KEPT, MERGED]}, BARN)
    assert got == (409, {"code": "horse_merged",
                         "message": "One of these profiles was merged into another horse; apply the template there."})
    assert _validate(db, "visibility_template", "apply", {"horse_ids": [KEPT]}, BARN) is None
    assert _validate(db, "visibility_template", "apply", {}, BARN) is None   # the whole barn passes a merged profile by


def test_the_owner_portal_request_on_a_merged_profile_is_refused_before_it_is_claimed(client, isolated_app_database):
    """The owner portal's request form is an editor command bound to the owner-request route (core/service_editor_commands
    register_owner). Its preflight refuses a merged profile as the route does, so the command is never claimed."""
    from core.editor_commands import COLLECTION as COMMAND_RECEIPTS
    db = isolated_app_database
    _merge(db)

    def ask(horse_id, request_id):
        source = client.get("/api/editor-sources/service_request_editor", headers=h(OWNER), params={"subject_id": BARN})
        assert source.status_code == 200, source.text
        return client.post("/api/editor-commands/service_request_editor/create_owner_request", headers=h(OWNER), json={
            "request_id": request_id, "base_version": source.json()["source_version"],
            "context": {"subject_id": BARN, "source_version": "everyday-editor:v1"},
            "data": {"horse_id": horse_id, "type": "grooming", "details": "Please"}})
    refused = ask(MERGED, "pvs-merged-portal-0001")
    assert refused.status_code == 409, refused.text
    # The editor shows a refusal before the claim as editor_command_rejected, carrying the route's words.
    assert refused.json()["detail"] == {"code": "editor_command_rejected", "message": TO_KEPT}
    assert db[COMMAND_RECEIPTS].count_documents({}) == 0
    assert db.service_requests.count_documents({"horse_id": MERGED}) == 0
    kept = ask(KEPT, "pvs-merged-portal-0002")
    assert kept.status_code == 200, kept.text


def test_a_staff_members_own_refusals_on_an_alert_come_before_the_merged_one(client, isolated_app_database):
    """A groom may record daily checks but neither reopen an alert nor set its escalation: those refusals come first."""
    import test_provider_visits_screen_contract as pvs
    db = isolated_app_database
    _merge(db)
    db.users.insert_one({"id": "pvs-groom", "barn_id": BARN, "role": "groom", "full_name": "Gale Groom",
                         "email": "pvs-groom@example.invalid", "email_verified": True, "account_status": "active",
                         "role_status": "active"})
    db.account_memberships.insert_one({"id": "m-pvs-groom", "user_id": "pvs-groom", "account_id": BARN, "barn_id": BARN,
                                       "account_type": "facility", "role": "groom", "role_status": "active",
                                       "membership_status": "active"})
    groom = {"Authorization": "Bearer " + pvs.create_token("pvs-groom", "groom", BARN), "X-Active-Barn": BARN}
    db.horse_ledger_alerts.insert_many([{"id": "al-shut", "horse_id": MERGED, "barn_id": BARN, "status": "closed"},
                                        {"id": "al-open", "horse_id": MERGED, "barn_id": BARN, "status": "open"}])
    reopen = client.patch(f"/api/horse-ledger/{MERGED}/alerts/al-shut", headers=groom, json={"status": "open"})
    assert reopen.status_code == 403 and "reopen" in reopen.text, reopen.text
    later = client.patch(f"/api/horse-ledger/{MERGED}/alerts/al-open", headers=groom,
                         json={"next_escalation_at": "2026-12-01T00:00:00+00:00"})
    assert later.status_code == 403 and "next_escalation_at" in later.text, later.text
    acknowledged = client.patch(f"/api/horse-ledger/{MERGED}/alerts/al-open", headers=groom, json={"status": "acknowledged"})
    assert acknowledged.status_code == 409 and acknowledged.json()["detail"]["code"] == "horse_merged", acknowledged.text
