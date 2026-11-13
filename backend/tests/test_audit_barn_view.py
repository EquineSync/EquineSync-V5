"""What a barn reader of the audit log is served from the guardian flows (the lead, 12 Nov 2026).

For a barn admin or manager, GET /api/audit-logs shows the dormancy revoke reasons as "Removed" and drops
on_behalf_of (the minor's id); a platform reader (support included) sees the full record; the stored rows are
unchanged (audit is never rewritten).

The guardian flows that write audit rows (dormancy, word sharing, visit requests) are driven through their real routes,
and every row a barn reader is then served is pinned exactly: its action, its metadata keys at any depth and its
reason. So a new metadata key, a new action or a new reason code in these flows fails here until it is masked or named.
Over every field of every served row, too: no on_behalf_of, no value equal to the minor's user or profile id, no
masked reason under any key, and every value under a key naming a reason is "Removed" or a named known limit.

Known limits, pinned as they stand (the barn already holds who is a minor through its rider records, and its
shared-words views show acting_for_minor by design): the actor fields on a guardian's rows (actor_role "parent"),
acting_for_minor on provider_visit.words_shared, and the asker_no_longer_speaks reason on a guardian's closed visit
request.

Real application, normal JWT, test DB."""
from __future__ import annotations

import test_provider_dormancy as dorm
import test_provider_visit_requests as vq
import test_provider_word_sharing as ws
from core import audit_barn_view as view
from core.auth import create_token
from core.provider_dormancy import GUARDIAN_REVOKE_REASON, OWNER_REVOKE_REASON
from test_provider_dormancy import enabled  # noqa: F401

READERS = {   # id: (barn role, platform role)
    "au-manager": ("barn_manager", None),
    "au-admin": ("admin", None),
    "au-platform": ("admin", "platform_admin"),
    "au-support": ("admin", "support_admin"),
}
BARN_READERS = ("au-manager", "au-admin")
PLATFORM_READERS = ("au-platform", "au-support")
# Reasons a barn reader may read from these flows besides "Removed": each a known limit the lead left (12 Nov 2026).
KNOWN_LIMIT_REASONS = {"asker_no_longer_speaks"}


def _readers(db, barn):
    for uid, (role, platform) in READERS.items():
        db.users.insert_one({"id": uid, "barn_id": barn, "role": role, "full_name": uid.title(),
                             "email": f"{uid}@example.invalid", "email_verified": True, "account_status": "active",
                             "role_status": "active", **({"platform_role": platform} if platform else {})})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": barn, "barn_id": barn,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})


def _served(client, uid, barn):
    """Every row this reader is served in the barn, by action (the reader's own audit_logs.view rows aside)."""
    headers = {"Authorization": "Bearer " + create_token(uid, READERS[uid][0], barn), "X-Active-Barn": barn}
    got = client.get("/api/audit-logs", headers=headers, params={"limit": 200})
    assert got.status_code == 200, (uid, got.text)
    rows = [r for r in got.json()["items"] if r["action"] != "audit_logs.view"]
    by_action = {r["action"]: r for r in rows}
    assert len(by_action) == len(rows), (uid, [r["action"] for r in rows])   # one row each in these worlds
    return by_action


def _leaves(value, key=None):
    if isinstance(value, dict):
        for k, v in value.items():
            yield k, k
            yield from _leaves(v, k)
    elif isinstance(value, list):
        for v in value:
            yield from _leaves(v, key)
    else:
        yield key, value


def _keys(value):
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in _keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in _keys(v)}
    return set()


def _barn_reader_is_told_no_reason_and_no_minor(rows, minor_ids):
    for action, row in rows.items():   # the whole row: metadata, resource_id and the rest
        for key, value in _leaves(row):
            assert key not in view.MINOR_ID_KEYS, (action, key)
            assert value not in minor_ids, (action, key, value)
            assert value not in view.MASKED_REASONS, (action, key, value)   # whatever key holds it
            if isinstance(key, str) and "reason" in key and key != value:
                assert value == view.REMOVED or value in KNOWN_LIMIT_REASONS, (action, key, value)


def _pinned(rows, expected):
    """Exactly these actions, each with exactly these metadata keys (at any depth) and this reason (None: none)."""
    assert set(rows) == set(expected), sorted(rows)
    for action, (keys, reason) in expected.items():
        assert _keys(rows[action]["metadata"]) == keys, (action, sorted(_keys(rows[action]["metadata"])))
        assert rows[action]["metadata"].get("reason") == reason, action


# ---- dormancy: the minor's guardian ends a dormant vet ---------------------------------------------------------------

