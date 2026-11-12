"""FF-46-R008-F1: the owner side shares what a provider typed on a result (core/provider_word_sharing.py), behind
PROVIDER_FEATURES=word_sharing. Founder 31 Oct 2026 13:10Z ("only be shared at owner's approval"); lead decisions
L1-L3 and Care's contract (#832), 31 Oct 2026. Real application, normal JWT, test DB."""
from pathlib import Path

import pytest

from core.auth import create_token

BARN = "ws-barn"
VET, OWNER, MANAGER, KID, GUARD, STRANGER, PAYER = ("ws-vet", "ws-owner", "ws-mgr", "ws-kid", "ws-guard",
                                                    "ws-stranger", "ws-payer")
ROLES = {VET: "veterinarian", OWNER: "horse_owner", MANAGER: "barn_manager", KID: "horse_owner", GUARD: "parent",
         STRANGER: "horse_owner", PAYER: "parent"}
WORDS = {"notes": "Mild swelling expected", "service_performed": "EWT and rabies", "remaining_work": "Coggins next"}


def h(uid):
    return {"Authorization": "Bearer " + create_token(uid, ROLES[uid], BARN), "X-Active-Barn": BARN}


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,service_closure,word_sharing")


def seed(db):
    db.barns.insert_one({"id": BARN, "name": "Barn", "status": "active", "timezone": "America/Chicago"})
    for uid, role in ROLES.items():
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(),
                             "email": uid + "@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active",
                             **({"minor_status": "minor_13_to_17", "student_profile_id": "s_ws"} if uid == KID else {})})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.student_profiles.insert_one({"id": "s_ws", "barn_id": BARN, "minor_status": "minor_13_to_17", "user_id": KID})
    db.guardian_links.insert_one({"id": "gl_ws", "barn_id": BARN, "guardian_user_id": GUARD,
                                  "student_profile_id": "s_ws", "status": "active",
                                  "authority_scopes": ["COMMUNICATION"], "version": 1})
    db.subscriptions.insert_one({"id": "ws-sub", "owner_user_id": VET, "plan_tier_code": "service_provider_premium",
                                 "status": "active"})
    # Bella is the adult owner's; Pip is the minor's, through an owner record that also names a payer.
    db.owners.insert_one({"id": "own-kid", "barn_id": BARN, "user_id": KID, "account_user_id": PAYER})
    db.horses.insert_many([{"id": "ws-h1", "barn_id": BARN, "name": "Bella", "owner_id": OWNER},
                           {"id": "ws-h2", "barn_id": BARN, "name": "Pip", "owner_id": "own-kid"}])
    for hid in ("ws-h1", "ws-h2"):
        db.horse_provider_assignments.insert_one({"id": f"ws-a-{hid}", "horse_id": hid, "barn_id": BARN,
                                                  "provider_user_id": VET, "status": "active", "category": "vet"})
    return db


def plan(client, horse="ws-h1"):
    out = client.post("/api/service-provider/visits", headers=h(VET),
                      json={"horse_ids": [horse], "category": "vet", "service": "Spring vaccines",
                            "timing": {"mode": "day", "day": "2026-10-20"}})
    assert out.status_code == 201, out.text
    return out.json()


def result(client, visit, horse="ws-h1", **over):
    body = {"horse_id": horse, "outcome": "completed", **WORDS, "follow_up_due": "2026-11-20",
            "expected_revision": visit["revision"], **over}
    out = client.post(f"/api/service-provider/visits/{visit['id']}/results", headers=h(VET), json=body)
    assert out.status_code == 200, out.text
    return out.json()


def share(client, uid, visit, horse="ws-h1", version=1, **extra):
    return client.post(f"/api/horses/{horse}/provider-visits/{visit['id']}/share-words", headers=h(uid),
                       json={"result_version": version, **extra})


def withdraw(client, uid, visit, horse="ws-h1"):
    return client.post(f"/api/horses/{horse}/provider-visits/{visit['id']}/share-words/withdraw", headers=h(uid))


def managed(client, visit_id, horse="ws-h1"):
    out = client.get(f"/api/horses/{horse}/provider-visits", headers=h(MANAGER))
    assert out.status_code == 200, out.text
    return next(v for v in out.json()["items"] if v["id"] == visit_id), out.text


def ledger(client, horse="ws-h1", uid=OWNER):
    out = client.get(f"/api/horse-ledger/{horse}/history", headers=h(uid))
    assert out.status_code == 200, out.text
    body = out.json()
    items = body if isinstance(body, list) else next((v for v in body.values() if isinstance(v, list)), [])
    return [e for e in items if e.get("entry_type") == "provider_visit"]


def notices(db, kind):
    return list(db.notifications.find({"event_type": f"provider_visit.words_{kind}"}, {"_id": 0}))


