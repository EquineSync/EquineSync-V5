"""One synthetic trainer consent and its local cutoff. The provider boundary is simulated."""
import base64
import hashlib
import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from core import google_calendar_sync as sync
from tests.test_calendar_import import BARN, db, h  # noqa: F401

PATH = "/api/calendar-sync/google"


@pytest.fixture
def pilot(db, monkeypatch):
    monkeypatch.setattr(sync, "STAGING_DATABASE", db.name)
    for key, value in {
        "TRAINING_FEATURES": "google_calendar_sync",
        "RENDER_SERVICE_ID": sync.STAGING_SERVICE, "RENDER_EXTERNAL_HOSTNAME": sync.STAGING_HOST,
        "DB_NAME": db.name, "GOOGLE_CALENDAR_SYNC_CLIENT_ID": "synthetic-id",
        "GOOGLE_CALENDAR_SYNC_CLIENT_SECRET": "synthetic-secret",
        "GOOGLE_CALENDAR_SYNC_ACTIVE_KEY_ID": "a",
        "GOOGLE_CALENDAR_SYNC_KEYRING_JSON": json.dumps({"a": base64.b64encode(b"g" * 32).decode()}),
        "GOOGLE_CALENDAR_SYNC_PILOT_JSON": json.dumps([{"barn_id": BARN, "user_id": uid}
                                                        for uid in ("trainer_cal", "trainer_two")]),
    }.items():
        monkeypatch.setenv(key, value)
    return db


def begin(client):
    r = client.post(PATH + "/connect/start", json={}, headers=h())
    assert r.status_code == 200, r.text
    url = urlsplit(r.json()["authorize_url"])
    assert url.hostname == "accounts.google.com"
    q = parse_qs(url.query)
    assert q["scope"] == [sync.SCOPE] and q["redirect_uri"] == [sync.CALLBACK]
    assert q["code_challenge_method"] == ["S256"]
    return q


def complete(client, q, uid="trainer_cal"):
    return client.post(PATH + "/connect/complete", headers=h(uid),
                       json={"state": q["state"][0], "code": "synthetic-return"})


def remove(client, cid):
    return client.delete(PATH + "/connection", headers={**h(), "If-Match": cid})


def assert_cleanup_reserved(client, database, cid):
    assert client.get(PATH + "/connection", headers=h()).json()["connection"] == {"id": cid, "status": "cleanup_unconfirmed"}
    assert remove(client, cid).json() == {"disconnected": True, "revocation_confirmed": False}
    assert client.post(PATH + "/connect/start", headers=h()).status_code == 409
    row = database[sync.COLLECTION].find_one({"id": cid})
    assert row["status"] == "cleanup_unconfirmed"
    assert not {"grant", "calendar_id", "verifier", "state_hash"}.intersection(row)


def test_off_and_wrong_environment_never_start(client, pilot, monkeypatch):
    for name, value in [("RENDER_SERVICE_ID", "other"), ("RENDER_EXTERNAL_HOSTNAME", "other"),
                        ("DB_NAME", "production"), ("TRAINING_FEATURES", ""), ("GOOGLE_CALENDAR_SYNC_PILOT_JSON", "[]")]:
        with monkeypatch.context() as patch:
            patch.setenv(name, value)
            assert client.get(PATH + "/connection", headers=h()).json() == {"available": False, "connection": None}
            assert client.post(PATH + "/connect/start", headers=h()).status_code == 404
    assert client.post(PATH + "/connect/start", headers=h("manager_cal")).status_code != 200


