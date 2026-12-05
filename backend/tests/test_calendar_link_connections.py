"""The private-link store. Generated keys, synthetic links and the real Mongo authorization/limit boundaries."""
import asyncio
import base64
import json
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

BARN = "calendar_barn"
MANAGER = {"id": "manager", "barn_id": BARN, "role": "barn_manager", "full_name": "Grace Hill"}
TRAINER = {"id": "trainer", "barn_id": BARN, "role": "trainer", "full_name": "Jane Fox"}
OTHER = {"id": "other", "barn_id": BARN, "role": "trainer"}
OWNER = {"id": "owner", "barn_id": BARN, "role": "barn_owner"}
FAR = {"id": "far", "barn_id": "elsewhere", "role": "admin"}
LINK = "https://calendar.example.invalid/private/only-a-synthetic-token.ics"
NEW_LINK = "https://calendar.example.invalid/private/another-synthetic-token.ics"
SAFE_KEYS = {"id", "label", "trainer_user_id", "supplier_user_id", "supplier_name", "status", "last_fetched_at",
             "can_use", "can_disconnect"}


def configure(patch, active, *key_ids):
    keys = {kid: base64.b64encode(os.urandom(32)).decode() for kid in key_ids}
    patch.setenv("CALENDAR_LINK_ACTIVE_KEY_ID", active)
    patch.setenv("CALENDAR_LINK_KEYRING_JSON", json.dumps(keys))
    return keys


@pytest.fixture
def run(_require_mongo, monkeypatch):
    configure(monkeypatch, "one", "one", "two")

    def execute(scenario):
        async def go():
            from core import calendar_link_connections as links
            client = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=3000)
            db = client["codex_calendar_links_" + uuid.uuid4().hex[:12]]
            try:
                await db.users.insert_many([dict(p) for p in (MANAGER, TRAINER, OTHER, OWNER, FAR)])
                return await scenario(db, links)
            finally:
                await client.drop_database(db.name)
                client.close()
        return asyncio.run(go())
    return execute


def refused(code):
    return pytest.raises(HTTPException, match=code)


def test_only_supplier_can_use_replace_and_inspect_plaintext(run):
    async def scenario(db, links):
        conn = await links.create_connection(db, MANAGER, TRAINER["id"], LINK)
        cid = conn["id"]
        assert set(conn) == SAFE_KEYS and conn["status"] == "saved" and conn["last_fetched_at"] is None
        assert conn["supplier_name"] == "Grace Hill" and conn["can_use"]
        stored = await db.calendar_link_connections.find_one({"id": cid})
        assert "only-a-synthetic-token" not in repr(stored) + repr(conn)
        for viewer in (TRAINER, OWNER):
            view, = await links.list_connections(db, viewer)
            assert set(view) == SAFE_KEYS and view["can_disconnect"] and not view["can_use"]
            assert view["label"] and view["supplier_name"] == "Grace Hill"
            with refused("calendar_link_forbidden"):
                await links.start_fetch(db, viewer, cid)
            with refused("calendar_link_forbidden"):
                await links.replace_connection(db, viewer, cid, NEW_LINK)
        assert await links.list_connections(db, OTHER) == []
        assert await links.list_connections(db, FAR) == []
        for viewer in (OTHER, FAR):
            with refused("calendar_link_not_found"):
                await links.disconnect(db, viewer, cid)
        lease = await links.start_fetch(db, MANAGER, cid)
        assert lease.url == LINK and "only-a-synthetic-token" not in repr(lease)
        await links.finish_fetch(db, MANAGER, lease, success=True)
        after, = await links.list_connections(db, TRAINER)
        assert after["status"] == "ready" and after["last_fetched_at"]
        # Give the old success a distinct timestamp even on a host where both writes share one clock tick.
        previous = datetime(2024, 1, 1)
        await db.calendar_link_connections.update_one({"id": cid}, {"$set": {"last_fetched_at": previous}})
        await links.finish_fetch(db, MANAGER, lease, success=False)
        failed, = await links.list_connections(db, TRAINER)
        assert failed["status"] == "unavailable" and failed["last_fetched_at"] == previous
    run(scenario)