def test_both_routes_are_404_while_the_switch_is_off(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,service_closure")
    seed(isolated_app_database)
    visit = plan(client)
    result(client, visit)
    assert share(client, OWNER, visit).status_code == 404
    assert withdraw(client, OWNER, visit).status_code == 404
    item, text = managed(client, visit["id"])
    assert "notes" not in item["result"] and WORDS["notes"] not in text


def test_the_owner_shares_and_management_and_the_ledger_see_the_words(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    visit = plan(client)
    result(client, visit)
    item, text = managed(client, visit["id"])
    assert WORDS["notes"] not in text                                    # guarded until the owner shares
    out = share(client, OWNER, visit)
    assert out.status_code == 200, out.text
    assert out.json()["ledger"] == "shared" and out.json()["share"]["acting_for_minor"] is False
    item, _ = managed(client, visit["id"])
    assert {k: item["result"][k] for k in WORDS} == WORDS
    assert item["result"]["shared_words"]["shared_by"] == "owner"
    assert item["result_history"][-1]["notes"] == WORDS["notes"]
    entries = ledger(client)
    assert len(entries) == 1 and WORDS["notes"] in str(entries[0])
    # The provider is told; the audit row names the share, never the words.
    told = notices(db, "shared")
    assert [n["user_id"] for n in told] == [VET] and "owner" in told[0]["summary"]
    row = db.audit_log.find_one({"action": "provider_visit.words_shared"})
    assert row and row["metadata"]["result_version"] == 1
    assert not any(w in str(row) for w in WORDS.values())
    # The words are never copied into the share record.
    assert not any(w in str(db.provider_visit_word_shares.find_one({})) for w in WORDS.values())


def test_a_minor_owners_guardian_shares_for_them_and_the_minor_payer_and_others_cannot(
        client, isolated_app_database, on):
    db = seed(isolated_app_database)
    visit = plan(client, "ws-h2")
    result(client, visit, "ws-h2")
    for uid in (KID, PAYER, STRANGER, MANAGER, VET):
        assert share(client, uid, visit, "ws-h2").status_code in (403, 404), uid
    out = share(client, GUARD, visit, "ws-h2")
    assert out.status_code == 200, out.text
    assert out.json()["share"]["acting_for_minor"] is True
    assert "guardian" in notices(db, "shared")[0]["summary"]
    item, _ = managed(client, visit["id"], "ws-h2")
    assert item["result"]["shared_words"]["acting_for_minor"] is True
    for uid in (KID, PAYER, STRANGER):
        assert withdraw(client, uid, visit, "ws-h2").status_code in (403, 404), uid


def test_a_correction_needs_its_own_approval(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    visit = plan(client)
    v1 = result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    result(client, v1, notes="Corrected: no swelling", corrects_version=1)
    item, text = managed(client, visit["id"])
    assert "Corrected" not in text and WORDS["notes"] not in text         # the old share does not carry over
    assert "Corrected" not in str(ledger(client)) and WORDS["notes"] not in str(ledger(client))
    stale = share(client, OWNER, visit, version=1)
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "provider_visit_share_version_mismatch"
    assert share(client, OWNER, visit, version=2).status_code == 200
    item, _ = managed(client, visit["id"])
    assert item["result"]["notes"] == "Corrected: no swelling"
    assert "notes" not in item["result_history"][0]                       # version 1's words were never shared
    assert db.provider_visit_word_shares.count_documents({"status": "active"}) == 1      # version 1's ended with its words


def test_a_correction_that_leaves_the_words_alone_keeps_the_approval(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    visit = plan(client)
    v1 = result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    approval = db.provider_visit_word_shares.find_one({"status": "active"})["id"]
    result(client, v1, follow_up_due="2026-12-01", corrects_version=1)
    item, text = managed(client, visit["id"])
    assert WORDS["notes"] in text                                        # still shared with the barn
    assert WORDS["notes"] in str(ledger(client))                         # and on the care ledger, at the new version
    row = db.provider_visit_word_shares.find_one({"id": approval})
    assert (row["status"], row["result_version"], row["carried_from"]) == ("active", 2, [1])
    assert db.provider_visit_word_shares.count_documents({}) == 1


def test_a_correction_that_changes_the_words_withdraws_the_approval(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    visit = plan(client)
    v1 = result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    approval = db.provider_visit_word_shares.find_one({"status": "active"})["id"]
    result(client, v1, notes="Corrected: no swelling", corrects_version=1)
    row = db.provider_visit_word_shares.find_one({"id": approval})
    assert (row["status"], row["withdrawn_by"], row["ended_by_version"]) == ("withdrawn", "provider_correction", 2)
    assert "holds" not in row
    assert WORDS["notes"] not in str(ledger(client))
    assert db.horse_provider_visit_word_withdrawals.count_documents({"approval_id": approval}) == 1   # for good
    assert share(client, OWNER, visit, version=2).status_code == 200                # approving again is a new approval
    assert db.provider_visit_word_shares.find_one({"status": "active"})["id"] != approval


def test_clearing_a_shared_word_is_a_change(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    visit = plan(client)
    v1 = result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    result(client, v1, notes=None, corrects_version=1)
    assert db.provider_visit_word_shares.count_documents({"status": "active"}) == 0


def test_a_result_leaving_completed_with_its_words_keeps_the_approval_for_when_it_returns(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    visit = plan(client)
    v1 = result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    v2 = result(client, v1, outcome="partial", corrects_version=1)
    _, text = managed(client, visit["id"])
    assert WORDS["notes"] not in text                                    # a share stands only on a completed result
    assert WORDS["notes"] not in str(ledger(client))
    result(client, v2, corrects_version=2)
    _, text = managed(client, visit["id"])
    assert WORDS["notes"] in text and WORDS["notes"] in str(ledger(client))


def test_an_owners_own_withdrawal_stands_through_a_correction(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    visit = plan(client)
    v1 = result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    assert withdraw(client, OWNER, visit).status_code == 200
    result(client, v1, follow_up_due="2026-12-01", corrects_version=1)
    _, text = managed(client, visit["id"])
    assert WORDS["notes"] not in text and WORDS["notes"] not in str(ledger(client))
    row = db.provider_visit_word_shares.find_one({})
    assert (row["status"], row["result_version"]) == ("withdrawn", 1)     # not moved, and not ended by the provider
    assert row["withdrawn_by"] == OWNER


def test_without_service_closure_a_correction_changes_nothing_here(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,word_sharing")
    db = seed(isolated_app_database)
    visit = plan(client)
    v1 = result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    result(client, v1, notes="Corrected", corrects_version=1)
    row = db.provider_visit_word_shares.find_one({})
    assert (row["status"], row["result_version"]) == ("active", 1)
    _, text = managed(client, visit["id"])
    assert WORDS["notes"] not in text                                    # hidden on the old version, as before this rule


def missed_once(monkeypatch):
    """The step that follows a correction doesn't run for the next write, as if it had crashed."""
    from core import provider_word_sharing as ws
    real = ws.follow_correction

    async def boom(*args, **kwargs):
        monkeypatch.setattr(ws, "follow_correction", real)
        raise RuntimeError("lost")
    monkeypatch.setattr(ws, "follow_correction", boom)


def test_words_changed_and_changed_back_are_still_a_change(client, isolated_app_database, on, monkeypatch):
    db = seed(isolated_app_database)
    visit = plan(client)
    v1 = result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    approval = db.provider_visit_word_shares.find_one({})["id"]
    missed_once(monkeypatch)
    v2 = result(client, v1, notes="Changed", corrects_version=1)     # the change is saved, but nothing followed it
    assert db.provider_visit_word_shares.find_one({"id": approval})["status"] == "active"
    result(client, v2, notes=WORDS["notes"], corrects_version=2)     # back to the words the owner approved
    row = db.provider_visit_word_shares.find_one({"id": approval})
    assert (row["status"], row["withdrawn_by"]) == ("withdrawn", "provider_correction")
    _, text = managed(client, visit["id"])
    assert WORDS["notes"] not in text and WORDS["notes"] not in str(ledger(client))


def test_an_unchanged_correction_missed_once_is_kept_by_the_next(client, isolated_app_database, on, monkeypatch):
    db = seed(isolated_app_database)
    visit = plan(client)
    v1 = result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    missed_once(monkeypatch)
    v2 = result(client, v1, follow_up_due="2026-12-01", corrects_version=1)
    result(client, v2, follow_up_due="2026-12-02", corrects_version=2)
    row = db.provider_visit_word_shares.find_one({})
    assert (row["status"], row["result_version"], row["carried_from"]) == ("active", 3, [1])
    _, text = managed(client, visit["id"])
    assert WORDS["notes"] in text and WORDS["notes"] in str(ledger(client))


def test_an_approval_care_holds_as_withdrawn_is_never_kept(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    visit = plan(client)
    v1 = result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    approval = db.provider_visit_word_shares.find_one({})["id"]
    db.horse_provider_visit_word_withdrawals.insert_one({"_id": "crashed", "approval_id": approval})   # Care went first
    result(client, v1, follow_up_due="2026-12-01", corrects_version=1)
    assert db.provider_visit_word_shares.find_one({"id": approval})["status"] == "withdrawn"
    assert told(db) == []                                                # the owner withdrew it; no words changed
    _, text = managed(client, visit["id"])
    assert WORDS["notes"] not in text


def test_a_leftover_approval_never_comes_back_after_the_owner_withdraws(client, isolated_app_database, on, monkeypatch):
    db = seed(isolated_app_database)
    visit = plan(client)
    v1 = result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    first = db.provider_visit_word_shares.find_one({})["id"]
    missed_once(monkeypatch)
    v2 = result(client, v1, follow_up_due="2026-12-01", corrects_version=1)
    assert share(client, OWNER, visit, version=2).status_code == 200   # two holding approvals, as a race leaves them
    assert withdraw(client, OWNER, visit).status_code == 200           # ends the newest
    result(client, v2, follow_up_due="2026-12-02", corrects_version=2)
    row = db.provider_visit_word_shares.find_one({"id": first})
    assert (row["status"], row["result_version"]) == ("withdrawn", 1)
    _, text = managed(client, visit["id"])
    assert WORDS["notes"] not in text and WORDS["notes"] not in str(ledger(client))


def test_a_failed_later_approval_doesnt_end_a_kept_one(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    visit = plan(client)
    v1 = result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    db.provider_visit_word_shares.insert_one({"id": "pvws_failed", "visit_id": visit["id"], "horse_id": "ws-h1",
                                              "result_version": 5, "status": "failed", "barn_id": BARN})
    result(client, v1, follow_up_due="2026-12-01", corrects_version=1)
    row = db.provider_visit_word_shares.find_one({"id": {"$ne": "pvws_failed"}})
    assert (row["status"], row["result_version"]) == ("active", 2)


def test_a_new_approval_in_the_way_ends_the_old_one(client, isolated_app_database, on, monkeypatch):
    from core import provider_word_sharing as ws
    db = seed(isolated_app_database)
    visit = plan(client)
    v1 = result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    first = db.provider_visit_word_shares.find_one({})["id"]
    real = ws.follow_correction

    async def owner_gets_there_first(database, row, horse_id):
        await database[ws.COLLECTION].insert_one({"id": "pvws_second", "visit_id": row["id"], "horse_id": horse_id, "result_version": 2,
                                                  "status": "pending", "holds": True, "barn_id": BARN})
        return await real(database, row, horse_id)
    monkeypatch.setattr(ws, "follow_correction", owner_gets_there_first)
    result(client, v1, follow_up_due="2026-12-01", corrects_version=1)
    row = db.provider_visit_word_shares.find_one({"id": first})
    assert (row["status"], row["withdrawn_by"]) == ("withdrawn", "provider_correction")
    assert db.provider_visit_word_shares.count_documents({"holds": True}) == 1


def test_the_audit_names_the_approval_and_only_what_happened(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    visit = plan(client)
    v1 = result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    approval = db.provider_visit_word_shares.find_one({})["id"]
    v2 = result(client, v1, follow_up_due="2026-12-01", corrects_version=1)
    result(client, v2, notes="Changed", corrects_version=2)
    actions = {row["action"]: row for row in db.audit_log.find({"action": {"$regex": "on_correction$"}}, {"_id": 0})}
    assert set(actions) == {"provider_visit.words_kept_on_correction", "provider_visit.words_withdrawn_on_correction"}
    assert all(row["metadata"]["share_id"] == approval for row in actions.values())


def test_the_audit_says_nothing_of_an_approval_that_ended_in_the_same_moment(client, isolated_app_database, on, monkeypatch):
    from core import provider_word_sharing as ws
    db = seed(isolated_app_database)
    visit = plan(client)
    v1 = result(client, visit)
    assert share(client, OWNER, visit).status_code == 200

    async def owner_withdrew_first(*args):
        return False
    monkeypatch.setattr(ws, "_carry", owner_withdrew_first)
    result(client, v1, follow_up_due="2026-12-01", corrects_version=1)
    assert db.audit_log.count_documents({"action": {"$regex": "on_correction$"}}) == 0


def told(db, uid=OWNER):
    return list(db.notifications.find({"user_id": uid, "event_type": "provider_visit.words_approval_ended"}, {"_id": 0}))


def test_the_owner_is_told_when_the_words_change_and_can_approve_again(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    visit = plan(client)
    v1 = result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    result(client, v1, notes="Corrected: no swelling", corrects_version=1)
    notices = told(db)
    assert len(notices) == 1
    assert notices[0]["link"] == "/owner/horses/ws-h1#provider-visits" and notices[0]["barn_id"] == BARN
    assert "Corrected" not in str(notices) and WORDS["notes"] not in str(notices)   # none of the provider's words
    assert "Bella" in notices[0]["summary"] and "Ws-Vet" in notices[0]["summary"]   # the bell shows only the summary
    assert "decide whether to share it" in notices[0]["summary"] and "you shared" not in notices[0]["summary"]
    assert told(db, VET) == [] and told(db, MANAGER) == []
    app = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "App.js").read_text()
    assert 'path="/owner/horses/:horseId"' in app                                   # the link is a real page
    item = next(i for i in visits(client, OWNER) if i["id"] == visit["id"])
    assert item["word_share"]["can_share"] is True and item["word_share"]["shared"] is False   # and it can be done there


def test_the_owner_isnt_told_when_nothing_they_approved_changed(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    visit = plan(client)
    v1 = result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    v2 = result(client, v1, follow_up_due="2026-12-01", corrects_version=1)     # words unchanged
    result(client, v2, outcome="partial", corrects_version=2)                   # leaves completed, same words
    assert told(db) == []


def test_a_retried_correction_tells_the_owner_once(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    visit = plan(client)
    v1 = result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    for _ in range(2):   # the same operation: a lost response, sent again
        out = client.post(f"/api/service-provider/visits/{visit['id']}/results", headers=h(VET), json={
            "horse_id": "ws-h1", "outcome": "completed", **WORDS, "notes": "Corrected", "corrects_version": 1,
            "operation_id": "retried-correction", "expected_revision": v1["revision"]})
        assert out.status_code == 200, out.text
    assert len(told(db)) == 1


def test_a_leftover_approval_ending_tells_nobody(client, isolated_app_database, on, monkeypatch):
    db = seed(isolated_app_database)
    visit = plan(client)
    v1 = result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    missed_once(monkeypatch)
    v2 = result(client, v1, follow_up_due="2026-12-01", corrects_version=1)
    assert share(client, OWNER, visit, version=2).status_code == 200   # the first is now left over
    result(client, v2, follow_up_due="2026-12-02", corrects_version=2)
    assert told(db) == []


def test_a_leftover_and_a_current_approval_ending_together_tell_once(client, isolated_app_database, on, monkeypatch):
    db = seed(isolated_app_database)
    visit = plan(client)
    v1 = result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    missed_once(monkeypatch)
    v2 = result(client, v1, follow_up_due="2026-12-01", corrects_version=1)
    assert share(client, OWNER, visit, version=2).status_code == 200
    result(client, v2, notes="Changed", corrects_version=2)
    assert len(told(db)) == 1


def test_asking_again_gives_the_ledger_a_share_it_lost(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    visit = plan(client)
    result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    db.horse_provider_visit_entries.update_many({"visit_id": visit["id"]}, {"$unset": {"approved_words": ""}})
    stranded = visits(client, OWNER)[0]["word_share"]
    assert (stranded["shared"], stranded["on_hold"], stranded["can_share"]) == (False, True, True)
    again = share(client, OWNER, visit, operation_id="asking-again")
    assert again.status_code == 200 and again.json()["replayed"] is True and again.json()["ledger"] == "shared"
    assert visits(client, OWNER)[0]["word_share"]["shared"] is True


def test_the_visits_own_provider_never_decides_even_as_a_co_owner(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "ws-h1"}, {"$set": {"secondary_owner_ids": [VET, STRANGER]}})
    visit = plan(client)
    result(client, visit)
    assert share(client, VET, visit).status_code == 404
    assert share(client, OWNER, visit).status_code == 200
    assert withdraw(client, VET, visit).status_code == 404
    db.provider_visits.update_one({"id": visit["id"]}, {"$set": {"provider_user_id": STRANGER}})   # a role that can read
    choice = visits(client, STRANGER)[0]["word_share"]
    assert (choice["can_share"], choice["can_withdraw"]) == (False, False)


def test_every_co_owner_is_told(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "ws-h1"}, {"$set": {"secondary_owner_ids": [STRANGER]}})
    visit = plan(client)
    v1 = result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    result(client, v1, notes="Corrected", corrects_version=1)
    assert len(told(db)) == 1 and len(told(db, STRANGER)) == 1


def test_a_minor_horses_guardian_is_told_and_the_payer_is_not(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    visit = plan(client, "ws-h2")
    v1 = result(client, visit, "ws-h2")
    assert share(client, GUARD, visit, "ws-h2").status_code == 200
    result(client, v1, "ws-h2", notes="Corrected", corrects_version=1)
    assert len(told(db, GUARD)) == 1 and told(db, PAYER) == []


def visits(client, uid, horse="ws-h1"):
    out = client.get(f"/api/horses/{horse}/provider-visits", headers=h(uid))
    assert out.status_code == 200, out.text
    return out.json()["items"]


def test_the_owners_read_says_what_stands_and_what_they_can_do(client, isolated_app_database, on):
    seed(isolated_app_database)
    visit = plan(client)
    def choice():
        return visits(client, OWNER)[0]["word_share"]
    nothing = {"shared": False, "earlier_shown": False, "can_share": False, "can_withdraw": False, "on_hold": False}
    assert choice() == nothing                                            # no result yet
    v1 = result(client, visit)
    assert choice() == {**nothing, "can_share": True}
    assert share(client, OWNER, visit).status_code == 200
    assert choice() == {**nothing, "shared": True, "can_withdraw": True}
    assert withdraw(client, OWNER, visit).status_code == 200
    assert choice() == {**nothing, "can_share": True}
    assert share(client, OWNER, visit, operation_id="second-approval").status_code == 200   # a new approval works
    v2 = result(client, v1, outcome="partial", corrects_version=1)
    assert choice() == {**nothing, "can_withdraw": True, "on_hold": True}   # kept, not showing, and it says so
    result(client, v2, corrects_version=2)
    assert choice() == {**nothing, "shared": True, "can_withdraw": True}    # the same words, completed again


def test_sharing_isnt_offered_while_no_screen_would_show_it(client, isolated_app_database, on, monkeypatch):
    seed(isolated_app_database)
    visit = plan(client)
    result(client, visit)
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,word_sharing")
    assert visits(client, OWNER)[0]["word_share"]["can_share"] is False


def test_shared_means_what_the_barns_ledger_holds_whatever_the_switches_say(client, isolated_app_database, on, monkeypatch):
    seed(isolated_app_database)
    visit = plan(client)
    v1 = result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits")   # both off: Care's history has no switch of its own
    choice = visits(client, OWNER)[0]["word_share"]
    assert (choice["shared"], choice["on_hold"], choice["can_withdraw"]) == (True, False, True)
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,word_sharing")
    result(client, v1, notes="Changed while the ledger is off", corrects_version=1)
    choice = visits(client, OWNER)[0]["word_share"]
    assert (choice["shared"], choice["earlier_shown"], choice["on_hold"]) == (False, True, False)   # not these words
    assert choice["can_withdraw"] is True and choice["can_share"] is False
    barn = client.get("/api/horse-ledger/ws-h1/history", headers=h(MANAGER)).json()["items"]
    assert [row["shared_words"]["notes"] for row in barn if row["entry_type"] == "provider_visit"] == [WORDS["notes"]]


def test_a_completed_visit_the_ledger_never_took_isnt_offered(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    visit = plan(client)
    result(client, visit)
    assert visits(client, OWNER)[0]["word_share"]["can_share"] is True
    db.horse_provider_visit_entries.delete_many({"visit_id": visit["id"]})   # done before the ledger was on
    assert visits(client, OWNER)[0]["word_share"]["can_share"] is False


def test_stopping_ends_every_approval_a_correction_never_reached(client, isolated_app_database, on, monkeypatch):
    db = seed(isolated_app_database)
    visit = plan(client)
    v1 = result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,service_closure")   # the correction ends nothing
    result(client, v1, notes="Corrected", corrects_version=1)
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,service_closure,word_sharing")
    assert share(client, OWNER, visit, version=2, operation_id="second-version").status_code == 200
    assert withdraw(client, OWNER, visit).status_code == 200
    choice = visits(client, OWNER)[0]["word_share"]
    assert (choice["shared"], choice["on_hold"], choice["can_withdraw"], choice["can_share"]) == (False, False, False, True)
    assert db.provider_visit_word_shares.count_documents({"visit_id": visit["id"], "holds": True}) == 0


def test_a_share_that_never_reached_a_ledger_isnt_called_shared(client, isolated_app_database, on, monkeypatch):
    seed(isolated_app_database)
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,word_sharing")
    visit = plan(client)
    result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    choice = visits(client, OWNER)[0]["word_share"]
    assert (choice["shared"], choice["on_hold"], choice["can_withdraw"]) == (False, True, True)


def test_a_visit_at_a_barn_the_horse_has_left_is_shared_with_nobody(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    earlier = plan(client)
    result(client, earlier)
    assert share(client, OWNER, earlier).status_code == 200
    later = plan(client)
    result(client, later)
    db.barns.insert_one({"id": "ws-barn-2", "name": "Moved Barn", "status": "active", "timezone": "America/Chicago"})
    db.horses.update_one({"id": "ws-h1"}, {"$set": {"barn_id": "ws-barn-2"}})
    by_id = {row["id"]: row["word_share"] for row in visits(client, OWNER)}
    assert by_id[later["id"]]["can_share"] is False
    refused = share(client, OWNER, later)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "provider_visit_share_other_barn"
    gone = by_id[earlier["id"]]
    assert (gone["shared"], gone["on_hold"], gone["can_withdraw"]) == (False, True, True)   # still theirs to stop


def test_another_deciders_unfinished_share_isnt_offered_again(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "ws-h1"}, {"$set": {"secondary_owner_ids": [STRANGER]}})
    visit = plan(client)
    result(client, visit)
    db.provider_visit_word_shares.insert_one({"id": "pvws_pending", "visit_id": visit["id"], "horse_id": "ws-h1", "result_version": 1,
                                              "status": "pending", "holds": True, "barn_id": BARN, "approved_by": OWNER})
    assert visits(client, STRANGER)[0]["word_share"]["can_share"] is False
    assert visits(client, OWNER)[0]["word_share"]["can_share"] is True     # their own, to finish


def test_a_correction_that_cant_be_shared_doesnt_promise_it_can(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    visit = plan(client)
    v1 = result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    result(client, v1, outcome="partial", remaining_work="Coggins still to draw", corrects_version=1)
    notices = told(db)
    assert len(notices) == 1 and "decide" not in notices[0]["summary"] and "Review it" in notices[0]["summary"]
    assert "Coggins" not in str(notices)


def test_a_provider_who_co_owns_the_horse_isnt_asked_to_approve_their_own_correction(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "ws-h1"}, {"$set": {"secondary_owner_ids": [VET]}})
    visit = plan(client)
    v1 = result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    result(client, v1, notes="Corrected", corrects_version=1)
    assert len(told(db)) == 1 and told(db, VET) == []


def test_one_lost_notice_doesnt_cost_the_next_decider_theirs(client, isolated_app_database, on, monkeypatch):
    from core import in_app_notices
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "ws-h1"}, {"$set": {"secondary_owner_ids": [STRANGER]}})
    visit = plan(client)
    v1 = result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    real = in_app_notices.insert_one
    async def flaky(database, row, *a, **k):
        if row.get("event_type") == "provider_visit.words_approval_ended" and row["user_id"] == OWNER:
            raise RuntimeError("lost")
        return await real(database, row, *a, **k)
    monkeypatch.setattr(in_app_notices, "insert_one", flaky)
    result(client, v1, notes="Corrected", corrects_version=1)
    assert told(db) == [] and len(told(db, STRANGER)) == 1


def test_the_provider_is_told_with_the_barn_stamped_and_no_promise_of_a_record(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    visit = plan(client)
    result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    notice = db.notifications.find_one({"user_id": VET, "event_type": "provider_visit.words_shared"})
    assert notice["barn_id"] == BARN and "care record" not in notice["summary"]


def test_the_notice_names_the_horses_barn_and_never_an_email(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    visit = plan(client)
    v1 = result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    db.barns.insert_one({"id": "ws-barn-2", "name": "Moved Barn", "status": "active", "timezone": "America/Chicago"})
    db.provider_visits.update_one({"id": visit["id"]}, {"$set": {"provider_name": "vet@example.invalid"}})
    db.horses.update_one({"id": "ws-h1"}, {"$set": {"barn_id": "ws-barn-2"}})
    db.horse_provider_assignments.update_one({"id": "ws-a-ws-h1"}, {"$set": {"barn_id": "ws-barn-2"}})   # they kept the horse
    result(client, v1, notes="Corrected", corrects_version=1)
    notice = told(db)[0]
    assert notice["barn_id"] == "ws-barn-2"
    assert "@" not in notice["summary"] and "@" not in notice["title"] and "Your provider" in notice["summary"]
    # Nothing is left to decide at a barn the visit wasn't at, and the words were never shared with this one.
    assert "a previous barn" in notice["summary"] and "decide" not in notice["summary"]
    choice = visits(client, OWNER)[0]["word_share"]
    assert (choice["can_share"], choice["can_withdraw"]) == (False, False)


def test_a_result_with_no_words_offers_nothing_to_share(client, isolated_app_database, on):
    seed(isolated_app_database)
    visit = plan(client)
    result(client, visit, notes=None, service_performed=None, remaining_work=None)
    assert visits(client, OWNER)[0]["word_share"]["can_share"] is False


def test_only_a_decider_is_offered_a_choice(client, isolated_app_database, on):
    seed(isolated_app_database)
    visit = plan(client, "ws-h2")
    result(client, visit, "ws-h2")
    assert visits(client, GUARD, "ws-h2")[0]["word_share"]["can_share"] is True      # for the minor
    minor = visits(client, KID, "ws-h2")[0]["word_share"]
    assert (minor["shared"], minor["can_share"], minor["can_withdraw"]) == (False, False, False)
    assert "word_share" not in visits(client, MANAGER, "ws-h2")[0]                    # not the owner side


def test_everyone_told_can_open_the_page_and_act(client, isolated_app_database, on):
    """The notice sends each decider to the horse page: follow each one, past the notice to the choice itself."""
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "ws-h1"}, {"$set": {"secondary_owner_ids": [STRANGER]}})
    for horse, person in (("ws-h1", STRANGER), ("ws-h2", GUARD)):   # a co-owner, a guardian
        visit = plan(client, horse)
        v1 = result(client, visit, horse)
        assert share(client, person, visit, horse).status_code == 200, person
        result(client, v1, horse, notes="Corrected", corrects_version=1)
        assert len(told(db, person)) == 1, person
        page = client.get(f"/api/horse-ledger/{horse}/owner-summary", headers=h(person))
        assert page.status_code == 200, (person, page.text)
        choice = next(i for i in visits(client, person, horse) if i["id"] == visit["id"])["word_share"]
        assert choice["can_share"] is True, person
        assert share(client, person, visit, horse, version=2).status_code == 200, person


def test_a_person_on_an_owner_record_decides_and_is_told(client, isolated_app_database, on):
    """They decide (FF-07-R001), though the horse page's own gate doesn't admit them yet: raised with the lead."""
    db = seed(isolated_app_database)
    db.owners.insert_one({"id": "own-adult", "barn_id": BARN, "user_id": STRANGER})
    db.horses.insert_one({"id": "ws-h3", "barn_id": BARN, "name": "Rue", "owner_id": "own-adult"})
    db.horse_provider_assignments.insert_one({"id": "ws-a-h3", "horse_id": "ws-h3", "barn_id": BARN, "provider_user_id": VET,
                                              "status": "active", "category": "vet"})
    visit = plan(client, "ws-h3")
    v1 = result(client, visit, "ws-h3")
    assert visits(client, STRANGER, "ws-h3")[0]["word_share"]["can_share"] is True
    assert share(client, STRANGER, visit, "ws-h3").status_code == 200
    result(client, v1, "ws-h3", notes="Corrected", corrects_version=1)
    assert len(told(db, STRANGER)) == 1


def test_nothing_is_offered_to_share_with_the_switch_off(client, isolated_app_database, on, monkeypatch):
    seed(isolated_app_database)
    visit = plan(client)
    result(client, visit)
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,service_closure")
    assert visits(client, OWNER)[0]["word_share"]["can_share"] is False


def test_shared_words_can_be_taken_back_with_the_switch_off(client, isolated_app_database, on, monkeypatch):
    seed(isolated_app_database)
    visit = plan(client)
    result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,service_closure")
    choice = visits(client, OWNER)[0]["word_share"]
    assert choice["can_withdraw"] is True and choice["can_share"] is False and choice["shared"] is True


def test_only_a_completed_result_with_words_can_be_shared(client, isolated_app_database, on):
    seed(isolated_app_database)
    visit = plan(client)
    v1 = result(client, visit, outcome="deferred", remaining_work="Rabies next week")
    out = share(client, OWNER, visit)
    assert out.status_code == 409 and out.json()["detail"]["code"] == "provider_visit_share_not_completed"
    result(client, v1, outcome="completed", notes=None, service_performed=None, remaining_work=None,
           corrects_version=1)
    out = share(client, OWNER, visit, version=2)
    assert out.status_code == 422 and out.json()["detail"]["code"] == "provider_visit_no_words"


def test_withdrawal_takes_the_words_back_everywhere_and_tells_the_provider(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    db.owners.insert_one({"id": "own-co", "barn_id": BARN, "user_id": STRANGER})       # a co-owner decides too
    db.horses.update_one({"id": "ws-h1"}, {"$set": {"secondary_owner_ids": ["own-co"]}})
    visit = plan(client)
    result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    out = withdraw(client, STRANGER, visit)                                # any current decider withdraws
    assert out.status_code == 200 and out.json()["withdrawn"] is True
    item, text = managed(client, visit["id"])
    assert not any(w in text for w in WORDS.values())
    assert not any(w in str(ledger(client)) for w in WORDS.values())
    assert [n["user_id"] for n in notices(db, "withdrawn")] == [VET]
    again = withdraw(client, OWNER, visit)
    assert again.status_code == 200 and again.json()["withdrawn"] is False
    assert len(notices(db, "withdrawn")) == 1
    assert db.audit_log.count_documents({"action": "provider_visit.words_withdrawn"}) == 1
    # The owner can share again: a new approval, which Care accepts.
    assert share(client, OWNER, visit).status_code == 200


def test_a_retried_share_replays_and_another_approval_is_refused_while_one_stands(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    db.owners.insert_one({"id": "own-co", "barn_id": BARN, "user_id": STRANGER})
    db.horses.update_one({"id": "ws-h1"}, {"$set": {"secondary_owner_ids": ["own-co"]}})
    visit = plan(client)
    result(client, visit)
    first = share(client, OWNER, visit, operation_id="ws-op-0001")
    again = share(client, OWNER, visit, operation_id="ws-op-0001")
    assert first.status_code == again.status_code == 200
    assert again.json()["replayed"] is True and again.json()["share"]["id"] == first.json()["share"]["id"]
    assert len(notices(db, "shared")) == 1
    assert db.audit_log.count_documents({"action": "provider_visit.words_shared"}) == 1
    other = share(client, STRANGER, visit)
    assert other.status_code == 409 and other.json()["detail"]["code"] == "provider_visit_words_already_shared"


def test_a_share_made_before_the_ledger_entry_joins_it_when_the_entry_is_written(
        client, isolated_app_database, on, monkeypatch):
    db = seed(isolated_app_database)
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,word_sharing")      # the ledger is off
    visit = plan(client)
    result(client, visit, operation_id="ws-op-heal-1")
    out = share(client, OWNER, visit)
    assert out.status_code == 200 and out.json()["ledger"] == "off"
    item, _ = managed(client, visit["id"])
    assert item["result"]["notes"] == WORDS["notes"]                        # management sees it already
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,service_closure,word_sharing")
    result(client, visit, operation_id="ws-op-heal-1")                       # the replay writes the entry
    entries = ledger(client)
    assert len(entries) == 1 and WORDS["notes"] in str(entries[0])
    assert db.horse_provider_visit_entries.count_documents({}) == 1


def test_a_withdrawn_share_never_reaches_a_ledger_entry_written_later(client, isolated_app_database, on, monkeypatch):
    seed(isolated_app_database)
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,word_sharing")
    visit = plan(client)
    result(client, visit, operation_id="ws-op-heal-2")
    assert share(client, OWNER, visit).status_code == 200
    assert withdraw(client, OWNER, visit).json()["withdrawn"] is True
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,service_closure,word_sharing")
    result(client, visit, operation_id="ws-op-heal-2")
    entries = ledger(client)
    assert len(entries) == 1 and not any(w in str(entries[0]) for w in WORDS.values())


def test_the_owner_side_reads_the_words_whether_or_not_they_are_shared(client, isolated_app_database, on):
    seed(isolated_app_database)
    visit = plan(client)
    result(client, visit)
    out = client.get("/api/horses/ws-h1/provider-visits", headers=h(OWNER))
    item = next(v for v in out.json()["items"] if v["id"] == visit["id"])
    assert {k: item["result"][k] for k in WORDS} == WORDS and "shared_words" not in item["result"]


# --- review round 1: Care is answered first, and Providers never runs ahead of it -----------------------------------

def _flaky(monkeypatch, name, fail_times=1, exc=None):
    from fastapi import HTTPException
    from core import care_provider_visits as care
    real, calls = getattr(care, name), {"n": 0}

    async def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] <= fail_times:
            raise exc or HTTPException(409, {"code": "provider_visit_entry_busy", "message": "busy"})
        return await real(*a, **k)
    monkeypatch.setattr(care, name, flaky)
    return calls


def test_a_withdrawal_care_refused_changes_nothing_and_its_retry_takes_the_words_back(
        client, isolated_app_database, on, monkeypatch):
    db = seed(isolated_app_database)
    visit = plan(client)
    result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    _flaky(monkeypatch, "withdraw_approved_words")
    assert withdraw(client, OWNER, visit).status_code == 409             # Care was busy: nothing changed
    item, _ = managed(client, visit["id"])
    assert item["result"]["notes"] == WORDS["notes"]                     # still shared, as Care still shows it
    assert notices(db, "withdrawn") == []
    out = withdraw(client, OWNER, visit)
    assert out.status_code == 200 and out.json()["withdrawn"] is True
    assert not any(w in str(ledger(client)) for w in WORDS.values())
    item, text = managed(client, visit["id"])
    assert WORDS["notes"] not in text
    assert len(notices(db, "withdrawn")) == 1
    assert db.audit_log.count_documents({"action": "provider_visit.words_withdrawn"}) == 1


def test_a_retry_of_a_withdrawn_share_never_shares_the_words_again(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    visit = plan(client)
    result(client, visit)
    assert share(client, OWNER, visit, operation_id="ws-op-late-01").status_code == 200
    assert withdraw(client, OWNER, visit).json()["withdrawn"] is True
    late = share(client, OWNER, visit, operation_id="ws-op-late-01")
    assert late.status_code == 409 and late.json()["detail"]["code"] == "provider_visit_approval_withdrawn"
    assert db.provider_visit_word_shares.count_documents({"status": "active"}) == 0
    assert not any(w in str(ledger(client)) for w in WORDS.values())
    assert len(notices(db, "shared")) == 1


def test_a_share_care_did_not_take_shows_nowhere_and_its_retry_finishes_it_once(
        client, isolated_app_database, on, monkeypatch):
    db = seed(isolated_app_database)
    visit = plan(client)
    result(client, visit)
    _flaky(monkeypatch, "share_approved_words")
    assert share(client, OWNER, visit, operation_id="ws-op-busy-01").status_code == 409
    item, text = managed(client, visit["id"])
    assert WORDS["notes"] not in text                                    # pending: shown nowhere
    assert notices(db, "shared") == [] and db.audit_log.count_documents({"action": "provider_visit.words_shared"}) == 0
    out = share(client, OWNER, visit, operation_id="ws-op-busy-01")
    assert out.status_code == 200 and out.json()["replayed"] is False and out.json()["ledger"] == "shared"
    item, _ = managed(client, visit["id"])
    assert item["result"]["notes"] == WORDS["notes"] and WORDS["notes"] in str(ledger(client))
    assert len(notices(db, "shared")) == 1
    assert db.audit_log.count_documents({"action": "provider_visit.words_shared"}) == 1


def test_a_pending_share_can_be_withdrawn_and_the_provider_is_not_told_of_a_share_that_never_stood(
        client, isolated_app_database, on, monkeypatch):
    db = seed(isolated_app_database)
    visit = plan(client)
    result(client, visit)
    _flaky(monkeypatch, "share_approved_words")
    assert share(client, OWNER, visit).status_code == 409
    out = withdraw(client, OWNER, visit)
    assert out.status_code == 200 and out.json()["withdrawn"] is True
    assert notices(db, "shared") == [] and notices(db, "withdrawn") == []
    assert share(client, OWNER, visit).status_code == 200                # a fresh share works afterwards


def test_a_ledger_that_lags_behind_takes_the_share_when_it_catches_up(client, isolated_app_database, on, monkeypatch):
    db = seed(isolated_app_database)
    visit = plan(client)
    v1 = result(client, visit)
    calls = _flaky(monkeypatch, "record_completed_visit", exc=RuntimeError("database unreachable"))
    result(client, v1, notes="Second look: fine", corrects_version=1, operation_id="ws-op-lag-001")
    assert calls["n"] == 1 and db.horse_provider_visit_entries.find_one({})["result_version"] == 1
    out = share(client, OWNER, visit, version=2)
    assert out.status_code == 200 and out.json()["ledger"] == "behind"
    item, _ = managed(client, visit["id"])
    assert item["result"]["notes"] == "Second look: fine"
    result(client, v1, notes="Second look: fine", corrects_version=1, operation_id="ws-op-lag-001")  # the heal
    assert "Second look: fine" in str(ledger(client))


def test_withdrawal_stays_open_while_sharing_is_switched_off(client, isolated_app_database, on, monkeypatch):
    seed(isolated_app_database)
    visit = plan(client)
    result(client, visit)
    assert share(client, OWNER, visit).status_code == 200
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,service_closure")
    assert share(client, OWNER, visit).status_code == 404
    out = withdraw(client, OWNER, visit)
    assert out.status_code == 200 and out.json()["withdrawn"] is True
    assert not any(w in str(ledger(client)) for w in WORDS.values())


def test_an_active_leasee_reads_the_words_but_cannot_share_them(client, isolated_app_database, on):
    from datetime import datetime, timedelta, timezone
    db = seed(isolated_app_database)
    ROLES["ws-lessee"] = "horse_owner"
    try:
        db.users.insert_one({"id": "ws-lessee", "barn_id": BARN, "role": "horse_owner", "full_name": "Ws-Lessee",
                             "email": "ws-lessee@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active"})
        db.account_memberships.insert_one({"id": "m-ws-lessee", "user_id": "ws-lessee", "account_id": BARN,
                                           "barn_id": BARN, "account_type": "facility", "role": "horse_owner",
                                           "role_status": "active", "membership_status": "active"})
        db.horses.update_one({"id": "ws-h1"}, {"$set": {"lessee_user_ids": ["ws-lessee"]}})
        db.horse_access_grants.insert_one({
            "id": "ws-lease", "barn_id": BARN, "horse_id": "ws-h1", "grant_type": "lessee",
            "grantee_user_id": "ws-lessee", "status": "active", "scope": ["read", "request"],
            "ends_at": (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()})
        visit = plan(client)
        result(client, visit)
        reads = client.get("/api/horses/ws-h1/provider-visits", headers=h("ws-lessee"))
        assert reads.status_code == 200 and WORDS["notes"] in reads.text      # the leasee reads (founder Q2)
        assert share(client, "ws-lessee", visit).status_code == 404           # and does not decide (lead L1)
        assert withdraw(client, "ws-lessee", visit).status_code == 404
    finally:
        ROLES.pop("ws-lessee", None)


def test_on_a_group_visit_a_share_is_one_horses_words_only(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    db.horses.insert_one({"id": "ws-h3", "barn_id": BARN, "name": "Duke", "owner_id": OWNER})
    db.horse_provider_assignments.insert_one({"id": "ws-a-ws-h3", "horse_id": "ws-h3", "barn_id": BARN,
                                              "provider_user_id": VET, "status": "active", "category": "vet"})
    out = client.post("/api/service-provider/visits", headers=h(VET),
                      json={"horse_ids": ["ws-h1", "ws-h3"], "category": "vet", "service": "Spring vaccines",
                            "timing": {"mode": "day", "day": "2026-10-20"}})
    assert out.status_code == 201, out.text
    visit = out.json()
    v = result(client, visit)
    result(client, v, horse="ws-h3", notes="Duke's own note", expected_revision=v["revision"])
    assert share(client, OWNER, visit).status_code == 200                 # Bella's result only
    bella, _ = managed(client, visit["id"])
    assert bella["result"]["notes"] == WORDS["notes"]
    duke, text = managed(client, visit["id"], "ws-h3")
    assert "Duke's own note" not in text and "notes" not in duke["result"]


# --- review round 2 -----------------------------------------------------------------------------------------------

def test_a_share_that_activated_while_its_withdrawal_ran_still_gets_the_withdrawal_notice(
        client, isolated_app_database, on, monkeypatch):
    from core import care_provider_visits as care
    db = seed(isolated_app_database)
    visit = plan(client)
    result(client, visit)
    _flaky(monkeypatch, "share_approved_words")
    assert share(client, OWNER, visit, operation_id="ws-op-race-01").status_code == 409     # left pending
    real = care.withdraw_approved_words

    async def owner_retry_lands_meanwhile(mdb, **kw):
        # The owner's retry activates the share (and announces it) while Care is answering the withdrawal.
        await mdb.provider_visit_word_shares.update_one({"operation_id": "ws-op-race-01"},
                                                        {"$set": {"status": "active"}})
        await mdb.notifications.insert_one({"id": "ws-n-race", "user_id": VET,
                                            "event_type": "provider_visit.words_shared"})
        return await real(mdb, **kw)
    monkeypatch.setattr(care, "withdraw_approved_words", owner_retry_lands_meanwhile)
    out = withdraw(client, OWNER, visit)
    assert out.status_code == 200 and out.json()["withdrawn"] is True and out.json()["was_shown"] is True
    assert len(notices(db, "withdrawn")) == 1                            # told of the end, as of the start (lead L3)


def test_a_share_that_activated_after_the_ledger_caught_up_reaches_the_ledger(
        client, isolated_app_database, on, monkeypatch):
    from fastapi import HTTPException
    from core import care_provider_visits as care
    seed(isolated_app_database)
    visit = plan(client)
    result(client, visit)
    real, calls = care.share_approved_words, {"n": 0}

    async def entry_not_there_yet(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise HTTPException(404, "This visit is not in the horse's care ledger")    # Care: no entry yet
        return await real(*a, **k)
    monkeypatch.setattr(care, "share_approved_words", entry_not_there_yet)
    out = share(client, OWNER, visit)
    assert out.status_code == 200 and out.json()["ledger"] == "shared" and calls["n"] == 2
    assert WORDS["notes"] in str(ledger(client))


def test_a_pending_share_withdrawn_is_audited_as_never_shown(client, isolated_app_database, on, monkeypatch):
    db = seed(isolated_app_database)
    visit = plan(client)
    result(client, visit)
    _flaky(monkeypatch, "share_approved_words")
    assert share(client, OWNER, visit).status_code == 409
    assert withdraw(client, OWNER, visit).json()["was_shown"] is False
    row = db.audit_log.find_one({"action": "provider_visit.words_withdrawn"})
    assert row and row["metadata"]["was_shown"] is False


def test_a_ledger_refusal_of_a_standing_share_is_on_record(client, isolated_app_database, on, monkeypatch):
    from fastapi import HTTPException
    from core import care_provider_visits as care
    db = seed(isolated_app_database)
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,word_sharing")          # the ledger is off
    visit = plan(client)
    result(client, visit, operation_id="ws-op-refuse1")
    assert share(client, OWNER, visit).json()["ledger"] == "off"

    async def refuses(*a, **k):
        raise HTTPException(409, {"code": "provider_visit_words_already_shared", "message": "x"})
    monkeypatch.setattr(care, "share_approved_words", refuses)
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,service_closure,word_sharing")
    result(client, visit, operation_id="ws-op-refuse1")                      # the entry is written; Care refuses
    row = db.audit_log.find_one({"action": "provider_visit.words_ledger_refused"})
    assert row and row["metadata"]["code"] == "provider_visit_words_already_shared"
    assert db.audit_log.count_documents({"action": "provider_visit.ledger_refused"}) == 0   # the entry itself is in
    assert len(ledger(client)) == 1


def test_a_ledger_retry_that_fails_after_activation_leaves_the_share_standing(
        client, isolated_app_database, on, monkeypatch):
    from fastapi import HTTPException
    from core import care_provider_visits as care
    seed(isolated_app_database)
    visit = plan(client)
    result(client, visit)
    calls = {"n": 0}

    async def absent_then_broken(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise HTTPException(404, "This visit is not in the horse's care ledger")
        raise RuntimeError("database unreachable")
    monkeypatch.setattr(care, "share_approved_words", absent_then_broken)
    out = share(client, OWNER, visit)
    assert out.status_code == 200 and out.json()["ledger"] == "absent" and calls["n"] == 2
    item, _ = managed(client, visit["id"])
    assert item["result"]["notes"] == WORDS["notes"]
