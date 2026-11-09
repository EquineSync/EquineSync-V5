"""Lead ruling, 9 Nov 2026 (Providers 4b): when a duplicate horse profile is merged, an open provider recommendation
moves to the kept horse, so its decision follows the horse. Its one-open key (provider:horse:kind) is re-keyed with it.
Where the kept horse already has an open recommendation of the same kind from the same provider, the moved one closes as
merged into that one, and the provider is told. Decided and withdrawn ones stay on the old profile as evidence.

Real application, normal JWT, test DB, the C81 merge run (core/horse_merge_run.py, registry KEYED_BY_HORSE)."""
from __future__ import annotations

import asyncio
import os

import pytest
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import DuplicateKeyError

from core import hlc_features, provider_features
from core import provider_recommendations as pr
from core.auth import create_token

BARN = "barn_prm"
ADMIN, OWNER, VET, FARRIER = "prm_admin", "prm_owner", "prm_vet", "prm_farrier"


def _headers(uid=ADMIN, role="admin"):
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


@pytest.fixture(autouse=True)
def merge_on(monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, "merge_moves_records")
    monkeypatch.setenv(provider_features.ENV_VAR, "provider_recommendations")


def _rec(rid, provider, horse, kind, status="open", name="comet"):
    return {"id": rid, "barn_id": BARN, "horse_id": horse, "horse_name": name, "provider_user_id": provider, "kind": kind,
            "text": "Private words prm", "medication": None, "status": status,
            "open_key": f"{provider}:{horse}:{kind}" if status == "open" else None, "owner_decision": None,
            "management_decision": None, "decided_at": None, "withdrawn_at": None, "decline_explanation": None,
            "created_at": "2026-11-01T00:00:00+00:00", "updated_at": "2026-11-01T00:00:00+00:00", "version": 1}


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "PRM", "status": "active", "timezone": "America/Denver"})
    db.users.insert_many([{"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                           "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "adult"}
                          for uid, role in ((ADMIN, "admin"), (OWNER, "horse_owner"), (VET, "veterinarian"), (FARRIER, "farrier"))])
    db.horses.insert_many([{"id": "h_main", "barn_id": BARN, "name": "Comet", "status": "active", "owner_id": OWNER},
                           {"id": "h_dup", "barn_id": BARN, "name": "comet", "status": "active", "owner_id": OWNER}])
    # The index 4a builds (core/provider_recommendations.ensure_indexes), as production has it.
    db.provider_recommendations.create_index("open_key", unique=True, name="provider_recommendations_one_open",
                                             partialFilterExpression={"open_key": {"$type": "string"}})
    db.provider_recommendations.insert_many([
        _rec("r_feed", VET, "h_dup", "feed"),                         # moves, re-keyed
        _rec("r_done", VET, "h_dup", "turnout", status="accepted"),   # decided: evidence, stays
        _rec("r_gone", VET, "h_dup", "exercise", status="withdrawn"), # withdrawn: stays
        _rec("r_clash", VET, "h_dup", "medication"),                  # the vet already has one open on the kept horse
        _rec("r_held", VET, "h_main", "medication", name="Comet"),
        _rec("r_farrier", FARRIER, "h_dup", "medication"),            # another provider: no clash, moves
    ])


def _merge_and_finish(client):
    version = client.get("/api/horses/h_main/merge-preview?source_horse_id=h_dup", headers=_headers()).json()["version"]
    response = client.post("/api/horses/h_main/merge", headers=_headers(),
                           json={"source_horse_id": "h_dup", "reason": "Entered twice", "preview_version": version})
    assert response.status_code == 200, response.text
    for _ in range(20):
        run = client.post(f"/api/horses/h_main/merge-runs/{response.json()['run']['id']}/continue", headers=_headers()).json()
        if run["state"] != "running":
            return run
    raise AssertionError("the run never finished")


def _sweep(db, times=1):
    """The merge sweep, as core/lifespan runs it."""
    from core import horse_merge_run as run_module

    async def go():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            for _ in range(times):
                await run_module.sweep(motor[db.name])
        finally:
            motor.close()
    asyncio.run(go())


def _told(db):
    return [(n["user_id"], n["event_id"]) for n in db.notifications.find({"event_type": "provider.recommendation.merged"})]


def _row(db, rid):
    return db.provider_recommendations.find_one({"id": rid}, {"_id": 0})