@pytest.mark.parametrize("viewer", [MANAGER, TRAINER, OWNER])
def test_disconnect_destroys_ciphertext_without_keys(run, monkeypatch, viewer):
    async def scenario(db, links):
        cid = (await links.create_connection(db, MANAGER, "trainer", LINK))["id"]
        monkeypatch.delenv("CALENDAR_LINK_KEYRING_JSON")
        await links.disconnect(db, viewer, cid)
        assert await db.calendar_link_connections.count_documents({"id": cid}) == 0
        with refused("calendar_link_not_found"):
            await links.start_fetch(db, MANAGER, cid)
    run(scenario)


def test_only_current_importer_can_supply_for_current_target(run):
    async def scenario(db, links):
        for actor, target in ((TRAINER, "other"), (OWNER, "trainer"), (FAR, "trainer"),
                              (MANAGER, "unknown"), (MANAGER, "owner")):
            with pytest.raises(HTTPException):
                await links.create_connection(db, actor, target, LINK)
        with refused("calendar_link_invalid"):
            await links.create_connection(db, TRAINER, None, "private input with no scheme")
        assert await db.calendar_link_connections.count_documents({}) == 0
        own = await links.create_connection(db, TRAINER, None, LINK)
        assert own["trainer_user_id"] == own["supplier_user_id"] == "trainer"
    run(scenario)


@pytest.mark.parametrize(("person", "change", "operation"), [
    ("manager", {"role": "trainer"}, "start_fetch"),
    ("manager", {"account_status": "closed"}, "replace_connection"),
    ("trainer", {"role": "groom"}, "finish_fetch"),
    ("trainer", {"role_status": "suspended"}, "check_revision"),
    ("trainer", {"barn_id": "away"}, "list_connections"),
])
def test_next_access_deletes_when_either_party_stops_qualifying(run, person, change, operation):
    async def scenario(db, links):
        cid = (await links.create_connection(db, MANAGER, "trainer", LINK))["id"]
        lease = await links.start_fetch(db, MANAGER, cid)
        await db.users.update_one({"id": person}, {"$set": change})
        if operation == "list_connections":
            assert await links.list_connections(db, MANAGER) == []
        else:
            with pytest.raises(links.ConnectionAccessChanged):
                if operation == "start_fetch":
                    await links.start_fetch(db, MANAGER, cid)
                elif operation == "replace_connection":
                    await links.replace_connection(db, MANAGER, cid, NEW_LINK)
                elif operation == "finish_fetch":
                    await links.finish_fetch(db, MANAGER, lease, success=True)
                else:
                    await links.check_revision(db, MANAGER, cid, lease.revision)
        assert await db.calendar_link_connections.count_documents({"id": cid}) == 0
    run(scenario)


def test_old_lease_cannot_publish_or_import_and_replacement_preserves_usage(run):
    async def scenario(db, links):
        cid = (await links.create_connection(db, MANAGER, "trainer", LINK))["id"]
        old = await links.start_fetch(db, MANAGER, cid)
        for _ in range(8):
            await links.start_fetch(db, MANAGER, cid)
        replaced = await links.replace_connection(db, MANAGER, cid, NEW_LINK)
        assert replaced["id"] == cid
        with refused("calendar_link_changed"):
            await links.finish_fetch(db, MANAGER, old, success=True)
        with refused("calendar_link_changed"):
            await links.start_fetch(db, MANAGER, cid, expected_revision=old.revision)
        new = await links.start_fetch(db, MANAGER, cid)
        assert new.url == NEW_LINK and new.revision != old.revision
        with refused("calendar_link_fetch_limit"):
            await links.start_fetch(db, MANAGER, cid)
    run(scenario)


def test_stored_connections_cap_is_atomic_and_scoped_to_one_barn(run):
    async def scenario(db, links):
        async def make():
            try:
                return await links.create_connection(db, TRAINER, None, LINK)
            except HTTPException as exc:
                assert exc.status_code == 429 and exc.detail["code"] == "calendar_link_barn_limit"
                return None
        results = await asyncio.gather(*(make() for _ in range(17)))
        accepted = [r["id"] for r in results if r]
        assert len(set(accepted)) == len(accepted) == 10
        other = {**OTHER, "barn_id": "other_barn", "id": "other_new"}
        await db.users.insert_one(dict(other))
        assert (await links.create_connection(db, other, None, LINK))["id"] not in accepted
        await links.disconnect(db, TRAINER, accepted[0])
        assert (await make())["id"] not in accepted
    run(scenario)