@pytest.mark.parametrize("revoke_status", [200, 503, "missing_key"])
def test_consent_creates_only_one_secondary_then_disconnects_locally_first(client, pilot, monkeypatch, revoke_status):
    q = begin(client)
    assert client.post(PATH + "/connect/start", headers=h()).status_code == 409
    record = pilot[sync.COLLECTION].find_one()
    assert q["state"][0] not in str(record)
    assert complete(client, q, "trainer_two").status_code == 409
    calls = []

    def provider(req):
        calls.append(req.url.path)
        if req.url.path == "/token":
            form = parse_qs(req.content.decode())
            assert form["code"] == ["synthetic-return"] and form["redirect_uri"] == [sync.CALLBACK]
            challenge = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"][0].encode()).digest()).decode().rstrip("=")
            assert q["code_challenge"] == [challenge]
            return httpx.Response(200, json={"scope": sync.SCOPE, "access_token": "access-example",
                                             "refresh_token": "refresh-example", "token_type": "Bearer"})
        if req.url.path == "/calendar/v3/calendars":
            assert json.loads(req.content) == {"summary": "EquineSync"}
            return httpx.Response(200, json={"id": "example@group.calendar.google.com"})
        assert req.url.path == "/revoke"
        row = pilot[sync.COLLECTION].find_one()
        assert row["status"] == "disconnecting" and "grant" not in row and "calendar_id" not in row
        return httpx.Response(revoke_status)

    monkeypatch.setattr(sync, "_transport", httpx.MockTransport(provider))
    done = complete(client, q)
    assert done.status_code == 200, done.text
    cid = done.json()["connection"]["id"]
    assert done.json() == {"connection": {"id": cid, "status": "connected"}}
    assert complete(client, q).status_code == 409
    assert remove(client, "different-connection").status_code == 409
    row = pilot[sync.COLLECTION].find_one()
    assert "refresh-example" not in str(row) and "access-example" not in str(row)
    if revoke_status == "missing_key":
        # A valid replacement ring still admits a fresh consent, but cannot open the old grant.
        monkeypatch.setenv("GOOGLE_CALENDAR_SYNC_ACTIVE_KEY_ID", "b")
        monkeypatch.setenv("GOOGLE_CALENDAR_SYNC_KEYRING_JSON", json.dumps({"b": base64.b64encode(b"b" * 32).decode()}))
    assert remove(client, cid).json() == {"disconnected": True, "revocation_confirmed": revoke_status == 200}
    assert remove(client, cid).json() == {"disconnected": True, "revocation_confirmed": revoke_status == 200}
    if revoke_status == 200:
        assert client.get(PATH + "/connection", headers=h()).json()["connection"] is None
    else:
        assert_cleanup_reserved(client, pilot, cid)
    assert calls == ["/token", "/calendar/v3/calendars"] + ([] if revoke_status == "missing_key" else ["/revoke"])


def test_cancelling_consent_fences_its_old_return(client, pilot):
    q = begin(client)
    pending = client.get(PATH + "/connection", headers=h()).json()["connection"]
    assert remove(client, pending["id"]).json()["disconnected"]
    next_q = begin(client)
    assert next_q["state"] != q["state"]
    assert complete(client, q).status_code == 409
    assert remove(client, pending["id"]).status_code == 409


@pytest.mark.parametrize("revoke_status", [200, 503])
def test_provider_timeout_after_insert_does_not_repeat_or_expose_stored_grant(client, pilot, monkeypatch, revoke_status):
    paths = []

    def provider(req):
        paths.append(req.url.path)
        if req.url.path == "/token":
            return httpx.Response(200, json={"scope": sync.SCOPE, "token_type": "Bearer",
                                             "refresh_token": "fixture-refresh", "access_token": "fixture-access"})
        if req.url.path == "/calendar/v3/calendars":
            raise httpx.ReadTimeout("simulated lost response")
        return httpx.Response(revoke_status)

    monkeypatch.setattr(sync, "_transport", httpx.MockTransport(provider))
    q = begin(client)
    assert complete(client, q).status_code == 502
    assert complete(client, q).status_code == 409
    assert client.post(PATH + "/connect/start", headers=h()).status_code == 409
    conn = client.get(PATH + "/connection", headers=h()).json()["connection"]
    if revoke_status == 503:
        assert_cleanup_reserved(client, pilot, conn["id"])
    else:
        assert conn["status"] == "needs_disconnect"
        monkeypatch.setenv("TRAINING_FEATURES", "")
        assert client.get(PATH + "/connection", headers=h()).json() == {"available": False, "connection": conn}
        assert remove(client, conn["id"]).json() == {"disconnected": True, "revocation_confirmed": True}
    assert paths == ["/token", "/calendar/v3/calendars", "/revoke"]


def test_expired_state_cannot_be_used_for_fresh_consent(client, pilot, monkeypatch):
    from datetime import timedelta
    q = begin(client)
    now = sync._now()
    monkeypatch.setattr(sync, "_now", lambda: now + timedelta(minutes=11))
    assert complete(client, q).status_code == 409
    assert begin(client)["state"] != q["state"]


