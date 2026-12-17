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


def remove(client, cid, *, acknowledge=None):
    headers = {**h(), "If-Match": cid}
    if acknowledge is not None:
        headers["X-Calendar-Acknowledgement"] = acknowledge
    return client.delete(PATH + "/connection", headers=headers)


def assert_cleanup_reserved(client, database, cid, *, calendar_may_exist=False):
    expected = {"id": cid, "status": "cleanup_unconfirmed"}
    if calendar_may_exist:
        expected["calendar_may_exist"] = True
    assert client.get(PATH + "/connection", headers=h()).json()["connection"] == expected
    assert remove(client, cid).json() == {"disconnected": True, "revocation_confirmed": False}
    assert client.post(PATH + "/connect/start", headers=h()).status_code == 409
    row = database[sync.COLLECTION].find_one({"id": cid})
    assert row["status"] == "cleanup_unconfirmed"
    assert not {"grant", "calendar_id", "verifier", "state_hash"}.intersection(row)


def test_with_free_periods_on_a_read_only_workspace_is_not_offered_a_connection(client, pilot, monkeypatch):
    """Free period slice 1b (FINANCE_FEATURES=free_period): the status asks its read-only check after the gate, so it
    reuses the gate's answer for the request. A workspace read-only after its free period is not offered a connection,
    one in force is, and the payment gate is read once either way (the fourth review on #2036)."""
    from core import paywall_gate
    monkeypatch.setenv("FINANCE_FEATURES", "free_period")
    asked = []
    for answer, offered in ((None, True), (paywall_gate.FREE_PERIOD_READ_ONLY, False)):
        async def refusal(_db, user, answer=answer):
            asked.append(user["id"])
            return answer
        monkeypatch.setattr(paywall_gate, "refusal", refusal)
        asked.clear()
        view = client.get(PATH + "/connection", headers=h()).json()
        assert (view["available"], asked) == (offered, ["trainer_cal"]), (answer, view, asked)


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
    cancelled = {"disconnected": True, "revocation_confirmed": False, "cancelled_before_exchange": True}
    assert remove(client, pending["id"]).json() == cancelled
    assert remove(client, pending["id"]).json() == cancelled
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
        assert_cleanup_reserved(client, pilot, conn["id"], calendar_may_exist=True)
    else:
        assert conn["status"] == "needs_disconnect"
        monkeypatch.setenv("TRAINING_FEATURES", "")
        assert client.get(PATH + "/connection", headers=h()).json() == {"available": False, "connection": conn}
        assert remove(client, conn["id"], acknowledge=conn["acknowledgement_id"]).json() == {"disconnected": True, "revocation_confirmed": True}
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
            if during == "/calendar/v3/calendars":
                assert remove(client, cid).json()["disconnected"]
                assert client.get(PATH + "/connection", headers=h()).json()["connection"]["status"] == "awaiting_calendar"
                assert client.post(PATH + "/connect/start", headers=h()).status_code == 409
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
    if during == "/calendar/v3/calendars":
        receipt = client.get(PATH + "/connection", headers=h()).json()["connection"]
        assert receipt["calendar_may_exist"] and receipt["status"] == "needs_disconnect"
        assert pilot[sync.COLLECTION].find_one({"id": cid})["retained_calendar_id"] == "synthetic-calendar"
        assert "synthetic-calendar" not in str(receipt)
        # A delayed duplicate of the original button press cannot acknowledge a result the user hasn't read.
        assert remove(client, cid).json()["disconnected"]
        assert client.post(PATH + "/connect/start", headers=h()).status_code == 409
        assert remove(client, cid, acknowledge="another-receipt").status_code == 409
        assert client.get(PATH + "/connection", headers=h()).json()["connection"] == receipt
        assert remove(client, cid, acknowledge=receipt["acknowledgement_id"]).json()["disconnected"]
        assert remove(client, cid, acknowledge=receipt["acknowledgement_id"]).json()["disconnected"]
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
    assert row["status"] == ("needs_disconnect" if change_at == "/calendar/v3/calendars" else "disconnected")
    assert "grant" not in row and "calendar_id" not in row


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