def test_an_open_recommendation_follows_the_kept_horse_and_its_key_with_it(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    run = _merge_and_finish(client)
    assert run["state"] == "completed", run

    feed = _row(db, "r_feed")
    assert (feed["horse_id"], feed["open_key"], feed["status"]) == ("h_main", f"{VET}:h_main:feed", "open")
    farrier = _row(db, "r_farrier")
    assert (farrier["horse_id"], farrier["open_key"], farrier["status"]) == ("h_main", f"{FARRIER}:h_main:medication", "open")
    # the re-keyed key is what the index guards: a second open feed recommendation by the vet on the kept horse is refused
    with pytest.raises(DuplicateKeyError):
        db.provider_recommendations.insert_one(_rec("r_again", VET, "h_main", "feed"))
    # the journal records the key's change next to the reference's, for undo
    entry = db.horse_merge_move_items.find_one({"collection": "provider_recommendations", "state": "moved",
                                                "changes.path": "open_key", "changes.before": f"{VET}:h_dup:feed"})
    assert entry and {c["path"] for c in entry["changes"]} == {"horse_id", "open_key"}
    assert "Private words prm" not in str(list(db.horse_merge_move_items.find({})))   # the provider's text is never journalled


def test_decided_and_withdrawn_recommendations_stay_as_evidence(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _merge_and_finish(client)
    for rid, status in (("r_done", "accepted"), ("r_gone", "withdrawn")):
        row = _row(db, rid)
        assert (row["horse_id"], row["status"], row["open_key"]) == ("h_dup", status, None), rid
    # only the three open ones were touched (r_feed, r_clash, r_farrier), and none was left for a person
    journal = {state: db.horse_merge_move_items.count_documents({"collection": "provider_recommendations", "state": state})
               for state in ("moved", "left")}
    assert journal == {"moved": 3, "left": 0}


def test_a_clash_closes_the_moved_one_into_the_open_one_and_tells_the_provider_once(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _merge_and_finish(client)

    clash, held = _row(db, "r_clash"), _row(db, "r_held")
    assert (clash["horse_id"], clash["status"], clash["merged_into"], clash["open_key"]) == ("h_main", "merged", "r_held", None)
    assert isinstance(clash["merged_at"], str) and clash["merged_at"] == clash["updated_at"]
    assert clash["merge_told"] is True   # the notice was written, so the sweep has nothing left to tell
    assert (held["status"], held["open_key"], held["horse_id"]) == ("open", f"{VET}:h_main:medication", "h_main")
    # the move wrote the holder, so a withdraw or decision on it during the move conflicts and is retried
    assert held["updated_at"] == clash["merged_at"]
    entry = db.horse_merge_move_items.find_one({"collection": "provider_recommendations", "changes.after": "merged"})
    assert {c["path"] for c in entry["changes"]} == {"horse_id", "open_key", "status", "merged_into", "merged_at",
                                                     "updated_at", "merge_told"}
    assert {c["path"]: c["before"] for c in entry["changes"]}["status"] == "open"

    told = list(db.notifications.find({"event_type": "provider.recommendation.merged"}, {"_id": 0}))
    assert [(n["user_id"], n["event_id"]) for n in told] == [(VET, "r_clash")]
    assert "Comet" in told[0]["title"] and "medication" in told[0]["title"]
    assert "stays open" not in told[0]["summary"] and "combined into it" in told[0]["summary"]   # true when read late too
    assert told[0]["subject_horse_ids"] == ["h_main"] and told[0]["link"] == "/service-provider/recommendations"
    assert OWNER not in str(told[0])   # the notice names no owner
    assert told[0]["barn_id"] == BARN   # so a provider based elsewhere reads which barn
    # told once: a second call (a retried pass, a second worker) writes nothing new
    motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
    try:
        asyncio.run(pr.tell_merged(motor[db.name], "r_clash"))
    finally:
        motor.close()
    _sweep(db)
    assert db.notifications.count_documents({"event_type": "provider.recommendation.merged"}) == 1

    # the provider reads it as combined, and can't withdraw it
    mine = client.get("/api/service-provider/recommendations", headers=_headers(VET, "veterinarian")).json()["items"]
    merged = next(item for item in mine if item["id"] == "r_clash")
    assert merged["status"] == "merged" and merged["merged_at"] == clash["merged_at"]
    refused = client.post("/api/service-provider/recommendations/r_clash/withdraw", headers=_headers(VET, "veterinarian"))
    assert refused.status_code == 409 and "combined" in refused.json()["detail"]


def test_with_the_feature_off_the_close_happens_and_the_provider_is_told_once_it_is_on(client, isolated_app_database,
                                                                                      monkeypatch):
    monkeypatch.setenv(provider_features.ENV_VAR, "")
    db = isolated_app_database
    _seed(db)
    _merge_and_finish(client)
    _sweep(db)
    assert _row(db, "r_clash")["status"] == "merged" and _row(db, "r_clash")["merge_told"] is False
    assert _told(db) == []   # the page it points to is off, so not yet
    monkeypatch.setenv(provider_features.ENV_VAR, "provider_recommendations")
    _sweep(db, times=2)
    assert _told(db) == [(VET, "r_clash")] and _row(db, "r_clash")["merge_told"] is True


def test_a_lost_notice_is_sent_by_the_sweep(client, isolated_app_database, monkeypatch):
    from core import in_app_notices
    db = isolated_app_database
    _seed(db)
    real = in_app_notices.insert_one

    async def down(*args, **kwargs):
        raise RuntimeError("notices are down")

    monkeypatch.setattr(in_app_notices, "insert_one", down)
    _merge_and_finish(client)
    assert _row(db, "r_clash")["status"] == "merged" and _row(db, "r_clash")["merge_told"] is False and _told(db) == []
    monkeypatch.setattr(in_app_notices, "insert_one", real)
    _sweep(db, times=2)
    assert _told(db) == [(VET, "r_clash")] and _row(db, "r_clash")["merge_told"] is True


def test_a_holder_withdrawn_mid_move_is_never_merged_into(client, isolated_app_database, monkeypatch):
    """The race the touch closes: the provider withdraws the open one on the kept horse after the move's snapshot was
    taken (its row read comes first) and before the move commits. The snapshot still shows the holder open, so without
    a write to it the move would close into a withdrawn row. With it, the write conflicts, the row's transaction is
    tried again, and it moves with its own key."""
    from core import horse_merge_run as run_module
    db = isolated_app_database
    _seed(db)
    real, raced = run_module._key_changes, []

    async def racing(db_, collection, row, keyed, source, target, session):
        if row.get("id") == "r_clash" and not raced:
            raced.append(True)
            db.provider_recommendations.update_one({"id": "r_held"}, {"$set": {"status": "withdrawn", "open_key": None}})
        return await real(db_, collection, row, keyed, source, target, session)

    monkeypatch.setattr(run_module, "_key_changes", racing)
    _merge_and_finish(client)
    assert raced
    clash = _row(db, "r_clash")
    assert (clash["status"], clash["horse_id"], clash["open_key"]) == ("open", "h_main", f"{VET}:h_main:medication")
    assert clash.get("merged_into") is None and _row(db, "r_held")["status"] == "withdrawn"
    assert db.notifications.count_documents({"event_type": "provider.recommendation.merged"}) == 0


def test_a_holder_created_mid_move_is_merged_into_not_duplicated(client, isolated_app_database, monkeypatch):
    """The other race: the vet creates an open feed recommendation on the kept horse after the move's snapshot was taken
    and before it commits. The snapshot shows no holder, so the move re-keys onto that key. MongoDB reports a write
    conflict (the unique index is checked against what is committed, not the snapshot), so the row is tried again and
    closes into the new one: the provider never ends up with two open feed recommendations on the kept horse."""
    from core import horse_merge_run as run_module
    db = isolated_app_database
    _seed(db)
    real, raced = run_module._key_changes, []

    async def racing(db_, collection, row, keyed, source, target, session):
        if row.get("id") == "r_feed" and not raced:
            raced.append(True)
            db.provider_recommendations.insert_one(_rec("r_new", VET, "h_main", "feed", name="Comet"))
        return await real(db_, collection, row, keyed, source, target, session)

    monkeypatch.setattr(run_module, "_key_changes", racing)
    _merge_and_finish(client)
    assert raced
    feed, new = _row(db, "r_feed"), _row(db, "r_new")
    assert db.provider_recommendations.count_documents({"open_key": f"{VET}:h_main:feed"}) == 1
    assert (new["status"], new["open_key"]) == ("open", f"{VET}:h_main:feed")
    assert (feed["status"], feed["horse_id"], feed["merged_into"]) == ("merged", "h_main", "r_new")