@pytest.mark.parametrize("during", ["/token", "/calendar/v3/calendars"])
def test_disconnect_while_provider_in_flight_never_attaches_late_result(client, pilot, monkeypatch, during):
    import asyncio
    import threading
    from concurrent.futures import ThreadPoolExecutor

    reached, release = threading.Event(), threading.Event()
    calls = []

    async def provider(req):
        calls.append(req.url.path)
        if req.url.path == during:
            reached.set()
            assert await asyncio.to_thread(release.wait, 5)
        if req.url.path == "/token":
            return httpx.Response(200, json={"scope": sync.SCOPE, "token_type": "Bearer",
                                             "refresh_token": "fixture-refresh", "access_token": "fixture-access"})
        if req.url.path == "/calendar/v3/calendars":
            return httpx.Response(200, json={"id": "synthetic-calendar"})
        return httpx.Response(200)

    monkeypatch.setattr(sync, "_transport", httpx.MockTransport(provider))
    q = begin(client)
    cid = client.get(PATH + "/connection", headers=h()).json()["connection"]["id"]
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(complete, client, q)
        try:
            assert reached.wait(5)
            assert complete(client, q).status_code == 409
            assert remove(client, cid).json()["disconnected"]
            if during == "/token":
                # The provider response is still in flight after the owner records a bounded unconfirmed cutoff.
                from datetime import timedelta
                later = sync._now() + timedelta(seconds=61)
                monkeypatch.setattr(sync, "_now", lambda: later)
                assert remove(client, cid).json() == {"disconnected": True, "revocation_confirmed": False}
                late = client.get(PATH + "/connection", headers=h()).json()["connection"]
                assert late == {"id": cid, "status": "cleanup_unconfirmed"}
                assert client.post(PATH + "/connect/start", headers=h()).status_code == 409
        finally:
            release.set()
        assert pending.result(timeout=5).status_code == 409
    assert client.get(PATH + "/connection", headers=h()).json()["connection"] is None
    assert calls.count("/revoke") == 1
    assert calls.count("/calendar/v3/calendars") == (during == "/calendar/v3/calendars")
    assert begin(client)["state"] != q["state"]


@pytest.mark.parametrize("revoke_status", [200, 503])
def test_a_more_powerful_grant_cannot_create_a_calendar(client, pilot, monkeypatch, revoke_status):
    paths = []

    def provider(req):
        paths.append(req.url.path)
        if req.url.path == "/revoke":
            assert "grant" not in pilot[sync.COLLECTION].find_one()
            return httpx.Response(revoke_status)
        return httpx.Response(200, json={"scope": sync.SCOPE + " unrelated", "access_token": "fixture-access",
                                         "refresh_token": "fixture-refresh", "token_type": "Bearer"})

    monkeypatch.setattr(sync, "_transport", httpx.MockTransport(provider))
    q = begin(client)
    cid = client.get(PATH + "/connection", headers=h()).json()["connection"]["id"]
    result = complete(client, q)
    assert result.status_code == 502
    if revoke_status == 503:
        assert result.json()["detail"]["code"] == "calendar_revocation_unconfirmed"
        assert_cleanup_reserved(client, pilot, cid)
    else:
        assert client.get(PATH + "/connection", headers=h()).json()["connection"] is None
    assert paths == ["/token", "/revoke"]
    assert "grant" not in pilot[sync.COLLECTION].find_one()


def test_return_request_and_provider_span_are_excluded_from_backend_monitoring():
    from core import monitoring
    event = {"request": {"url": "https://example.test" + PATH + "/connect/complete",
                         "data": {"code": "synthetic-return", "state": "synthetic-state"}},
             "spans": [{"description": "POST provider"}]}
    assert monitoring._before_send(event, {}) is None
    assert monitoring._before_send_transaction(event, {}) is None