@pytest.mark.parametrize("revoke_status", [200, 503])
def test_disconnect_retires_persisted_exchange_after_callback_stops(client, pilot, monkeypatch, revoke_status):
    begin(client)
    records = pilot[sync.COLLECTION]
    row = records.find_one()
    token = "interrupted-synthetic-refresh"
    # Exact saved state between durable refresh storage and admission of the calendar-creation step.
    records.update_one({"_id": row["_id"]}, {"$set": {"status": "exchanging",
        "grant": sync._seal(sync._settings(), row, "grant", token)},
        "$unset": {"verifier": "", "state_hash": "", "expires": ""}})
    calls = []

    def provider(req):
        calls.append(req.url.path)
        assert parse_qs(req.content.decode()) == {"token": [token]}
        cutoff = records.find_one({"id": row["id"]})
        assert cutoff["status"] == "disconnecting" and "grant" not in cutoff
        return httpx.Response(revoke_status)

    monkeypatch.setattr(sync, "_transport", httpx.MockTransport(provider))
    receipt = {"disconnected": True, "revocation_confirmed": revoke_status == 200}
    assert remove(client, row["id"]).json() == receipt
    assert remove(client, row["id"]).json() == receipt
    assert calls == ["/revoke"]
    if revoke_status == 503:
        assert_cleanup_reserved(client, pilot, row["id"])
    else:
        assert client.get(PATH + "/connection", headers=h()).json()["connection"] is None