def test_fetch_limit_is_atomic_and_ages_out_at_one_hour(run):
    async def scenario(db, links):
        cid = (await links.create_connection(db, TRAINER, None, LINK))["id"]
        async def use():
            try:
                return await links.start_fetch(db, TRAINER, cid)
            except HTTPException as exc:
                assert exc.status_code == 429 and exc.detail["code"] == "calendar_link_fetch_limit"
        results = await asyncio.gather(*(use() for _ in range(16)))
        assert sum(r is not None for r in results) == 10
        row = await db.calendar_link_connections.find_one({"id": cid})
        assert len(row["fetches"]) == 10
        # Age one timestamp on the same Mongo clock that enforces the rolling window.
        expired = {"$subtract": ["$$NOW", 3_602_000]}
        remaining = {"$slice": ["$fetches", 1, 9]}
        await db.calendar_link_connections.update_one(
            {"id": cid}, [{"$set": {"fetches": {"$concatArrays": [[expired], remaining]}}}])
        assert (await links.start_fetch(db, TRAINER, cid)).url == LINK
        with refused("calendar_link_fetch_limit"):
            await links.start_fetch(db, TRAINER, cid)
    run(scenario)


def test_rotation_is_authenticated_and_disconnect_stays_final(run, monkeypatch):
    async def scenario(db, links):
        first = (await links.create_connection(db, TRAINER, None, LINK))["id"]
        second = (await links.create_connection(db, TRAINER, None, LINK))["id"]
        rows = await db.calendar_link_connections.find({}).sort("id", 1).to_list(None)
        assert rows[0]["envelope"] != rows[1]["envelope"]
        before = links.receipt_key_bytes()
        old = (await db.calendar_link_connections.find_one({"id": first}))["envelope"]
        monkeypatch.setenv("CALENDAR_LINK_ACTIVE_KEY_ID", "two")
        assert before != links.receipt_key_bytes()
        assert (await links.rotate_envelopes(db))["rotated"] == 2
        keys = json.loads(os.environ["CALENDAR_LINK_KEYRING_JSON"])
        monkeypatch.setenv("CALENDAR_LINK_KEYRING_JSON", json.dumps({"two": keys["two"]}))
        assert (await links.start_fetch(db, TRAINER, first)).url == LINK
        row = await db.calendar_link_connections.find_one({"id": first})
        assert row["envelope"]["key_id"] == "two" and row["envelope"] != old
        other = await db.calendar_link_connections.find_one({"id": second})
        await db.calendar_link_connections.update_one({"id": first}, {"$set": {"envelope": other["envelope"]}})
        with refused("calendar_link_unreadable"):
            await links.start_fetch(db, TRAINER, first)
        await links.disconnect(db, TRAINER, first)
        assert (await links.rotate_envelopes(db))["rotated"] == 0
        assert await db.calendar_link_connections.count_documents({"id": first}) == 0
    run(scenario)


@pytest.mark.parametrize("state", ["missing", "malformed", "wrong_length", "no_active_key"])
def test_missing_or_invalid_dedicated_key_never_falls_back(run, monkeypatch, state):
    async def scenario(db, links):
        if state == "missing":
            monkeypatch.delenv("CALENDAR_LINK_KEYRING_JSON")
        elif state == "malformed":
            monkeypatch.setenv("CALENDAR_LINK_KEYRING_JSON", "invalid private input")
        elif state == "wrong_length":
            monkeypatch.setenv("CALENDAR_LINK_KEYRING_JSON", json.dumps({"one": "YQ=="}))
        else:
            monkeypatch.setenv("CALENDAR_LINK_ACTIVE_KEY_ID", "unprovisioned")
        with refused("calendar_link_unavailable"):
            await links.create_connection(db, TRAINER, None, LINK)
        with refused("calendar_link_unavailable"):
            links.receipt_key_bytes()
        assert await db.calendar_link_connections.count_documents({}) == 0
    run(scenario)