@pytest.mark.parametrize("change_at", ["/token", "/calendar/v3/calendars"])
def test_authority_loss_discards_token_before_or_after_creation(client, pilot, monkeypatch, change_at):
    paths = []

    def provider(req):
        paths.append(req.url.path)
        if req.url.path == change_at:
            pilot.users.update_one({"id": "trainer_cal"}, {"$set": {"role": "groom"}})
        if req.url.path == "/token":
            return httpx.Response(200, json={"scope": sync.SCOPE, "access_token": "access-example",
                                             "refresh_token": "refresh-example", "token_type": "Bearer"})
        if req.url.path == "/calendar/v3/calendars":
            return httpx.Response(200, json={"id": "fixture-calendar"})
        assert "grant" not in pilot[sync.COLLECTION].find_one()
        return httpx.Response(200)

    monkeypatch.setattr(sync, "_transport", httpx.MockTransport(provider))
    assert complete(client, begin(client)).status_code == 403
    assert paths[-1] == "/revoke"
    assert paths.count("/calendar/v3/calendars") == (change_at == "/calendar/v3/calendars")
    row = pilot[sync.COLLECTION].find_one()
    assert row["status"] == "disconnected" and "grant" not in row and "calendar_id" not in row


def test_only_original_principal_in_barn_can_remove_after_training_access_ends(client, pilot, monkeypatch):
    calls = []

    def provider(req):
        calls.append(req.url.path)
        if req.url.path == "/token":
            return httpx.Response(200, json={"scope": sync.SCOPE, "access_token": "access-example",
                                             "refresh_token": "refresh-example", "token_type": "Bearer"})
        return httpx.Response(200, json={"id": "fixture-calendar"})

    monkeypatch.setattr(sync, "_transport", httpx.MockTransport(provider))
    conn = complete(client, begin(client)).json()["connection"]
    pilot.users.update_one({"id": "trainer_cal"}, {"$set": {"role": "groom"}})
    monkeypatch.setenv("GOOGLE_CALENDAR_SYNC_PILOT_JSON", "[]")
    assert client.get(PATH + "/connection", headers=h()).json() == {"available": False, "connection": conn}
    assert client.get(PATH + "/connection", headers=h("manager_cal")).json()["connection"] is None
    assert client.delete(PATH + "/connection", headers={**h("manager_cal"), "If-Match": conn["id"]}).status_code == 409
    assert client.post(PATH + "/connect/start", headers=h()).status_code in {403, 404}
    assert remove(client, conn["id"]).json() == {"disconnected": True, "revocation_confirmed": True}
    assert calls == ["/token", "/calendar/v3/calendars", "/revoke"]


@pytest.mark.parametrize("db_outcome", ["write_failed", "acknowledgement_lost", "readback_unavailable"])
def test_initial_grant_persistence_is_reconciled_or_revoked(client, pilot, monkeypatch, db_outcome):
    from core.db import db as app_db
    from pymongo.errors import AutoReconnect

    paths = []
    cls = type(app_db[sync.COLLECTION])
    update_one, find_one = cls.update_one, cls.find_one

    async def write(collection, query, change, *args, **kwargs):
        if collection.name == sync.COLLECTION and list(change.get("$set", {})) == ["grant"]:
            if db_outcome != "write_failed":
                await update_one(collection, query, change, *args, **kwargs)
            raise AutoReconnect("synthetic grant storage interruption")
        return await update_one(collection, query, change, *args, **kwargs)

    async def readback(collection, query, *args, **kwargs):
        if collection.name == sync.COLLECTION and "grant" in query and db_outcome == "readback_unavailable":
            raise AutoReconnect("synthetic receipt unavailable")
        return await find_one(collection, query, *args, **kwargs)

    def provider(req):
        paths.append(req.url.path)
        if req.url.path == "/token":
            return httpx.Response(200, json={"scope": sync.SCOPE, "access_token": "access-example",
                                             "refresh_token": "refresh-example", "token_type": "Bearer"})
        return httpx.Response(200, json={"id": "fixture-calendar"})

    monkeypatch.setattr(cls, "update_one", write)
    monkeypatch.setattr(cls, "find_one", readback)
    monkeypatch.setattr(sync, "_transport", httpx.MockTransport(provider))
    r = complete(client, begin(client))
    row = pilot[sync.COLLECTION].find_one()
    if db_outcome == "acknowledgement_lost":
        assert r.status_code == 200
        assert row["status"] == "connected"
        assert paths == ["/token", "/calendar/v3/calendars"]
    else:
        assert r.status_code == 503
        assert paths == ["/token", "/revoke"]
        assert "grant" not in row and row["status"] == "disconnected"