DORMANCY = {
    "provider_dormancy.pass": ({"ended", "entered", "error", "owners_told"}, None),
    "provider_dormancy.owner_revoked": ({"assignment_ids", "assignments_ended", "horse_ids", "ledger_grants_ended"},
                                        None),
    "ledger_grant.revoked": ({"category", "grantee_user_id", "horse_id", "previous_status", "reason", "retroactive"},
                             view.REMOVED),
}


def test_dormancy_barn_readers_read_removed_and_no_minor_and_platform_readers_the_full_record(
        client, isolated_app_database, enabled):
    db = isolated_app_database
    dorm.seed(db)
    dorm.guardianship(db)
    _readers(db, dorm.BARN)
    assert dorm.run(client)["owners_told"] >= 1
    ended = client.post(f"{dorm.MINE}/{dorm.VET}/revoke", headers=dorm.h(dorm.GUARD))   # the guardian ends the vet
    assert ended.status_code == 200, ended.text
    for uid in BARN_READERS:
        rows = _served(client, uid, dorm.BARN)
        _pinned(rows, DORMANCY)
        _barn_reader_is_told_no_reason_and_no_minor(rows, {dorm.KID, "s_do"})
        assert rows["provider_dormancy.owner_revoked"]["metadata"]["horse_ids"] == ["do-h3"]   # what was ended stays
        # Known limit (H1): the guardian's rows name them, as the barn's own rider records already would.
        for action in ("provider_dormancy.owner_revoked", "ledger_grant.revoked"):
            assert (rows[action]["actor_user_id"], rows[action]["actor_role"]) == (dorm.GUARD, "parent"), action
    for uid in PLATFORM_READERS:
        rows = _served(client, uid, dorm.BARN)
        assert rows["ledger_grant.revoked"]["metadata"]["reason"] == GUARDIAN_REVOKE_REASON, uid
        assert rows["provider_dormancy.owner_revoked"]["metadata"]["on_behalf_of"] == {"do-h3": dorm.KID}, uid
    # never rewritten
    stored = db.audit_log.find_one({"action": "provider_dormancy.owner_revoked"})
    assert stored["metadata"]["on_behalf_of"] == {"do-h3": dorm.KID}
    assert db.audit_log.find_one({"action": "ledger_grant.revoked"})["metadata"]["reason"] == GUARDIAN_REVOKE_REASON


# ---- word sharing: the minor's guardian shares a vet's words, then withdraws them -------------------------------------

WORDS = {
    "provider.visit.planned": ({"horse_ids", "mode"}, None),
    "provider.visit.result_recorded": ({"correction", "horse_id", "outcome"}, None),
    # Known limit (H2): acting_for_minor, which the barn's shared-words views show by design.
    "provider_visit.words_shared": ({"acting_for_minor", "horse_id", "ledger", "result_version", "share_id"}, None),
    "provider_visit.words_withdrawn": ({"horse_id", "result_version", "share_id", "was_shown"}, None),
}