@pytest.mark.parametrize("lost_ack", [False, True])
def test_disconnect_claims_stored_exchange_while_callback_is_waiting_for_write_ack(client, pilot, monkeypatch, lost_ack):
    import asyncio
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from core.db import db as app_db
    from pymongo.errors import AutoReconnect

    stored, resume = threading.Event(), threading.Event()
    revoking, release_revoke = threading.Event(), threading.Event()
    cls = type(app_db[sync.COLLECTION])
    original = cls.update_one
    calls = []

    async def store(collection, key, delta, *args, **kwargs):
        result = await original(collection, key, delta, *args, **kwargs)
        if collection.name == sync.COLLECTION and "grant" in delta.get("$set", {}):
            stored.set()
            assert await asyncio.to_thread(resume.wait, 8)
            if lost_ack:
                raise AutoReconnect("synthetic lost grant-write acknowledgement")
        return result

    async def provider(req):
        calls.append(req.url.path)
        if req.url.path == "/token":
            return httpx.Response(200, json={"scope": sync.SCOPE, "token_type": "Bearer",
                "refresh_token": "fixture-refresh", "access_token": "fixture-access"})
        assert req.url.path == "/revoke"
        revoking.set()
        assert await asyncio.to_thread(release_revoke.wait, 8)
        return httpx.Response(200)

    monkeypatch.setattr(cls, "update_one", store)
    monkeypatch.setattr(sync, "_transport", httpx.MockTransport(provider))
    q = begin(client)
    cid = client.get(PATH + "/connection", headers=h()).json()["connection"]["id"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        callback = pool.submit(complete, client, q)
        try:
            assert stored.wait(5)
            removal = pool.submit(remove, client, cid)
            assert revoking.wait(5)
            assert client.post(PATH + "/connect/start", headers=h()).status_code == 409
            release_revoke.set()
            assert removal.result(timeout=5).json() == {"disconnected": True, "revocation_confirmed": True}
            new_attempt = begin(client)
        finally:
            release_revoke.set()
            resume.set()
        assert callback.result(timeout=5).status_code in (409, 503)
    assert new_attempt["state"] != q["state"]
    assert client.get(PATH + "/connection", headers=h()).json()["connection"]["status"] == "pending"
    assert calls == ["/token", "/revoke"]


def test_read_only_facility_allows_only_owner_calendar_disconnect(client, pilot, monkeypatch):
    from core.tenancy import READ_ONLY_DETAIL
    calls = []

    def provider(req):
        calls.append(req.url.path)
        if req.url.path == "/token":
            return httpx.Response(200, json={"scope": sync.SCOPE, "token_type": "Bearer",
                "refresh_token": "fixture-refresh", "access_token": "fixture-access"})
        return httpx.Response(200, json={"id": "synthetic-calendar"})

    monkeypatch.setattr(sync, "_transport", httpx.MockTransport(provider))
    q = begin(client)
    conn = complete(client, q).json()["connection"]
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    pilot.barns.update_one({"id": BARN}, {"$set": {"dunning_read_only": True}})
    assert client.get(PATH + "/connection", headers=h()).json()["connection"] == conn
    for response in [client.post(PATH + "/connect/start", headers=h()), complete(client, q)]:
        assert response.status_code == 403 and response.json()["detail"] == READ_ONLY_DETAIL
    assert client.delete(PATH + "/connection", headers={"If-Match": conn["id"]}).status_code == 401
    assert client.delete(PATH + "/connection", headers={**h("trainer_two"), "If-Match": conn["id"]}).status_code == 409
    assert remove(client, "another-generation").status_code == 409
    assert remove(client, conn["id"]).json() == {"disconnected": True, "revocation_confirmed": True}
    assert client.get(PATH + "/connection", headers=h()).json()["connection"] is None
    assert calls == ["/token", "/calendar/v3/calendars", "/revoke"]


def pilot_provider(monkeypatch, *, on_request=None):
    calls = []

    def provider(req):
        path = req.url.path
        calls.append(path)
        if on_request:
            result = on_request(path)
            if result is not None:
                return result
        if path == "/token":
            return httpx.Response(200, json={"scope": sync.SCOPE, "access_token": "fixture-access",
                                             "refresh_token": "fixture-refresh", "token_type": "Bearer"})
        if path == "/calendar/v3/calendars":
            return httpx.Response(200, json={"id": "synthetic-calendar"})
        assert path == "/revoke" and parse_qs(req.content.decode())["token"] == ["fixture-refresh"]
        return httpx.Response(200)
    monkeypatch.setattr(sync, "_transport", httpx.MockTransport(provider))
    return calls


@pytest.mark.parametrize("cutoff_committed", [False, True])
def test_recover_lost_disconnect_write_without_exposing_token_or_reconnecting(client, pilot, monkeypatch, cutoff_committed):
    from core.db import db as app_db
    from pymongo.errors import AutoReconnect
    calls = pilot_provider(monkeypatch)
    conn = complete(client, begin(client)).json()["connection"]
    cls = type(app_db[sync.COLLECTION])
    write = cls.update_one

    async def interrupted(collection, where, change, *args, **kw):
        if collection.name == sync.COLLECTION and "grant" in change.get("$unset", {}):
            if cutoff_committed:
                await write(collection, where, change, *args, **kw)
            raise AutoReconnect("synthetic interrupted cutoff")
        return await write(collection, where, change, *args, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(cls, "update_one", interrupted)
        response = remove(client, conn["id"])
    assert response.status_code in (200, 503)
    row = pilot[sync.COLLECTION].find_one({"id": conn["id"]})
    if cutoff_committed:
        assert "grant" not in row and "calendar_id" not in row
    if response.status_code == 503:
        assert client.post(PATH + "/connect/start", headers=h()).status_code == 409
    assert remove(client, conn["id"]).json() == {"disconnected": True, "revocation_confirmed": True}
    assert calls.count("/revoke") == 1
    assert "revoke_envelope" not in pilot[sync.COLLECTION].find_one()


def test_explicit_same_generation_retry_after_failed_revoke(client, pilot, monkeypatch):
    from datetime import timedelta
    outcomes = iter([503, 200])
    calls = pilot_provider(monkeypatch, on_request=lambda path: httpx.Response(next(outcomes)) if path == "/revoke" else None)
    conn = complete(client, begin(client)).json()["connection"]
    assert remove(client, conn["id"]).json()["revocation_confirmed"] is False
    row = pilot[sync.COLLECTION].find_one({"id": conn["id"]})
    assert "grant" not in row and row["revoke_envelope"] and "fixture-refresh" not in str(row)
    assert client.post(PATH + "/connect/start", headers=h()).status_code == 409
    later = sync._now() + timedelta(seconds=61)
    monkeypatch.setattr(sync, "_now", lambda: later)
    assert client.get(PATH + "/connection", headers=h()).json()["connection"]["can_retry_disconnect"]
    assert remove(client, conn["id"]).json()["revocation_confirmed"] is True
    assert calls.count("/revoke") == 2
    assert "revoke_envelope" not in pilot[sync.COLLECTION].find_one()


@pytest.mark.parametrize("facility", [{"status": "disabled"}, {"dunning_restricted": True}])
def test_account_owner_can_remove_after_facility_block(client, pilot, monkeypatch, facility):
    calls = pilot_provider(monkeypatch)
    conn = complete(client, begin(client)).json()["connection"]
    pilot.barns.update_one({"id": BARN}, {"$set": facility})
    assert client.get(PATH + "/connection", headers=h()).json() == {"available": False, "connection": conn}
    assert client.post(PATH + "/connect/start", headers=h()).status_code == 403
    pilot.users.update_one({"id": "trainer_cal"}, {"$set": {"role": "groom"}})
    assert client.get(PATH + "/connection", headers=h()).json()["connection"] == conn
    assert client.delete(PATH + "/connection", headers={**h("trainer_two"), "If-Match": conn["id"]}).status_code == 409
    assert remove(client, conn["id"]).json()["revocation_confirmed"]
    assert calls[-1] == "/revoke"


@pytest.mark.parametrize("stage", ["/token", "/calendar/v3/calendars"])
def test_setup_rechecks_facility_after_provider_round_trip(client, pilot, monkeypatch, stage):
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    def restrict(path):
        if path == stage:
            pilot.barns.update_one({"id": BARN}, {"$set": {"dunning_read_only": True}})
    calls = pilot_provider(monkeypatch, on_request=restrict)
    assert complete(client, begin(client)).status_code == 403
    assert calls.count("/calendar/v3/calendars") == (stage == "/calendar/v3/calendars")
    assert calls[-1] == "/revoke"


def test_provider_insert_with_failed_connected_write_keeps_user_acknowledgment(client, pilot, monkeypatch):
    from core.db import db as app_db
    from pymongo.errors import AutoReconnect
    cls = type(app_db[sync.COLLECTION])
    write = cls.update_one
    async def fail_save(collection, where, delta, *args, **kwargs):
        if collection.name == sync.COLLECTION and delta.get("$set", {}).get("status") == "connected":
            raise AutoReconnect("synthetic failed activation")
        return await write(collection, where, delta, *args, **kwargs)
    monkeypatch.setattr(cls, "update_one", fail_save)
    calls = pilot_provider(monkeypatch)
    assert complete(client, begin(client)).status_code != 200
    row = client.get(PATH + "/connection", headers=h()).json()["connection"]
    assert row["status"] == "needs_disconnect" and row["calendar_may_exist"]
    assert client.post(PATH + "/connect/start", headers=h()).status_code == 409
    assert remove(client, row["id"], acknowledge=row["acknowledgement_id"]).json()["disconnected"]
    assert calls == ["/token", "/calendar/v3/calendars", "/revoke"]


def test_withdrawal_before_provider_dispatch_prevents_insert(client, pilot, monkeypatch):
    import asyncio
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from core.db import db as app_db

    admitted, resume = threading.Event(), threading.Event()
    calls = pilot_provider(monkeypatch)
    cls = type(app_db[sync.COLLECTION])
    write = cls.update_one
    async def pause_before_dispatch(collection, where, delta, *args, **kwargs):
        result = await write(collection, where, delta, *args, **kwargs)
        if collection.name == sync.COLLECTION and delta.get("$set", {}).get("status") == "creating":
            admitted.set()
            assert await asyncio.to_thread(resume.wait, 8)
        return result
    monkeypatch.setattr(cls, "update_one", pause_before_dispatch)
    q = begin(client)
    cid = client.get(PATH + "/connection", headers=h()).json()["connection"]["id"]
    with ThreadPoolExecutor(max_workers=1) as pool:
        callback = pool.submit(complete, client, q)
        try:
            assert admitted.wait(5)
            assert remove(client, cid).json()["revocation_confirmed"]
        finally:
            resume.set()
        assert callback.result(timeout=5).status_code == 409
    assert calls == ["/token", "/revoke"]


def test_recover_committed_revoke_claim_after_ack_and_readback_are_lost(client, pilot, monkeypatch):
    from datetime import timedelta
    from core.db import db as app_db
    from pymongo.errors import AutoReconnect
    calls = pilot_provider(monkeypatch)
    cid = complete(client, begin(client)).json()["connection"]["id"]
    cls = type(app_db[sync.COLLECTION])
    write, read = cls.update_one, cls.find_one

    async def lost_claim(collection, query, change, *args, **kwargs):
        result = await write(collection, query, change, *args, **kwargs)
        if collection.name == sync.COLLECTION and change.get("$set", {}).get("revoke_attempt"):
            raise AutoReconnect("synthetic committed claim acknowledgement lost")
        return result

    async def failed_readback(collection, query, *args, **kwargs):
        if collection.name == sync.COLLECTION and query.get("revoke_attempt"):
            raise AutoReconnect("synthetic ownership readback unavailable")
        return await read(collection, query, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(cls, "update_one", lost_claim)
        patch.setattr(cls, "find_one", failed_readback)
        assert remove(client, cid).status_code == 503
    assert calls.count("/revoke") == 0
    assert client.post(PATH + "/connect/start", headers=h()).status_code == 409
    later = sync._now() + timedelta(seconds=61)
    monkeypatch.setattr(sync, "_now", lambda: later)
    assert remove(client, cid).json() == {"disconnected": True, "revocation_confirmed": True}
    assert calls.count("/revoke") == 1


@pytest.mark.parametrize("pause", ["before_dispatch", "inside_google"])
def test_revoke_dispatch_fence_distinguishes_stale_claim_and_in_flight_call(client, pilot, monkeypatch, pause):
    import asyncio
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from datetime import timedelta
    from core.db import db as app_db
    reached, resume = threading.Event(), threading.Event()
    calls = []
    cls = type(app_db[sync.COLLECTION])
    write = cls.update_one

    async def hold_first_claim(collection, query, change, *args, **kwargs):
        result = await write(collection, query, change, *args, **kwargs)
        if pause == "before_dispatch" and not reached.is_set() and change.get("$set", {}).get("revoke_attempt"):
            reached.set()
            assert await asyncio.to_thread(resume.wait, 8)
        return result

    async def provider(req):
        path = req.url.path
        calls.append(path)
        if path == "/token":
            return httpx.Response(200, json={"scope": sync.SCOPE, "access_token": "fixture-access",
                                             "refresh_token": "fixture-refresh", "token_type": "Bearer"})
        if path == "/revoke" and pause == "inside_google":
            reached.set()
            assert await asyncio.to_thread(resume.wait, 8)
        return httpx.Response(200, json={"id": "fixture-calendar"})

    monkeypatch.setattr(cls, "update_one", hold_first_claim)
    monkeypatch.setattr(sync, "_transport", httpx.MockTransport(provider))
    cid = complete(client, begin(client)).json()["connection"]["id"]
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(remove, client, cid)
        try:
            assert reached.wait(5)
            later = sync._now() + timedelta(seconds=61)
            monkeypatch.setattr(sync, "_now", lambda: later)
            second = remove(client, cid)
            if pause == "before_dispatch":
                assert second.json()["revocation_confirmed"]
                assert begin(client)["state"]
            else:
                assert not second.json()["revocation_confirmed"]
                assert client.post(PATH + "/connect/start", headers=h()).status_code == 409
        finally:
            resume.set()
        assert first.result(timeout=5).status_code in (200, 409)
    assert calls.count("/revoke") == 1


@pytest.mark.parametrize("readback_available", [True, False])
def test_lost_dispatch_ack_survives_owner_timeout_before_original_worker_can_send(client, pilot, monkeypatch, readback_available):
    import asyncio
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from datetime import timedelta
    from core.db import db as app_db
    from pymongo.errors import AutoReconnect

    admitted, resume = threading.Event(), threading.Event()
    calls = pilot_provider(monkeypatch)
    cid = complete(client, begin(client)).json()["connection"]["id"]
    cls = type(app_db[sync.COLLECTION])
    write, read = cls.update_one, cls.find_one

    async def lost_dispatch_ack(collection, query, change, *args, **kwargs):
        result = await write(collection, query, change, *args, **kwargs)
        if (not admitted.is_set() and collection.name == sync.COLLECTION and query.get("revoke_attempt")
                and change.get("$set", {}).get("status") == "disconnecting"):
            admitted.set()
            assert await asyncio.to_thread(resume.wait, 8)
            raise AutoReconnect("synthetic lost dispatch acknowledgement")
        return result

    async def readback(collection, query, *args, **kwargs):
        if not readback_available and collection.name == sync.COLLECTION and query.get("revoke_attempt"):
            raise AutoReconnect("synthetic dispatch readback unavailable")
        return await read(collection, query, *args, **kwargs)

    monkeypatch.setattr(cls, "update_one", lost_dispatch_ack)
    monkeypatch.setattr(cls, "find_one", readback)
    with ThreadPoolExecutor(max_workers=1) as pool:
        original = pool.submit(remove, client, cid)
        try:
            assert admitted.wait(5)
            later = sync._now() + timedelta(seconds=61)
            monkeypatch.setattr(sync, "_now", lambda: later)
            assert remove(client, cid).json() == {"disconnected": True, "revocation_confirmed": False}
            assert calls.count("/revoke") == 0
            assert client.post(PATH + "/connect/start", headers=h()).status_code == 409
        finally:
            resume.set()
        response = original.result(timeout=5)
    if not readback_available:
        assert response.status_code == 503
    assert remove(client, cid).json() == {"disconnected": True, "revocation_confirmed": True}
    assert calls.count("/revoke") == 1


@pytest.mark.parametrize("committed", [False, True])
def test_interrupted_exchange_claim_before_provider_send(client, pilot, monkeypatch, committed):
    from core.db import db as app_db
    from pymongo.errors import AutoReconnect

    calls = pilot_provider(monkeypatch)
    query = begin(client)
    cls = type(app_db[sync.COLLECTION])
    write = cls.find_one_and_update

    async def lose_claim(collection, where, change, *args, **kw):
        if collection.name == sync.COLLECTION and where.get("status") == "pending" and "verifier" in change.get("$unset", {}):
            if committed:
                await write(collection, where, change, *args, **kw)
            raise AutoReconnect("synthetic interrupted claim")
        return await write(collection, where, change, *args, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(cls, "find_one_and_update", lose_claim)
        assert complete(client, query).status_code == 503
    assert calls == []
    if committed:
        assert client.get(PATH + "/connection", headers=h()).json()["connection"] is None
        assert complete(client, query).status_code == 409
        query = begin(client)
    assert complete(client, query).status_code == 200
    assert calls == ["/token", "/calendar/v3/calendars"]


def test_role_loss_after_grant_is_stored_prevents_calendar_insert(client, pilot, monkeypatch):
    from core.db import db as app_db

    cls = type(app_db[sync.COLLECTION])
    write = cls.update_one
    calls = pilot_provider(monkeypatch)

    async def end_training(collection, where, change, *args, **kw):
        result = await write(collection, where, change, *args, **kw)
        if collection.name == sync.COLLECTION and change.get("$set", {}).get("status") == "creating":
            pilot.users.update_one({"id": "trainer_cal"}, {"$set": {"role": "groom"}})
        return result

    monkeypatch.setattr(cls, "update_one", end_training)
    assert complete(client, begin(client)).status_code == 403
    assert calls == ["/token", "/revoke"]
    assert client.get(PATH + "/connection", headers=h()).json()["connection"] is None


@pytest.mark.parametrize("result_write", ["lost_ack", "not_applied", "unavailable"])
def test_late_insert_receipt_survives_store_interruption(client, pilot, monkeypatch, result_write):
    from core.db import db as app_db
    from pymongo.errors import AutoReconnect

    q = begin(client)
    cid = client.get(PATH + "/connection", headers=h()).json()["connection"]["id"]

    import asyncio
    import threading
    from concurrent.futures import ThreadPoolExecutor
    started, release = threading.Event(), threading.Event()
    calls = pilot_provider(monkeypatch)
    provider = sync._transport

    async def wait_for_cutoff(req):
        response = await provider.handle_async_request(req)
        if req.url.path == "/calendar/v3/calendars":
            started.set()
            assert await asyncio.to_thread(release.wait, 8)
        return response

    monkeypatch.setattr(sync, "_transport", httpx.MockTransport(wait_for_cutoff))
    cls = type(app_db[sync.COLLECTION])
    write = cls.update_one
    attempts = []

    async def interrupted(collection, where, change, *args, **kw):
        if collection.name == sync.COLLECTION and "retained_calendar_id" in change.get("$set", {}):
            attempts.append(True)
            if result_write == "lost_ack":
                await write(collection, where, change, *args, **kw)
                raise AutoReconnect("synthetic outcome acknowledgement lost")
            if result_write == "unavailable" or len(attempts) == 1:
                raise AutoReconnect("synthetic receipt store unavailable")
        return await write(collection, where, change, *args, **kw)

    monkeypatch.setattr(cls, "update_one", interrupted)
    with ThreadPoolExecutor(max_workers=1) as pool:
        callback = pool.submit(complete, client, q)
        try:
            assert started.wait(5)
            assert remove(client, cid).json()["revocation_confirmed"]
        finally:
            release.set()
        response = callback.result(timeout=8)
    conn = client.get(PATH + "/connection", headers=h()).json()["connection"]
    assert calls == ["/token", "/calendar/v3/calendars", "/revoke"]
    assert client.post(PATH + "/connect/start", headers=h()).status_code == 409
    if result_write == "unavailable":
        assert response.status_code == 503 and conn["status"] == "awaiting_calendar"
        assert "acknowledgement_id" not in conn
        assert "staging" in response.json()["detail"]["message"].lower()
    else:
        assert response.status_code == 409
        assert conn["calendar_may_exist"] and conn["status"] == "needs_disconnect"
        assert "synthetic-calendar" not in str(conn)
        assert pilot[sync.COLLECTION].find_one({"id": cid})["retained_calendar_id"] == "synthetic-calendar"
        assert remove(client, cid, acknowledge=conn["acknowledgement_id"]).json()["revocation_confirmed"]


def test_cutoff_rereads_recorded_no_insert_outcome(client, pilot, monkeypatch):
    from core.db import db as app_db
    from pymongo.errors import AutoReconnect

    q = begin(client)
    cid = client.get(PATH + "/connection", headers=h()).json()["connection"]["id"]
    calls = pilot_provider(monkeypatch)
    cls = type(app_db[sync.COLLECTION])
    write = cls.update_one
    # The first withdrawal has read the admitted insert. The original callback records its
    # definite no-send before that withdrawal's cutoff can commit.
    import asyncio
    import threading
    from concurrent.futures import ThreadPoolExecutor
    started, cutoff_read, outcome_saved, removed = (threading.Event() for _ in range(4))

    async def interrupt(collection, where, change, *args, **kw):
        if collection.name != sync.COLLECTION:
            return await write(collection, where, change, *args, **kw)
        fields = change.get("$set", {})
        if fields.get("status") == "create_sent":
            await write(collection, where, change, *args, **kw)
            started.set()
            assert await asyncio.to_thread(cutoff_read.wait, 8)
            raise AutoReconnect("synthetic admission acknowledgement lost")
        if fields.get("status") == "revoke_ready" and where.get("status") == "create_sent":
            cutoff_read.set()
            assert await asyncio.to_thread(outcome_saved.wait, 8)
        res = await write(collection, where, change, *args, **kw)
        if fields.get("calendar_may_exist") is False:
            outcome_saved.set()
            assert await asyncio.to_thread(removed.wait, 8)
        return res

    monkeypatch.setattr(cls, "update_one", interrupt)
    with ThreadPoolExecutor(max_workers=1) as pool:
        callback = pool.submit(complete, client, q)
        assert started.wait(5)
        try:
            removal = remove(client, cid)
        finally:
            removed.set()
        assert callback.result(timeout=8).status_code == 503
    assert removal.status_code == 200
    assert calls == ["/token", "/revoke"]
    assert client.get(PATH + "/connection", headers=h()).json()["connection"] is None
    assert begin(client)["state"] != q["state"]


@pytest.mark.parametrize("lost_ack", [True, False], ids=["storage-outage", "paused-callback"])
def test_owner_can_cancel_unsent_exchange_after_claim_is_persisted(client, pilot, monkeypatch, lost_ack):
    import asyncio
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from core.db import db as app_db
    from pymongo.errors import AutoReconnect

    calls = pilot_provider(monkeypatch)
    query = begin(client)
    cid = client.get(PATH + "/connection", headers=h()).json()["connection"]["id"]
    cls = type(app_db[sync.COLLECTION])
    claim, update = cls.find_one_and_update, cls.update_one
    claimed, release = threading.Event(), threading.Event()

    async def pause_at_claim(coll, where, change, *args, **kw):
        old = await claim(coll, where, change, *args, **kw)
        if not claimed.is_set() and old and coll.name == sync.COLLECTION and where.get("status") == "pending" and "verifier" in change.get("$unset", {}):
            claimed.set()
            if lost_ack:
                raise AutoReconnect("synthetic exchange claim committed without acknowledgement")
            assert await asyncio.to_thread(release.wait, 8)
        return old

    async def store_unavailable(coll, where, change, *args, **kw):
        if coll.name == sync.COLLECTION and claimed.is_set() and lost_ack and not release.is_set():
            raise AutoReconnect("synthetic storage outage through compensation")
        return await update(coll, where, change, *args, **kw)

    monkeypatch.setattr(cls, "find_one_and_update", pause_at_claim)
    monkeypatch.setattr(cls, "update_one", store_unavailable)
    with ThreadPoolExecutor(max_workers=1) as pool:
        callback = pool.submit(complete, client, query)
        try:
            assert claimed.wait(5)
            if lost_ack:
                assert callback.result(timeout=5).status_code == 503
                release.set()  # Storage has recovered; this callback will never send a token request.
            assert client.get(PATH + "/connection", headers=h()).json()["connection"] == {"id": cid, "status": "pending"}
            assert remove(client, cid).json() == {
                "disconnected": True, "revocation_confirmed": False, "cancelled_before_exchange": True}
            fresh = begin(client)
        finally:
            release.set()
        if not lost_ack:
            assert callback.result(timeout=5).status_code == 409
    assert complete(client, query).status_code == 409
    assert calls == []
    assert complete(client, fresh).status_code == 200
    assert calls == ["/token", "/calendar/v3/calendars"]


@pytest.mark.parametrize(("response_code", "body", "confirmed"), [
    (400, {"error": "invalid_token"}, True),
    (400, {"error": "invalid_request"}, False),
    (401, {"error": "invalid_token"}, False),
    (400, ["invalid_token"], False),
    (400, None, False),
])
def test_retry_of_stored_refresh_token_interprets_exact_revocation_result(client, pilot, monkeypatch,
                                                                         response_code, body, confirmed):
    from datetime import timedelta
    sent = []

    def provider(path):
        if path == "/revoke":
            sent.append(path)
            if len(sent) == 1:
                raise httpx.ReadTimeout("synthetic lost revoke response")
            return httpx.Response(response_code, json=body) if body is not None else httpx.Response(400, text="invalid_token")

    calls = pilot_provider(monkeypatch, on_request=provider)
    cid = complete(client, begin(client)).json()["connection"]["id"]
    assert remove(client, cid).json()["revocation_confirmed"] is False
    later = sync._now() + timedelta(seconds=61)
    monkeypatch.setattr(sync, "_now", lambda: later)
    assert remove(client, cid).json()["revocation_confirmed"] is confirmed
    assert calls == ["/token", "/calendar/v3/calendars", "/revoke", "/revoke"]
    if confirmed:
        assert client.get(PATH + "/connection", headers=h()).json()["connection"] is None
        assert begin(client)
    else:
        assert_cleanup_reserved(client, pilot, cid)


def test_expired_access_only_exchange_never_proves_refresh_grant_cleanup(client, pilot, monkeypatch):
    from datetime import timedelta
    sent = []

    def provider(req):
        sent.append(req.url.path)
        if req.url.path == "/token":
            return httpx.Response(200, json={"scope": sync.SCOPE, "access_token": "fixture-access", "token_type": "Bearer"})
        assert req.url.path == "/revoke" and parse_qs(req.content.decode()) == {"token": ["fixture-access"]}
        return httpx.Response(400, json={"error": "invalid_token"})

    monkeypatch.setattr(sync, "_transport", httpx.MockTransport(provider))
    query = begin(client)
    cid = client.get(PATH + "/connection", headers=h()).json()["connection"]["id"]
    assert complete(client, query).json()["detail"]["code"] == "calendar_revocation_unconfirmed"
    later = sync._now() + timedelta(seconds=61)
    monkeypatch.setattr(sync, "_now", lambda: later)
    assert remove(client, cid).json()["revocation_confirmed"] is False
    assert_cleanup_reserved(client, pilot, cid)
    assert sent == ["/token", "/revoke", "/revoke"]


@pytest.mark.parametrize("storage", ["not_applied", "applied_ack_lost", "unavailable"])
def test_disconnect_records_single_provider_success_across_final_write_failure(client, pilot, monkeypatch, storage):
    from core.db import db as app_db
    from datetime import timedelta
    from pymongo.errors import AutoReconnect
    calls = pilot_provider(monkeypatch)
    cid = complete(client, begin(client)).json()["connection"]["id"]
    cls = type(app_db[sync.COLLECTION])
    write = cls.update_one
    failures = 0

    async def interrupt_receipt(collection, where, change, *args, **kw):
        nonlocal failures
        if collection.name == sync.COLLECTION and change.get("$set", {}).get("revocation_confirmed") is True:
            if storage != "not_applied" or not failures:
                failures += 1
                if storage == "applied_ack_lost":
                    await write(collection, where, change, *args, **kw)
                raise AutoReconnect("synthetic final revoke receipt interrupted")
        return await write(collection, where, change, *args, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(cls, "update_one", interrupt_receipt)
        result = remove(client, cid)
    assert failures
    if storage == "unavailable":
        assert result.status_code == 503 and "staging" in str(result.json()["detail"]).lower()
        assert client.post(PATH + "/connect/start", headers=h()).status_code == 409
        later = sync._now() + timedelta(seconds=61)
        monkeypatch.setattr(sync, "_now", lambda: later)
        assert remove(client, cid).json()["revocation_confirmed"] is False
        assert_cleanup_reserved(client, pilot, cid)
    else:
        assert result.status_code == 200
        assert result.json() == {"disconnected": True, "revocation_confirmed": True}
        assert client.get(PATH + "/connection", headers=h()).json()["connection"] is None
        assert "revoke_envelope" not in pilot[sync.COLLECTION].find_one({"id": cid})
        assert remove(client, cid).json()["revocation_confirmed"] is True
        assert begin(client)
    assert calls == ["/token", "/calendar/v3/calendars", "/revoke"]