@pytest.mark.parametrize("change", ["disconnect", "home_role", "second_barn_membership", "replace"])
def test_racing_change_stops_row_transaction_and_preserves_revocation(run, change):
    async def scenario(db, links):
        if change == "second_barn_membership":
            await db.users.update_one({"id": "trainer"}, {"$set": {"barn_id": "home"}})
            await db.account_memberships.insert_one({"id": "m", "user_id": "trainer", "barn_id": BARN,
                "account_type": "facility", "membership_status": "active", "role": "trainer", "source": "invite"})
        cid = (await links.create_connection(db, MANAGER, "trainer", LINK))["id"]
        lease = await links.start_fetch(db, MANAGER, cid)
        await db.create_collection("test_rows")
        # Take a transaction snapshot before a concurrent change. Mongo must either retry and refuse or serialize
        # with the change; a stale snapshot read on its own would still allow the insert.
        changed = False
        async def write(session):
            nonlocal changed
            await db.calendar_link_connections.find_one({"id": cid}, session=session)
            if not changed:
                changed = True
                if change == "disconnect":
                    await links.disconnect(db, TRAINER, cid)
                elif change == "replace":
                    await links.replace_connection(db, MANAGER, cid, NEW_LINK)
                elif change == "home_role":
                    await db.users.update_one({"id": "trainer"}, {"$set": {"role": "groom"}})
                else:
                    await db.account_memberships.update_one({"id": "m"}, {"$set": {"membership_status": "ended"}})
            await links.guard_write(db, MANAGER, cid, lease.revision, session=session)
            await db.test_rows.insert_one({"imported": True}, session=session)
        async with await db.client.start_session() as session:
            with pytest.raises(links.ConnectionAccessChanged):
                await session.with_transaction(write)
        assert changed and await db.test_rows.count_documents({}) == 0
        with pytest.raises(links.ConnectionAccessChanged):
            await links.check_revision(db, MANAGER, cid, lease.revision)
        assert await db.calendar_link_connections.count_documents({"id": cid}) == int(change == "replace")
    run(scenario)


