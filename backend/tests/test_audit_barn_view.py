"""What a barn reader of the audit log is served from the guardian flows (the lead, 12 Nov 2026).

For a barn admin or manager, GET /api/audit-logs drops on_behalf_of (the minor's id) and shows the dormancy revoke
reasons as written (founder, 21i, 15 Nov 2026: "guardian's reason may be shown"; #1428 had shown them as "Removed");
a platform reader (support included) sees the full record; the stored rows are unchanged (audit is never rewritten).

The guardian flows that write audit rows (dormancy, word sharing, visit requests) are driven through their real routes,
and every row a barn reader is then served is pinned exactly: its action, its metadata keys at any depth and its
reason. So a new metadata key, a new action or a new reason code in these flows fails here until it is masked or named.
Over every field of every served row, too: no on_behalf_of, no value equal to the minor's user or profile id, no
value under a key naming a reason other than a dormancy reason as written. The total counts only what is served.

Known limits, pinned as they stand (the barn already holds who is a minor through its rider records, and its
shared-words views show acting_for_minor by design): the actor fields on a guardian's rows (actor_role "parent") and
acting_for_minor on provider_visit.words_shared.

Real application, normal JWT, test DB."""
from __future__ import annotations

import test_provider_dormancy as dorm
import test_provider_service_menu as sm
import test_provider_visit_requests as vq
import test_provider_word_sharing as ws
from core import audit_barn_view as view
from core.auth import create_token
from core.provider_dormancy import DORMANCY_REASONS, GUARDIAN_REVOKE_REASON, OWNER_REVOKE_REASON
from test_provider_dormancy import enabled  # noqa: F401

READERS = {   # id: (barn role, platform role)
    "au-manager": ("barn_manager", None),
    "au-admin": ("admin", None),
    "au-platform": ("admin", "platform_admin"),
    "au-support": ("admin", "support_admin"),
}
BARN_READERS = ("au-manager", "au-admin")
PLATFORM_READERS = ("au-platform", "au-support")
SHOWN_REASONS = set(DORMANCY_REASONS)   # what a barn reader may read from these flows, as written (founder, 21i)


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
    assert got.json()["total"] == len(got.json()["items"]), uid   # it counts only what is served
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


def _barn_reader_is_told_no_minor(rows, minor_ids):
    for action, row in rows.items():   # the whole row: metadata, resource_id and the rest
        for key, value in _leaves(row):
            assert key not in view.MINOR_ID_KEYS, (action, key)
            assert value not in minor_ids, (action, key, value)
            if isinstance(key, str) and "reason" in key and key != value:
                assert value in SHOWN_REASONS, (action, key, value)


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
    # 21i: the guardian's stated reason, as written.
    "ledger_grant.revoked": ({"category", "grantee_user_id", "horse_id", "previous_status", "reason", "retroactive"},
                             GUARDIAN_REVOKE_REASON),
}