def test_sustained_database_outage_after_exchange_disposes_token_before_cleanup_write(client, pilot, monkeypatch):
    from core.db import db as app_db
    from pymongo.errors import AutoReconnect

    paths = []
    outage = False
    cls = type(app_db[sync.COLLECTION])
    current_people = sync.current_people

    async def people(*args, **kwargs):
        if outage:
            raise AutoReconnect("synthetic authority-read outage")
        return await current_people(*args, **kwargs)

    def fail_during_outage(operation):
        async def wrapped(collection, *args, **kwargs):
            if outage and collection.name == sync.COLLECTION:
                raise AutoReconnect("synthetic cleanup-write outage")
            return await operation(collection, *args, **kwargs)
        return wrapped

    def provider(req):
        nonlocal outage
        paths.append(req.url.path)
        if req.url.path == "/token":
            outage = True
            return httpx.Response(200, json={"scope": sync.SCOPE, "access_token": "access-example",
                                             "refresh_token": "refresh-example", "token_type": "Bearer"})
        assert parse_qs(req.content.decode())["token"] == ["refresh-example"]
        return httpx.Response(200)

    monkeypatch.setattr(sync, "current_people", people)
    for method in ("update_one", "find_one_and_update"):
        monkeypatch.setattr(cls, method, fail_during_outage(getattr(cls, method)))
    monkeypatch.setattr(sync, "_transport", httpx.MockTransport(provider))
    assert complete(client, begin(client)).status_code == 503
    assert paths == ["/token", "/revoke"]
    row = pilot[sync.COLLECTION].find_one()
    assert row["status"] == "exchanging" and "grant" not in row
    outage = False
    assert client.post(PATH + "/connect/start", headers=h()).status_code == 409


def test_consent_requires_eligible_home_trainer_even_with_current_guest_trainer_membership(client, pilot, monkeypatch):
    away = "barn_away"
    pilot.barns.insert_one({"id": away, "name": "Away", "status": "active", "timezone": "UTC"})
    pilot.account_memberships.insert_one({"id": "m_away", "user_id": "trainer_cal", "barn_id": away,
        "account_id": away, "account_type": "facility", "membership_status": "active", "source": "invite", "role": "trainer"})
    monkeypatch.setenv("GOOGLE_CALENDAR_SYNC_PILOT_JSON", json.dumps(
        [{"barn_id": b, "user_id": "trainer_cal"} for b in [BARN, away]]))
    guest = {**h(), "X-Active-Barn": away}
    assert client.get(PATH + "/connection", headers=guest).json() == {"available": False, "connection": None}
    assert client.post(PATH + "/connect/start", headers=guest).status_code == 403
    assert pilot[sync.COLLECTION].count_documents({}) == 0
    assert begin(client)["state"]


@pytest.mark.parametrize("outcome", ["lost_response", "unreadable", "no_token", "invalid_grant"])
def test_exchange_without_a_token_retains_uncertainty_except_definitive_rejection(client, pilot, monkeypatch, outcome):
    calls = []

    def provider(req):
        calls.append(req.url.path)
        if outcome == "lost_response":
            raise httpx.ReadTimeout("simulated lost token response")
        if outcome == "unreadable":
            return httpx.Response(200, content=b"invalid")
        if outcome == "no_token":
            return httpx.Response(200, json={"token_type": "Bearer"})
        return httpx.Response(400, json={"error": "invalid_grant"})

    monkeypatch.setattr(sync, "_transport", httpx.MockTransport(provider))
    q = begin(client)
    cid = client.get(PATH + "/connection", headers=h()).json()["connection"]["id"]
    result = complete(client, q)
    assert result.status_code == 502
    if outcome == "invalid_grant":
        assert client.get(PATH + "/connection", headers=h()).json()["connection"] is None
        assert begin(client)["state"] != q["state"]
    else:
        assert result.json()["detail"]["code"] == "calendar_grant_unconfirmed"
        assert client.get(PATH + "/connection", headers=h()).json()["connection"] == {"id": cid, "status": "cleanup_unconfirmed"}
        assert remove(client, cid).json() == {"disconnected": True, "revocation_confirmed": False}
        assert client.post(PATH + "/connect/start", headers=h()).status_code == 409
    assert calls == ["/token"]