@pytest.fixture
def calendar_clock(monkeypatch):
    """Travel from leap day to its 12-calendar-month anniversary."""
    from core import calendar_link_connections as links
    time = [datetime(2024, 2, 29, 12, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr(links, "_now", lambda: time[0], raising=False)
    monkeypatch.setenv("TRAINING_FEATURES", "calendar_import,calendar_private_links")
    return time


def test_expiry_anniversary_sends_one_supplier_notice_and_allows_reconnection(run, calendar_clock, monkeypatch):
    async def scenario(db, links):
        await links.prepare_expiry(db)
        cid = (await links.create_connection(db, MANAGER, "trainer", LINK))["id"]
        await db.lessons.insert_one({"id": "untouched"})
        calendar_clock[0] = datetime(2025, 2, 28, 11, 59, 59, tzinfo=timezone.utc)
        assert (await links.sweep_expired(db))["expired"] == 0
        assert (await links.list_connections(db, TRAINER))[0]["id"] == cid
        lease = await links.start_fetch(db, MANAGER, cid)
        await links.finish_fetch(db, MANAGER, lease, success=False)
        calendar_clock[0] += timedelta(seconds=1)
        monkeypatch.delenv("CALENDAR_LINK_KEYRING_JSON")
        passes = await asyncio.gather(*(links.sweep_expired(db) for _ in range(3)))
        assert sum(p["expired"] for p in passes) == 1
        assert sum(p["notified"] for p in passes) == 1
        assert await db.calendar_link_connections.count_documents({}) == 0
        assert await db.calendar_link_expiry_notices.count_documents({}) == 0
        notice, = await db.notifications.find({}).to_list(None)
        assert notice["user_id"] == "manager" and notice["event_type"] == "calendar_link.expired"
        assert "add" in notice["summary"].lower() and "only-a-synthetic-token" not in repr(notice)
        assert await db.lessons.count_documents({"id": "untouched"}) == 1
        assert (await links.sweep_expired(db))["notified"] == 0
        configure(monkeypatch, "new", "new")
        assert (await links.create_connection(db, MANAGER, "trainer", LINK))["id"] != cid
    run(scenario)


def test_completed_use_extends_deadline_but_successful_download_alone_does_not(run, calendar_clock):
    async def scenario(db, links):
        await links.prepare_expiry(db)
        kept, fetched_only, replaced_only = [(await links.create_connection(db, TRAINER, None, LINK))["id"] for _ in range(3)]
        calendar_clock[0] += timedelta(days=100)
        for cid in (kept, fetched_only):
            lease = await links.start_fetch(db, TRAINER, cid)
            await links.finish_fetch(db, TRAINER, lease, success=True)
            if cid == kept:
                await links.mark_used(db, TRAINER, lease)
        await links.replace_connection(db, TRAINER, replaced_only, NEW_LINK)
        calendar_clock[0] = datetime(2025, 3, 1, tzinfo=timezone.utc)
        assert (await links.sweep_expired(db))["expired"] == 2
        assert [r["id"] for r in await links.list_connections(db, TRAINER)] == [kept]
        calendar_clock[0] = datetime(2025, 6, 9, tzinfo=timezone.utc)
        assert (await links.sweep_expired(db))["expired"] == 1
    run(scenario)


def test_access_and_a_racing_stale_sweep_cannot_renew_overdue_or_expire_new_use(run, calendar_clock):
    async def scenario(db, links):
        await links.prepare_expiry(db)
        cid = (await links.create_connection(db, TRAINER, None, LINK))["id"]
        lease = await links.start_fetch(db, TRAINER, cid)
        stale = await db.calendar_link_connections.find_one({"id": cid})
        calendar_clock[0] += timedelta(days=200)
        await links.mark_used(db, TRAINER, lease)
        calendar_clock[0] = datetime(2025, 3, 1, tzinfo=timezone.utc)
        assert not await links._expire_one(db, stale, calendar_clock[0])
        assert await db.calendar_link_connections.count_documents({"id": cid}) == 1
        calendar_clock[0] = datetime(2026, 3, 1, tzinfo=timezone.utc)
        with refused("calendar_link_not_found"):
            await links.mark_used(db, TRAINER, lease)
        assert await db.calendar_link_connections.count_documents({"id": cid}) == 0
        assert (await links.sweep_expired(db))["notified"] == 1
    run(scenario)


def test_notice_outage_preserves_only_a_credential_free_obligation(run, calendar_clock, monkeypatch):
    async def scenario(db, links):
        from core import in_app_notices
        await links.prepare_expiry(db)
        await links.create_connection(db, MANAGER, "trainer", LINK)
        calendar_clock[0] = datetime(2025, 3, 1, tzinfo=timezone.utc)
        with monkeypatch.context() as m:
            async def unavailable(*args, **kwargs):
                raise RuntimeError("in-app writer temporarily unavailable")
            m.setattr(in_app_notices, "update_one", unavailable)
            result = await links.sweep_expired(db)
            assert result["expired"] == 1 and result["errors"] == 1 and result["notified"] == 0
            assert await db.calendar_link_connections.count_documents({}) == 0
            owed, = await db.calendar_link_expiry_notices.find({}).to_list(None)
            assert set(owed) == {"_id", "supplier_user_id", "barn_id", "created_at"}
            assert "only-a-synthetic-token" not in repr(owed)
        assert (await links.sweep_expired(db))["notified"] == 1
        assert await db.calendar_link_expiry_notices.count_documents({}) == 0
    run(scenario)


def test_disabled_sweep_leaves_credentials_and_notices_untouched(run, calendar_clock, monkeypatch):
    async def scenario(db, links):
        await links.create_connection(db, MANAGER, "trainer", LINK)
        calendar_clock[0] = datetime(2025, 3, 1, tzinfo=timezone.utc)
        for features in ("calendar_import", "calendar_private_links", ""):
            monkeypatch.setenv("TRAINING_FEATURES", features)
            assert not any((await links.sweep_expired(db)).values())
        assert await db.calendar_link_connections.count_documents({}) == 1
        assert await db.notifications.count_documents({}) == 0
    run(scenario)


@pytest.mark.parametrize("field", ["id", "revision", "barn_id", "trainer_user_id", "supplier_user_id"])
def test_envelope_is_bound_to_each_authority_identifier(run, field):
    async def scenario(db, links):
        cid = (await links.create_connection(db, MANAGER, "trainer", LINK))["id"]
        row = await db.calendar_link_connections.find_one({"id": cid})
        _, keys = links._keys()
        assert links._open(row, keys) == LINK
        with refused("calendar_link_unreadable"):
            links._open({**row, field: "another-value"}, keys)
    run(scenario)


def test_key_rotation_cannot_overwrite_a_replaced_or_disconnected_credential(run, monkeypatch):
    async def scenario(db, links):
        replaced = (await links.create_connection(db, TRAINER, None, LINK))["id"]
        deleted = (await links.create_connection(db, TRAINER, None, LINK))["id"]
        monkeypatch.setenv("CALENDAR_LINK_ACTIVE_KEY_ID", "two")
        cls = type(db.calendar_link_connections)
        update_one = cls.update_one
        async def concurrent_change(coll, query, update, *args, **kwargs):
            if isinstance(update, dict) and set(update.get("$set", {})) == {"envelope"}:
                if query["id"] == replaced:
                    await links.replace_connection(db, TRAINER, replaced, NEW_LINK)
                else:
                    await links.disconnect(db, TRAINER, deleted)
            return await update_one(coll, query, update, *args, **kwargs)
        monkeypatch.setattr(cls, "update_one", concurrent_change)
        result = await links.rotate_envelopes(db)
        assert result["rotated"] == 0 and result["superseded"] == 2
        assert (await links.start_fetch(db, TRAINER, replaced)).url == NEW_LINK
        assert await db.calendar_link_connections.count_documents({"id": deleted}) == 0
    run(scenario)


def test_rotation_prunes_only_the_observed_version_of_a_manager_link_for_a_former_trainer(run, monkeypatch):
    async def scenario(db, links):
        retired = (await links.create_connection(db, MANAGER, TRAINER["id"], LINK))["id"]
        racing = (await links.create_connection(db, MANAGER, TRAINER["id"], LINK))["id"]
        current = (await links.create_connection(db, MANAGER, OTHER["id"], LINK))["id"]
        store = db.calendar_link_connections
        observed = {row["id"]: row for row in await store.find({}).to_list(None)}
        target = {"id": TRAINER["id"]}
        await db.users.update_one(target, {"$set": {"role": "barn_manager"}})
        monkeypatch.setenv("CALENDAR_LINK_ACTIVE_KEY_ID", "two")
        opened, deletions = [], []
        open_envelope = links._open
        delete_one = type(store).delete_one

        def record_open(row, keys):
            opened.append(row["id"])
            return open_envelope(row, keys)

        async def replace_before_delete(coll, query, *args, **kwargs):
            if coll.name == store.name:
                deletions.append(query)
                if query.get("_id") == observed[racing]["_id"]:
                    await db.users.update_one(target, {"$set": {"role": "trainer"}})
                    await links.replace_connection(db, MANAGER, racing, NEW_LINK)
                    await db.users.update_one(target, {"$set": {"role": "barn_manager"}})
            return await delete_one(coll, query, *args, **kwargs)

        monkeypatch.setattr(links, "_open", record_open)
        monkeypatch.setattr(type(store), "delete_one", replace_before_delete)
        result = await links.rotate_envelopes(db)

        assert opened == [current]
        assert sorted(deletions, key=lambda query: query["id"]) == [
            {field: observed[cid][field] for field in ("_id", "id", "revision")} for cid in sorted([retired, racing])
        ]
        assert result["rotated"] == 1 and result["unreadable"] == 0
        assert await store.find_one({"id": retired}) is None
        replacement = await store.find_one({"id": racing})
        rotated = await store.find_one({"id": current})
        assert replacement["_id"] == observed[racing]["_id"] and replacement["revision"] != observed[racing]["revision"]
        assert rotated["revision"] == observed[current]["revision"]
        _, keys = links._keys()
        assert replacement["envelope"]["key_id"] == rotated["envelope"]["key_id"] == "two"
        assert open_envelope(replacement, keys) == NEW_LINK
        assert open_envelope(rotated, keys) == LINK
    run(scenario)


def test_eligible_supplier_can_commit_a_guarded_row(run):
    async def scenario(db, links):
        cid = (await links.create_connection(db, MANAGER, "trainer", LINK))["id"]
        lease = await links.start_fetch(db, MANAGER, cid)
        with pytest.raises(RuntimeError, match="transaction"):
            await links.guard_write(db, MANAGER, cid, lease.revision, session=None)
        # Real role/membership locks must not leak the importing relationship into ordinary user profiles.
        await db.users.update_one({"id": "trainer"}, {"$set": {"barn_id": "second_home"}})
        await db.account_memberships.insert_one({"id": "member", "user_id": "trainer", "barn_id": BARN,
            "account_type": "facility", "membership_status": "active", "role": "trainer", "source": "invite"})
        people_before = await db.users.find({}).sort("_id", 1).to_list(None)
        memberships_before = await db.account_memberships.find({}).sort("_id", 1).to_list(None)
        await db.create_collection("test_rows")
        async def write(session):
            await links.guard_write(db, MANAGER, cid, lease.revision, session=session)
            await db.test_rows.insert_one({"imported": True}, session=session)
        async with await db.client.start_session() as session:
            await session.with_transaction(write)
        assert await db.test_rows.count_documents({"imported": True}) == 1
        assert await db.users.find({}).sort("_id", 1).to_list(None) == people_before
        assert await db.account_memberships.find({}).sort("_id", 1).to_list(None) == memberships_before
    run(scenario)