def test_word_sharing_serves_barn_readers_no_reason_and_no_minor(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,service_closure,word_sharing")
    db = ws.seed(isolated_app_database)
    _readers(db, ws.BARN)
    visit = ws.plan(client, "ws-h2")
    ws.result(client, visit, "ws-h2")
    assert ws.share(client, ws.GUARD, visit, "ws-h2").status_code == 200
    assert ws.withdraw(client, ws.GUARD, visit, "ws-h2").status_code == 200
    for uid in BARN_READERS:
        rows = _served(client, uid, ws.BARN)
        _pinned(rows, WORDS)
        _barn_reader_is_told_no_reason_and_no_minor(rows, {ws.KID, "s_ws", "own-kid"})
        assert rows["provider_visit.words_shared"]["metadata"]["acting_for_minor"] is True
        assert rows["provider_visit.words_shared"]["actor_role"] == "parent"   # H1


# ---- visit requests: the minor's guardian asks, then their link is suspended ------------------------------------------

VISITS = {
    "provider_visit_request.created": ({"provider_user_id", "status", "visit_id"}, None),
    # Known limit (M1): the reason is only ever written for a guardian's request.
    "provider_visit_request.closed": ({"horse_ids", "reason", "requested_by", "visit_cancelled"},
                                      "asker_no_longer_speaks"),
}


def test_visit_requests_serve_barn_readers_no_reason_but_the_known_limit_and_no_minor(client, isolated_app_database,
                                                                                    monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "visit_requests,provider_visits,guardian_visit_requests")
    db = vq.seed(isolated_app_database)
    _readers(db, vq.BARN)
    kid, guard = "vq-kid2", "vq-guard2"   # the helper's own ids, so the finally pops them even if it stops halfway
    try:
        assert vq._minor_and_guardian(db) == (kid, guard)
        db.guardian_links.update_one({"id": "gl_vq2"}, {"$set": {"authority_scopes": ["RELATIONSHIP_ADMINISTRATION"]}})
        db.horses.update_one({"id": "vq-h1"}, {"$set": {"owner_id": kid}})
        asked = vq.ask(client, guard)
        assert asked.status_code == 201, asked.text
        db.guardian_links.update_one({"id": "gl_vq2"}, {"$set": {"status": "suspended"}})
        assert vq.accept(client, asked.json()["id"]).status_code == 409   # answering finds it closed
        for uid in BARN_READERS:
            rows = _served(client, uid, vq.BARN)
            _pinned(rows, VISITS)
            _barn_reader_is_told_no_reason_and_no_minor(rows, {kid, "s_vq2"})
            assert rows["provider_visit_request.closed"]["metadata"]["requested_by"] == guard
    finally:
        for uid in (kid, guard):
            vq.ROLES.pop(uid, None)


# ---- the view itself ------------------------------------------------------------------------------------------------

def test_the_adult_owners_reason_is_masked_alongside_so_removed_marks_no_minor():
    assert view.MASKED_REASONS == {GUARDIAN_REVOKE_REASON, OWNER_REVOKE_REASON}
    barn = {"id": "x", "role": "barn_manager"}
    row = {"metadata": {"reason": OWNER_REVOKE_REASON, "on_behalf_of": {}, "nested": [{"reason": GUARDIAN_REVOKE_REASON}]}}
    assert view.shown(row, barn)["metadata"] == {"reason": view.REMOVED, "nested": [{"reason": view.REMOVED}]}
    assert row["metadata"]["reason"] == OWNER_REVOKE_REASON   # a copy
    support = {"id": "y", "role": "admin", "platform_role": "support_admin"}
    assert view.shown(row, support) is row                    # a platform reader: the full record


# P2 (lead, 12 Nov 2026): client-request rows written before P2 in a provider's workspace.

def test_older_client_request_rows_tell_a_barn_reader_nothing_about_the_address(client, isolated_app_database):
    db = isolated_app_database
    barn = "au-practice"
    _readers(db, barn)
    created = {"id": "a-old-created", "ts": "2026-11-01T00:00:00+00:00", "barn_id": barn, "actor_user_id": "vet-x",
               "action": "provider_client_request.created", "resource_type": "provider_client_request",
               "resource_id": "pcr-old", "outcome": "success",
               "metadata": {"owner_user_id": "minor-x", "awaiting_signup": False, "provider_category": "vet",
                            "mail_status": "not_sent"}}
    resolved = {"id": "a-old-resolved", "ts": "2026-11-01T00:00:01+00:00", "barn_id": barn, "actor_user_id": "vet-x",
                "action": "minor_communication.delivery_resolved", "resource_type": "provider_client_request",
                "resource_id": "pcr-old", "outcome": "success", "metadata": {"minors": 1, "held": 1}}
    # The same action for another source stays served: only client-request delivery rows are left out.
    other = {**resolved, "id": "a-old-other", "resource_type": "message", "resource_id": "msg-1"}
    db.audit_log.insert_many([dict(created), dict(resolved), dict(other)])
    for uid in BARN_READERS:
        served = _served(client, uid, barn)
        assert set(served) == {"provider_client_request.created", "minor_communication.delivery_resolved"}, uid
        assert served["provider_client_request.created"]["metadata"] == {"provider_category": "vet"}, uid
        assert served["minor_communication.delivery_resolved"]["resource_type"] == "message", uid
        headers = {"Authorization": "Bearer " + create_token(uid, READERS[uid][0], barn), "X-Active-Barn": barn}
        page = client.get("/api/audit-logs", headers=headers,
                          params={"resource_type": "provider_client_request", "limit": 200}).json()
        assert page["total"] == len(page["items"]) == 1, (uid, page["total"])   # the total counts what is served
    for uid in PLATFORM_READERS:
        headers = {"Authorization": "Bearer " + create_token(uid, READERS[uid][0], barn), "X-Active-Barn": barn}
        items = [r for r in client.get("/api/audit-logs", headers=headers, params={"limit": 200}).json()["items"]
                 if r["action"] != "audit_logs.view"]
        by_id = {r["id"]: r for r in items}
        assert set(by_id) == {"a-old-created", "a-old-resolved", "a-old-other"}, uid
        assert by_id["a-old-created"]["metadata"] == created["metadata"], uid
        assert by_id["a-old-resolved"]["metadata"] == resolved["metadata"], uid