def test_dormancy_barn_readers_read_the_guardians_reason_and_no_minor_and_platform_readers_the_full_record(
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
        _barn_reader_is_told_no_minor(rows, {dorm.KID, "s_do"})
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
        _barn_reader_is_told_no_minor(rows, {ws.KID, "s_ws", "own-kid"})
        assert rows["provider_visit.words_shared"]["metadata"]["acting_for_minor"] is True
        assert rows["provider_visit.words_shared"]["actor_role"] == "parent"   # H1


# ---- visit requests: the minor's guardian asks, then their link is suspended ------------------------------------------

VISITS = {
    "provider_visit_request.created": ({"provider_user_id", "status", "visit_id"}, None),
}


def test_visit_requests_serve_barn_readers_no_closing_and_no_minor(client, isolated_app_database, monkeypatch):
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
            _barn_reader_is_told_no_minor(rows, {kid, "s_vq2"})
        for uid in PLATFORM_READERS:   # the closing is in the log, and a platform reader is served all of it
            closing = _served(client, uid, vq.BARN)["provider_visit_request.closed"]["metadata"]
            assert (closing["reason"], closing["requested_by"]) == ("asker_no_longer_speaks", guard), uid
    finally:
        for uid in (kid, guard):
            vq.ROLES.pop(uid, None)


# ---- service requests: a closing row as the next change to core/provider_service_menu.py writes it -------------------

def test_a_service_requests_closing_is_served_only_to_platform_readers(client, isolated_app_database):
    db = sm.seed(isolated_app_database)
    _readers(db, sm.BARN)
    closed = {"id": "a-closed", "ts": "2026-12-01T00:00:00+00:00", "barn_id": sm.BARN, "actor_user_id": None,
              "actor_role": "system", "action": "provider_service_menu.request_closed",
              "resource_type": "provider_service_request", "resource_id": "psr-closed", "outcome": "success",
              "metadata": {"provider_user_id": sm.VET}}
    submitted = {**closed, "id": "a-submitted", "actor_user_id": sm.OWNER, "actor_role": "horse_owner",
                 "action": "provider_service_menu.request_submitted"}
    db.audit_log.insert_many([dict(closed), dict(submitted)])
    for uid in BARN_READERS:
        _pinned(_served(client, uid, sm.BARN),
                {"provider_service_menu.request_submitted": ({"provider_user_id"}, None)})
    for uid in PLATFORM_READERS:
        assert _served(client, uid, sm.BARN)["provider_service_menu.request_closed"]["resource_id"] == "psr-closed", uid


# ---- the view itself ------------------------------------------------------------------------------------------------

def test_a_barn_reader_reads_both_dormancy_reasons_as_written_and_never_the_minor():
    """21i (founder, 15 Nov 2026): the guardian's reason may be shown, so neither code is masked, at any depth; the
    minor's id (on_behalf_of) is still dropped. Only what the barn reader is served changes."""
    barn = {"id": "x", "role": "barn_manager"}
    row = {"metadata": {"reason": OWNER_REVOKE_REASON, "on_behalf_of": {"h1": "kid"},
                        "nested": [{"reason": GUARDIAN_REVOKE_REASON}]}}
    assert view.shown(row, barn)["metadata"] == {"reason": OWNER_REVOKE_REASON,
                                                 "nested": [{"reason": GUARDIAN_REVOKE_REASON}]}
    assert row["metadata"]["on_behalf_of"] == {"h1": "kid"}   # a copy: the stored row keeps it
    support = {"id": "y", "role": "admin", "platform_role": "support_admin"}
    assert view.shown(row, support) is row                    # a platform reader: the full record


def test_showing_the_reason_widens_no_reader_beyond_the_barns_admins_and_managers(client, isolated_app_database,
                                                                                 enabled):
    """21i shows the reason to whoever reads the barn's audit log, so who that is must not grow: audit:read is held by
    admins and managers only and cannot be delegated (checked on the permission core, with every delegable capability
    merged in); the vet and the guardian from the dormancy flow are sent to the barn's log and refused for audit:read.
    Which barn a row is filed in is not checked here (see the PR's known limits)."""
    from core.delegation import DELEGABLE_CAPABILITIES
    from core.permissions import _DENY_MESSAGES, CAPABILITIES, has_capability
    assert CAPABILITIES["audit:read"] == {"admin", "barn_manager"}
    assert "audit:read" not in DELEGABLE_CAPABILITIES
    for role in ("veterinarian", "farrier", "service_provider", "trainer", "parent", "horse_owner", "rider"):
        assert not has_capability({"role": role, "delegated_capabilities": list(DELEGABLE_CAPABILITIES)},
                                  "audit:read"), role
    db = isolated_app_database
    dorm.seed(db)
    dorm.guardianship(db)
    _readers(db, dorm.BARN)
    assert dorm.run(client)["owners_told"] >= 1
    assert client.post(f"{dorm.MINE}/{dorm.VET}/revoke", headers=dorm.h(dorm.GUARD)).status_code == 200
    for uid in (dorm.VET, dorm.GUARD):
        role = db.users.find_one({"id": uid})["role"]
        headers = {"Authorization": "Bearer " + create_token(uid, role, dorm.BARN), "X-Active-Barn": dorm.BARN}
        refused = client.get("/api/audit-logs", headers=headers)
        assert refused.status_code == 403, uid
        assert refused.json()["detail"] == _DENY_MESSAGES["audit:read"], (uid, refused.text)   # refused for audit:read


def test_a_reason_row_is_served_to_a_barn_reader_only_when_its_grant_is_in_their_barn(client, isolated_app_database, enabled,
                                                                         monkeypatch):
    """The lead, 15 Nov 2026: a row whose barn can't be decided is shown to no barn reader. A grant with no barn is
    audited under the acting guardian's own barn (or primary), so the barn reading the guardian's reason would not be
    the horse's. An allowlist: the row is served only while its grant is in the reader's barn; a grant with no barn,
    an empty one, another barn's, a deleted one, or grants that can't be read all leave it out, and the total counts
    only what is served. A platform reader is always served it."""
    db = isolated_app_database
    dorm.seed(db)
    dorm.guardianship(db)
    _readers(db, dorm.BARN)
    assert dorm.run(client)["owners_told"] >= 1
    assert client.post(f"{dorm.MINE}/{dorm.VET}/revoke", headers=dorm.h(dorm.GUARD)).status_code == 200
    row = db.audit_log.find_one({"action": "ledger_grant.revoked"})
    assert row["metadata"]["reason"] == GUARDIAN_REVOKE_REASON and row["barn_id"] == dorm.BARN
    db.horse_access_grants.update_one({"id": row["resource_id"]}, {"$unset": {"barn_id": ""}})   # a grant with no barn

    def served(uid):
        headers = {"Authorization": "Bearer " + create_token(uid, READERS[uid][0], dorm.BARN), "X-Active-Barn": dorm.BARN}
        got = client.get("/api/audit-logs", headers=headers, params={"limit": 200}).json()
        rows = [r for r in got["items"] if r["action"] != "audit_logs.view"]
        views = sum(1 for r in got["items"] if r["action"] == "audit_logs.view")
        assert got["total"] == len(rows) + views, uid   # the total counts only what is served
        return {r["action"] for r in rows}

    for uid in BARN_READERS:
        assert "ledger_grant.revoked" not in served(uid), uid
        assert "provider_dormancy.owner_revoked" in served(uid), uid   # only the reason row is left out
    for uid in PLATFORM_READERS:
        assert "ledger_grant.revoked" in served(uid), uid
    for barn in ("", "another-barn"):   # an empty barn, or a grant now in another barn: left out too
        db.horse_access_grants.update_one({"id": row["resource_id"]}, {"$set": {"barn_id": barn}})
        assert "ledger_grant.revoked" not in served(BARN_READERS[0]), barn
    grant = db.horse_access_grants.find_one({"id": row["resource_id"]})
    db.horse_access_grants.delete_one({"id": row["resource_id"]})   # a grant since deleted: left out
    assert "ledger_grant.revoked" not in served(BARN_READERS[0])
    db.horse_access_grants.insert_one({**grant, "barn_id": dorm.BARN})
    assert "ledger_grant.revoked" in served(BARN_READERS[0])   # in the reader's barn: served

    from motor.motor_asyncio import AsyncIOMotorCollection

    async def unreadable(self, *args, **kwargs):
        raise RuntimeError("synthetic: grants unreadable")
    monkeypatch.setattr(AsyncIOMotorCollection, "distinct", unreadable)
    assert "ledger_grant.revoked" not in served(BARN_READERS[0])   # fail closed
    assert "provider_dormancy.owner_revoked" in served(BARN_READERS[0])   # the rest of the log is still served
    assert "ledger_grant.revoked" in served(PLATFORM_READERS[0])


# ---- follow-ups to #1486 (the lead, 15 Nov 2026) -----------------------------------------------------------------------

def _served_in(client, uid, role, barn):
    headers = {"Authorization": "Bearer " + create_token(uid, role, barn), "X-Active-Barn": barn}
    got = client.get("/api/audit-logs", headers=headers, params={"limit": 200})
    assert got.status_code == 200, (uid, barn, got.text)
    return {r["action"]: r for r in got.json()["items"] if r["action"] != "audit_logs.view"}


def test_a_manager_of_two_barns_reads_the_reason_only_in_the_barn_its_grant_is_in(client, isolated_app_database,
                                                                                 enabled):
    """A person who manages two barns reads each barn's log in that barn: the guardian's reason in the horse's barn,
    and nothing of it from the other barn, whose grants hold no such revoke."""
    db = isolated_app_database
    dorm.seed(db)
    dorm.guardianship(db)
    other = "au-other-barn"
    db.barns.insert_one({"id": other, "name": "Other", "status": "active"})
    db.users.insert_one({"id": "au-two", "barn_id": other, "role": "barn_manager", "full_name": "Two Barns",
                         "email": "au-two@example.invalid", "email_verified": True, "account_status": "active",
                         "role_status": "active"})
    for barn in (other, dorm.BARN):
        db.account_memberships.insert_one({"id": f"m-au-two-{barn}", "user_id": "au-two", "account_id": barn,
                                           "barn_id": barn, "account_type": "facility", "role": "barn_manager",
                                           "role_status": "active", "membership_status": "active"})
    assert dorm.run(client)["owners_told"] >= 1
    assert client.post(f"{dorm.MINE}/{dorm.VET}/revoke", headers=dorm.h(dorm.GUARD)).status_code == 200
    here = _served_in(client, "au-two", "barn_manager", dorm.BARN)
    assert here["ledger_grant.revoked"]["metadata"]["reason"] == GUARDIAN_REVOKE_REASON
    assert "on_behalf_of" not in here["provider_dormancy.owner_revoked"]["metadata"]
    elsewhere = _served_in(client, "au-two", "barn_manager", other)
    assert "ledger_grant.revoked" not in elsewhere and "provider_dormancy.owner_revoked" not in elsewhere


def test_a_grant_with_no_barn_at_revoke_time_files_by_the_fallback_and_no_barn_reader_is_served_it(
        client, isolated_app_database, enabled):
    """The real fallback: the minor's grant has no barn when the guardian ends the dormant vet, so core/audit.record
    files the row under the guardian's own barn. No barn reader of that barn is served it; a platform reader is."""
    db = isolated_app_database
    dorm.seed(db)
    dorm.guardianship(db)
    _readers(db, dorm.BARN)
    assert dorm.run(client)["owners_told"] >= 1
    db.horse_access_grants.update_many({"horse_id": "do-h3"}, {"$unset": {"barn_id": ""}})   # before the revoke
    assert client.post(f"{dorm.MINE}/{dorm.VET}/revoke", headers=dorm.h(dorm.GUARD)).status_code == 200
    row = db.audit_log.find_one({"action": "ledger_grant.revoked"})
    guardian = db.users.find_one({"id": dorm.GUARD})
    assert row["metadata"]["reason"] == GUARDIAN_REVOKE_REASON
    assert db.horse_access_grants.find_one({"id": row["resource_id"]}).get("barn_id") is None
    assert row["barn_id"] == guardian["barn_id"]   # filed by the fallback, not by the grant
    for uid in BARN_READERS:
        assert "ledger_grant.revoked" not in _served(client, uid, guardian["barn_id"]), uid
    for uid in PLATFORM_READERS:
        assert _served(client, uid, guardian["barn_id"])["ledger_grant.revoked"]["metadata"]["reason"] == \
            GUARDIAN_REVOKE_REASON, uid


def test_the_clause_names_the_action_the_reasons_and_the_placed_grants_exactly():
    """Dropping ``action`` or ``metadata.reason`` from the clause would leave out rows it must not touch (every
    ledger_grant.revoked row, or any action carrying these codes): pinned exactly."""
    import asyncio
    from core.provider_dormancy import DORMANCY_REASONS

    class Grants:
        async def distinct(self, key, query):
            assert key == "id" and query == {"barn_id": "barn-x", "revoke_reason": {"$in": list(DORMANCY_REASONS)}}
            return ["g-1"]

    class Db(dict):
        def __getitem__(self, name):
            return Grants()

    clause = asyncio.run(view.reason_rows_outside_barn_clause(Db(), {"id": "m", "role": "barn_manager",
                                                                      "barn_id": "barn-x"}))
    assert clause == [{"action": "ledger_grant.revoked", "metadata.reason": {"$in": list(DORMANCY_REASONS)},
                       "resource_id": {"$nin": ["g-1"]}}]
    assert asyncio.run(view.reason_rows_outside_barn_clause(Db(), {"id": "p", "role": "admin",
                                                                    "platform_role": "platform_admin"})) == []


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
