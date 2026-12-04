"""Issue #1589. Real importer and database; calendar providers are simulated at the fetch boundary."""
import base64
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from tests import test_calendar_import as file_import
from tests.test_calendar_import import cal, ev, h, past_stamp

db = file_import.db  # reuse the same barn, trainers and import window as the file path

PATH = "/api/calendar-import/connections"
REMOVABLE = "/api/calendar-import/removable-connections"
LINK = "https://calendar.example.test/private/synthetic-cal-token"
BOTH = "lessons,programs,calendar_import,calendar_private_links"
RETENTION = "CALENDAR_LINK_RETENTION_ENABLED"


@pytest.fixture
def linked(db, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", BOTH)
    monkeypatch.setenv(RETENTION, "true")
    monkeypatch.setenv("CALENDAR_LINK_ACTIVE_KEY_ID", "test")
    monkeypatch.setenv("CALENDAR_LINK_KEYRING_JSON", json.dumps({"test": base64.b64encode(os.urandom(32)).decode()}))
    return db


def create(client, who="trainer_cal", trainer="trainer_cal"):
    response = client.post(PATH, headers=h(who), json={"trainer_user_id": trainer, "url": LINK})
    assert response.is_success, response.text
    assert "/private/synthetic-cal-token" not in response.text
    return response.json()["id"]


def use(client, cid, verb="preview", *, who="trainer_cal", **params):
    return client.post(f"{PATH}/{cid}/{verb}", headers=h(who), json=params)


def feeds(monkeypatch, *items):
    from core import calendar_link_fetch
    items = iter(items)

    async def fetch(url):
        assert url == LINK
        return next(items)

    monkeypatch.setattr(calendar_link_fetch, "fetch_calendar", fetch)


def review_and_confirm(client, monkeypatch, source, text, *, actor="trainer_cal", trainer="trainer_cal"):
    """Review through either real route, with only the private provider read simulated."""
    from tests.test_calendar_import_commit import commit

    if source == "link":
        cid = create(client, who=actor, trainer=trainer)
        feeds(monkeypatch, text, text)
        response = use(client, cid, who=actor)
    else:
        response = file_import.preview(client, text, user=actor, trainer_user_id=trainer)
    assert response.is_success, response.text
    review = response.json()

    def confirm(picks):
        if source == "link":
            return use(client, cid, "commit", who=actor, receipt=review["receipt"], rows=picks)
        return commit(client, text, picks, user=actor, trainer_user_id=trainer)

    return review, confirm


@pytest.mark.parametrize(("tokens", "retention"), [
    ("", "true"), ("calendar_import", "true"), ("calendar_private_links", "true"),
    (BOTH, None), (BOTH, "false"),
])
def test_private_links_require_both_public_tokens_and_retention(client, linked, monkeypatch, tokens, retention):
    monkeypatch.setenv("TRAINING_FEATURES", tokens)
    if retention is None:
        monkeypatch.delenv(RETENTION)
    else:
        monkeypatch.setenv(RETENTION, retention)
    for method, suffix, body in (
        ("get", "", None), ("post", "", {"trainer_user_id": "trainer_cal", "url": LINK}),
        ("put", "/c", {"url": LINK}), ("delete", "/c", None),
        ("post", "/c/preview", {}), ("post", "/c/commit", {}),
    ):
        assert client.request(method, PATH + suffix, headers=h(), json=body).status_code == 404
    if tokens == BOTH:
        from tests.test_calendar_import_commit import ok_commit

        assert client.get(REMOVABLE, headers=h()).status_code == 404
        offered = client.get("/api/calendar-import/availability", headers=h())
        assert offered.status_code == 200
        assert offered.json()["file_import"] is True and offered.json()["private_links"] is False
        assert "disconnect_only" not in offered.json()
        text = cal(ev("file-only", "Lesson Ada Lovelace", "20990105T160000"))
        row = file_import.one(client, text)
        assert ok_commit(client, text, [{"key": row["key"]}])[row["key"]]["status"] == "created"


@pytest.mark.parametrize("file_enabled", [True, False], ids=["file-available", "disconnect-only"])
def test_retained_inventory_outage_does_not_block_discovery(client, linked, monkeypatch, file_enabled):
    from pymongo.errors import ServerSelectionTimeoutError

    from core import calendar_link_connections as connections
    from core.db import db as store

    cid = create(client, who="manager_cal")
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,programs" + (",calendar_import" if file_enabled else ""))
    feeds(monkeypatch)  # Any provider call fails the test.
    availability = "/api/calendar-import/availability"
    headers = h()
    collection = type(store[connections.COLLECTION])
    find = collection.find
    marker = "synthetic-inventory-outage"

    def unavailable_inventory(coll, *args, **kwargs):
        if coll.name == connections.COLLECTION:
            raise ServerSelectionTimeoutError(marker)
        return find(coll, *args, **kwargs)

    with monkeypatch.context() as outage:
        outage.setattr(collection, "find", unavailable_inventory)
        # Inspect the response a browser sees while keeping the shared app client's portal.
        outage.setattr(client._transport, "raise_server_exceptions", False)
        offered = client.get(availability, headers=headers)
        assert offered.is_success, offered.text
        assert offered.json()["disconnect_only"] is True
        assert offered.json()["file_import"] is file_enabled and offered.json()["private_links"] is False
        unavailable = client.get(REMOVABLE, headers=headers)
        assert 500 <= unavailable.status_code < 600
        for response in (offered, unavailable):
            assert all(private not in response.text for private in (cid, LINK, marker, "manager_cal"))
        if file_enabled:
            review = file_import.one(client, cal(ev("file-outage", "Lesson Ada Lovelace", "20990105T160000")))
            assert review["status"] == "ready" and review["rider_id"] == "r_ada"
        assert client.get(PATH, headers=headers).status_code == 404

    recovered = client.get(availability, headers=headers)
    assert recovered.is_success and recovered.json()["disconnect_only"] is True
    assert client.get(REMOVABLE, headers=headers).json() == {
        "connections": [{"id": cid, "label": "Private calendar"}],
    }
    empty_but_eligible = h("trainer_two")
    offered = client.get(availability, headers=empty_but_eligible)
    assert offered.is_success and offered.json()["disconnect_only"] is True
    assert client.get(REMOVABLE, headers=empty_but_eligible).json() == {"connections": []}


def test_rollback_closes_import_routes_but_the_same_store_expires_links_and_delivers_owed_notices(
        client, linked, monkeypatch):
    from core import calendar_link_connections as connections, calendar_link_fetch, in_app_notices
    from core.db import db as store

    clock = datetime(2024, 2, 29, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(connections, "_now", lambda: clock)
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    client.portal.call(connections.prepare_expiry, store)

    def sweep():
        return client.portal.call(connections.sweep_expired, store)

    first = create(client, who="manager_cal")
    clock = datetime(2025, 2, 28, 12, tzinfo=timezone.utc)
    with monkeypatch.context() as outage:
        async def unavailable(*_args, **_kwargs):
            raise RuntimeError("in-app writer temporarily unavailable")
        outage.setattr(in_app_notices, "update_one", unavailable)
        assert sweep() == {"expired": 1, "notified": 0, "held": 0, "errors": 1}

    credentials = linked[connections.COLLECTION]
    owed = linked[connections.EXPIRY_NOTICES]
    expiry_notices = {"event_type": "calendar_link.expired"}
    assert credentials.count_documents({}) == 0
    assert list(owed.find({})) == [{"_id": first, "supplier_user_id": "manager_cal", "barn_id": file_import.BARN,
                                   "created_at": clock.replace(tzinfo=None)}]
    assert linked.notifications.count_documents(expiry_notices) == 0

    clock = datetime(2025, 3, 1, 12, tzinfo=timezone.utc)
    second = create(client)
    held = create(client, who="trainer_two", trainer="trainer_two")
    deadline = datetime(2026, 3, 1, 12, tzinfo=timezone.utc)
    assert credentials.find_one({"id": second})["expires_at"] == deadline.replace(tzinfo=None)
    linked.users.update_one({"id": "trainer_two"}, {"$set": {"minor_status": "minor_13_to_17"}})

    # Review a fresh connection so confirmation uses a real receipt for a still-current link.
    clock = deadline - timedelta(seconds=1)
    fresh = create(client)
    title = "Lesson Ada Lovelace"
    feeds(monkeypatch, cal(ev("rollback", title, "20990105T160000")))
    preview = use(client, fresh)
    assert preview.is_success, preview.text
    review = preview.json()
    row, = review["rows"]
    assert row["status"] == "ready"
    payload = {"receipt": review["receipt"], "rows": [{"key": row["key"]}]}
    clock = deadline
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,programs")
    fetches = []

    async def record_fetch(url):
        fetches.append(url)
        return cal(ev("rollback", title, "20990105T160000"))

    monkeypatch.setattr(calendar_link_fetch, "fetch_calendar", record_fetch)
    collections = (credentials, owed, linked.notifications, linked.lessons, linked.training)

    def snapshot():
        return [list(collection.find({}).sort("_id", 1)) for collection in collections]

    before = snapshot()
    for method, suffix, body in (
        ("get", "", None),
        ("post", "", {"trainer_user_id": "trainer_cal", "url": LINK}),
        ("put", f"/{second}", {"url": LINK}),
        ("put", f"/{fresh}", {"url": LINK}),
        ("post", f"/{second}/preview", {}),
        ("post", f"/{fresh}/preview", {}),
        ("post", f"/{fresh}/commit", payload),
    ):
        response = client.request(method, PATH + suffix, headers=h(), json=body)
        assert response.status_code == 404
        assert response.json() == {"detail": "Not found"}
        assert fetches == []
        assert snapshot() == before

    assert sweep() == {"expired": 2, "notified": 2, "held": 1, "errors": 0}
    assert sweep() == {"expired": 0, "notified": 0, "held": 0, "errors": 0}
    assert list(credentials.find({})) == [next(record for record in before[0] if record["id"] == fresh)]
    assert owed.count_documents({}) == 0
    notices = list(linked.notifications.find(expiry_notices))
    assert sorted((n["id"], n["user_id"], n["barn_id"]) for n in notices) == sorted([
        ("calendar-link-expired:" + first, "manager_cal", file_import.BARN),
        ("calendar-link-expired:" + second, "trainer_cal", file_import.BARN),
    ])
    for notice in notices:
        assert "synthetic-cal-token" not in repr(notice) and title not in repr(notice)
    assert linked.notifications.find_one({"_id": "calendar-link-expired:" + held}) is None
    assert snapshot()[3:] == before[3:]
    assert fetches == []


def test_rollback_offers_only_authorized_removals_without_calendar_keys(client, linked, monkeypatch):
    from core import calendar_link_connections as connections

    clock = datetime(2024, 2, 29, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(connections, "_now", lambda: clock)
    due = create(client, who="manager_cal")
    clock = datetime(2025, 2, 28, 12, tzinfo=timezone.utc)
    for who, role in (("other_admin", "admin"), ("other_manager", "barn_manager"), ("owner", "barn_owner")):
        monkeypatch.setitem(file_import.ROLES, who, role)
        linked.users.insert_one({"id": who, "email": who + "@example.test", "full_name": who,
                                 "role": role, "barn_id": file_import.BARN, "email_verified": True,
                                 "account_status": "active", "role_status": "active", "minor_status": "adult"})
    viewers = ("manager_cal", "trainer_cal", "other_admin", "other_manager", "owner")
    ids = [create(client, who="manager_cal") for _ in viewers]
    other_barn = "away"
    linked.barns.insert_one({"id": other_barn, "name": "Away Barn", "status": "active", "timezone": "UTC"})
    foreign = linked.users.find_one({"id": "trainer_cal"}, {"_id": 0})
    linked.users.insert_one({**foreign, "id": "away_trainer", "email": "away_trainer@example.test", "barn_id": other_barn})
    other_headers = {"Authorization": "Bearer " + file_import.create_token("away_trainer", "trainer", other_barn)}
    saved = client.post(PATH, headers=other_headers, json={"url": LINK, "trainer_user_id": "away_trainer"})
    assert saved.is_success, saved.text
    other_id = saved.json()["id"]
    changed = create(client, who="manager_cal", trainer="trainer_two")
    credentials = linked[connections.COLLECTION]
    owed = linked[connections.EXPIRY_NOTICES]
    expected = {row["id"]: row for row in credentials.find({})}

    monkeypatch.setenv("TRAINING_FEATURES", "lessons,programs")
    monkeypatch.delenv("CALENDAR_LINK_ACTIVE_KEY_ID")
    monkeypatch.delenv("CALENDAR_LINK_KEYRING_JSON")

    availability = "/api/calendar-import/availability"

    def assert_removable(headers, expected_ids):
        response = client.get(REMOVABLE, headers=headers)
        assert response.status_code == 200, response.text
        assert set(response.json()) == {"connections"}
        assert sorted(response.json()["connections"], key=lambda row: row["id"]) == [
            {"id": cid, "label": "Private calendar"} for cid in sorted(expected_ids)
        ]

    for who in viewers:
        offered = client.get(availability, headers=h(who))
        assert offered.status_code == 200, offered.text
        assert offered.json()["disconnect_only"] is True
        assert offered.json()["private_links"] is False and offered.json()["file_import"] is False
        assert_removable(h(who), ids if who == "trainer_cal" else [*ids, changed])
        assert client.get(PATH, headers=h(who)).status_code == 404
    assert_removable(h("trainer_two"), [changed])
    assert_removable(other_headers, [other_id])
    outsider = client.get(REMOVABLE, headers=h("groom_cal"))
    if outsider.is_success:
        assert outsider.json() == {"connections": []}
    else:
        assert outsider.status_code in (403, 404)
        assert all(cid not in outsider.text for cid in expected)
    unavailable = client.get(availability, headers=h("groom_cal"))
    assert unavailable.status_code in (200, 403, 404)
    if unavailable.is_success:
        assert unavailable.json().get("disconnect_only") is not True
    assert {row["id"]: row for row in credentials.find({})} == expected
    assert owed.count_documents({}) == 0

    # The manager saw these choices before losing removal authority.
    linked.users.update_one({"id": "other_manager"}, {"$set": {"role": "groom"}})
    revoked = client.delete(f"{PATH}/{ids[3]}", headers=h("other_manager"))
    assert revoked.status_code == 404
    assert {row["id"]: row for row in credentials.find({})} == expected
    linked.users.update_one({"id": "other_manager"}, {"$set": {"role": "barn_manager"}})
    linked.users.update_one({"id": "trainer_two"}, {"$set": {"role": "groom"}})
    missing = client.delete(f"{PATH}/missing", headers=h("groom_cal"))
    assert missing.status_code == 404
    assert revoked.json() == missing.json()
    for cid in (ids[0], changed, due):
        hidden = client.delete(f"{PATH}/{cid}", headers=h("groom_cal"))
        assert hidden.status_code == 404 and hidden.json() == missing.json()
        assert cid not in hidden.text and "synthetic-cal-token" not in hidden.text
        assert {row["id"]: row for row in credentials.find({})} == expected
        assert owed.count_documents({}) == 0
    assert_removable(h("manager_cal"), ids)
    del expected[changed]
    assert {row["id"]: row for row in credentials.find({})} == expected

    for who, cid in zip(viewers, ids):
        response = client.delete(f"{PATH}/{cid}", headers=h(who))
        assert response.status_code == 200 and response.json() == {"disconnected": True}
        del expected[cid]
        assert {row["id"]: row for row in credentials.find({})} == expected
        if cid == ids[0]:
            assert_removable(h("trainer_cal"), ids[1:])
            with monkeypatch.context() as file_only:
                file_only.setenv("TRAINING_FEATURES", "lessons,programs,calendar_import")
                offered = client.get(availability, headers=h())
                assert offered.is_success
                assert offered.json()["file_import"] is True and offered.json()["disconnect_only"] is True
                assert offered.json()["private_links"] is False
                assert file_import.preview(client, cal()).is_success
    assert owed.count_documents({}) == 0
    assert linked.notifications.count_documents({"event_type": "calendar_link.expired"}) == 0


def assert_no_calendar_expiry_notice(linked, connections):
    assert linked[connections.EXPIRY_NOTICES].count_documents({}) == 0
    assert linked.notifications.count_documents({"event_type": "calendar_link.expired"}) == 0


@pytest.mark.parametrize(("encounter", "loses_role"), [
    pytest.param("visiting-chooser", "target", id="visiting-chooser-target"),
    pytest.param("pending-delete", "target", id="pending-delete-target"),
    pytest.param("visiting-chooser", "supplier", id="visiting-chooser-supplier"),
])
def test_authorized_rollback_encounter_retires_revoked_link_before_reactivation(client, linked, app, monkeypatch,
                                                                              encounter, loses_role):
    from core import calendar_link_connections as connections
    from core.auth import get_current_user

    supplier, target, barn = "manager_cal", "trainer_two", file_import.BARN
    cid = create(client, who=supplier, trainer=target)
    sibling = create(client)
    records = linked[connections.COLLECTION]
    original, untouched = (records.find_one({"id": key}) for key in (cid, sibling))
    chooser = encounter == "visiting-chooser"
    authorized = h(supplier)
    if chooser:
        visitor = "visiting_manager"
        linked.barns.insert_one({"id": "away", "name": "Away Barn", "status": "active"})
        person = linked.users.find_one({"id": supplier}, {"_id": 0})
        linked.users.insert_one({**person, "id": visitor, "barn_id": "away", "role": "groom",
                                 "email": "visiting-manager@example.test"})
        linked.account_memberships.insert_one({"id": "calendar-visit", "user_id": visitor, "barn_id": barn,
                                               "account_id": barn, "account_type": "facility",
                                               "membership_status": "active", "source": "invite", "role": "barn_manager"})
        authorized = {"Authorization": "Bearer " + file_import.create_token(visitor, "groom", "away"),
                      "X-Active-Barn": barn}

    monkeypatch.setenv("TRAINING_FEATURES", "lessons,programs")
    feeds(monkeypatch)
    expected_choice = {"id": cid, "label": "Private calendar"}
    before = client.get(REMOVABLE, headers=authorized)
    assert before.is_success and expected_choice in before.json()["connections"]

    former = target if loses_role == "target" else supplier
    member = {"id": former}
    stale_actor = linked.users.find_one(member, {"_id": 0})
    old_role = stale_actor["role"]
    assert linked.users.update_one(member, {"$set": {"role": "groom"}}).modified_count == 1
    outsider = h("groom_cal")
    missing = client.delete(PATH + "/missing", headers=outsider)
    assert missing.status_code == 404

    def assert_denied(headers):
        hidden = client.get(REMOVABLE, headers=headers)
        assert (hidden.is_success and hidden.json() == {"connections": []}) or hidden.status_code in (403, 404)
        assert cid not in hidden.text and LINK not in hidden.text
        denied = client.delete(f"{PATH}/{cid}", headers=headers)
        assert denied.status_code == 404 and denied.json() == missing.json()
        assert records.find_one({"id": cid}) == original
        assert records.find_one({"id": sibling}) == untouched
        assert_no_calendar_expiry_notice(linked, connections)

    assert_denied(outsider)
    assert_denied(h(former))

    async def previously_authenticated():
        return dict(stale_actor)

    with monkeypatch.context() as stale:
        stale.setitem(app.dependency_overrides, get_current_user, previously_authenticated)
        assert_denied(h(former))

    if chooser:
        remaining = client.get(REMOVABLE, headers=authorized)
        assert remaining.is_success and remaining.json() == {
            "connections": [{"id": sibling, "label": "Private calendar"}],
        }
    else:
        # Confirm the ID from the earlier chooser, after the target lost trainer standing.
        retired = client.delete(f"{PATH}/{cid}", headers=authorized)
        assert retired.status_code == 404 and retired.json() == missing.json()
    assert records.find_one({"id": cid}) is None
    assert records.find_one({"id": sibling}) == untouched

    assert linked.users.update_one(member, {"$set": {"role": old_role}}).modified_count == 1
    monkeypatch.setenv("TRAINING_FEATURES", BOTH)
    active = client.get(PATH, headers=h(supplier))
    assert active.is_success and [row["id"] for row in active.json()["connections"]] == [sibling]
    assert use(client, cid, who=supplier).status_code == 404
    assert list(records.find({})) == [untouched]
    assert_no_calendar_expiry_notice(linked, connections)


@pytest.mark.parametrize("change", ["new-revision", "recycled-slot", "restored-role", "lookup-unavailable"])
def test_rollback_revocation_respects_current_standing_and_exact_observed_credential(client, linked, monkeypatch, change):
    from pymongo.errors import ServerSelectionTimeoutError

    from core import calendar_import_authority as authority, calendar_link_connections as connections

    supplier, target = "manager_cal", "trainer_two"
    cid = create(client, who=supplier, trainer=target)
    sibling = create(client)
    records = linked[connections.COLLECTION]
    observed, untouched = (records.find_one({"id": key}) for key in (cid, sibling))
    member = {"id": target}
    linked.users.update_one(member, {"$set": {"role": "groom"}})
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,programs")
    feeds(monkeypatch)
    lookup = authority.current_people
    changes = []

    async def interleave(db, barn, ids, session=None, **kwargs):
        people = await lookup(db, barn, ids, session, **kwargs)
        if changes or target not in ids:
            return people
        assert people[target]["role"] == "groom"
        changes.append(observed)
        if change == "lookup-unavailable":
            raise ServerSelectionTimeoutError("synthetic authority lookup outage")
        linked.users.update_one(member, {"$set": {"role": "trainer"}})
        if change == "new-revision":
            actor = linked.users.find_one({"id": supplier})
            await connections.replace_connection(db, actor, cid, LINK)
        elif change == "recycled-slot":
            actor = linked.users.find_one({"id": supplier})
            await connections.disconnect(db, actor, cid)
            await connections.create_connection(db, actor, target, LINK)
        if change in {"new-revision", "recycled-slot"}:
            replacement = records.find_one({"_id": observed["_id"]})
            assert replacement["revision"] != observed["revision"]
            assert (replacement["id"] == cid) == (change == "new-revision")
            changes[0] = replacement
            # Leave the standing invalid so rechecking standing alone cannot protect the replacement.
            linked.users.update_one(member, {"$set": {"role": "groom"}})
        return people

    with monkeypatch.context() as race:
        race.setattr(authority, "current_people", interleave)
        race.setattr(connections, "current_people", interleave)
        if change == "lookup-unavailable":
            race.setattr(client._transport, "raise_server_exceptions", False)
        offered = client.get(REMOVABLE, headers=h(supplier))
    assert len(changes) == 1, "The request must observe the revoked target before interleaving."
    if change == "lookup-unavailable":
        assert 500 <= offered.status_code < 600
        assert "synthetic authority lookup outage" not in offered.text
    else:
        assert offered.is_success
    assert records.find_one({"_id": observed["_id"]}) == changes[0]
    assert records.find_one({"id": sibling}) == untouched
    assert_no_calendar_expiry_notice(linked, connections)
    linked.users.update_one(member, {"$set": {"role": "trainer"}})
    recovered = client.get(REMOVABLE, headers=h(supplier))
    assert recovered.is_success
    assert {row["id"] for row in recovered.json()["connections"]} == {changes[0]["id"], sibling}


def test_provider_timestamp_and_event_order_can_change_between_preview_and_commit(client, linked, monkeypatch):
    cid = create(client)
    def lesson(stamp):
        return ev("a", "Ada Lovelace lesson", "20990105T160000", "DTSTAMP:" + stamp)
    training = ev("b", "Schooling Apple", past_stamp(3))
    feeds(monkeypatch, cal(lesson("20200101T000000Z"), training), cal(training, lesson("20210101T000000Z")))
    preview = use(client, cid).json()
    picks = [{"key": row["key"]} for row in preview["rows"]]
    result = use(client, cid, "commit", receipt=preview["receipt"], rows=picks)
    assert result.status_code == 200, result.text
    assert result.json()["counts"] == {"created": 2}
    for collection in (linked.lessons, linked.training):
        assert collection.count_documents({"calendar_connection_id": cid}) == 1


@pytest.mark.parametrize("field", ["SUMMARY", "UID", "DESCRIPTION", "DTSTART", "DTEND", "STATUS", "RRULE",
                                   "RDATE", "EXDATE", "RECURRENCE-ID", "DURATION"])
def test_import_relevant_change_invalidates_digest(field):
    from core.calendar_private_links import feed_digest
    def body(value):
        return cal("BEGIN:VEVENT\r\n" + field + ":" + value + "\r\nEND:VEVENT\r\n")
    assert feed_digest(body("A")) != feed_digest(body("B"))


def test_changed_feed_requires_another_preview_without_writes(client, linked, monkeypatch):
    cid = create(client)
    feeds(monkeypatch, cal(ev("u", "Ada Lovelace lesson", "20990105T160000")),
          cal(ev("u", "Ada Lovelace lesson", "20990105T163000")))
    preview = use(client, cid).json()
    result = use(client, cid, "commit", receipt=preview["receipt"], rows=[{"key": preview["rows"][0]["key"]}])
    assert result.status_code == 409
    assert "preview" in result.text.lower()
    assert linked.lessons.count_documents({}) == 0


def test_receipt_rejects_wrong_actor_connection_trainer_barn_revision_expiry_and_signature(linked):
    from core import calendar_private_links as links
    from fastapi import HTTPException
    scope = dict(actor="u", barn="b", trainer="t", connection="c", revision="r", digest="d")
    token = links.issue_receipt(**scope)
    assert links.read_receipt(token, actor="u", barn="b", connection="c")["digest"] == "d"
    for key in ("actor", "connection", "barn"):
        args = dict(actor="u", barn="b", connection="c")
        args[key] += "x"
        with pytest.raises(HTTPException):
            links.read_receipt(token, **args)
    for bad in (token + "x", None, links.issue_receipt(**scope, lifetime=-1)):
        with pytest.raises(HTTPException):
            links.read_receipt(bad, actor="u", barn="b", connection="c")
    for key in ("trainer", "revision", "digest"):
        with pytest.raises(HTTPException):
            links.check_snapshot(scope, **{k: ("x" if k == key else scope[k]) for k in ("trainer", "revision", "digest")})


@pytest.mark.parametrize("second_kind", ["lesson", "training"])
def test_disconnect_during_confirm_stops_later_rows(client, linked, monkeypatch, second_kind):
    from core import calendar_link_connections as connections
    cid = create(client)
    second = (ev("second", "Lesson Bea Smith", "20990106T160000") if second_kind == "lesson" else
              ev("second", "Schooling Apple", past_stamp(3)))
    text = cal(ev("first", "Lesson Ada Lovelace", "20990105T160000"), second)
    feeds(monkeypatch, text, text)
    preview = use(client, cid).json()
    guard = connections.guard_write
    calls = []

    async def disconnect_at_second_row(db, user, connection_id, revision, *, session):
        calls.append(connection_id)
        if len(calls) == 2:
            await connections.disconnect(db, user, connection_id)
        await guard(db, user, connection_id, revision, session=session)

    monkeypatch.setattr(connections, "guard_write", disconnect_at_second_row)
    result = use(client, cid, "commit", receipt=preview["receipt"], rows=[{"key": r["key"]} for r in preview["rows"]])
    assert result.status_code in (404, 409)
    audit = linked.audit_log.find_one({"action": "calendar_import.committed"})
    assert audit["status_code"] == result.status_code
    assert audit["metadata"]["counts"] == {"created": 1}
    assert len(calls) >= 2
    assert linked.lessons.count_documents({"calendar_connection_id": cid}) == 1
    assert linked.training.count_documents({"calendar_connection_id": cid}) == 0


@pytest.mark.parametrize("source", ["file", "link"])
def test_trainer_role_lost_at_writer_preflight_stops_batch_even_after_recovery(client, linked, monkeypatch, source):
    from routes import operations
    from tests.test_calendar_import_commit import THREE_LESSONS, _rider_logins

    monkeypatch.setenv("TRAINING_FEATURES", BOTH + ",lesson_notices")
    _rider_logins(linked)
    target = "trainer_cal"
    review, confirm = review_and_confirm(client, monkeypatch, source, cal(*THREE_LESSONS),
                                         actor="manager_cal", trainer=target)
    assert [r["status"] for r in review["rows"]] == ["ready"] * 3
    preflight = operations._require_same_barn_trainer
    calls = []

    async def check_trainer(db, user, trainer_id):
        calls.append(trainer_id)
        if len(calls) != 2:
            return await preflight(db, user, trainer_id)
        # The ordinary writer sees a non-trainer before its schedule transaction starts.
        await db.users.update_one({"id": target}, {"$set": {"role": "groom"}})
        try:
            return await preflight(db, user, trainer_id)
        finally:
            await db.users.update_one({"id": target}, {"$set": {"role": "trainer"}})

    monkeypatch.setattr(operations, "_require_same_barn_trainer", check_trainer)
    response = confirm([{"key": r["key"]} for r in review["rows"]])
    assert response.status_code in (403, 404, 422), response.text
    assert calls == [target, target]
    assert linked.lessons.distinct("calendar_uid") == ["u1"]
    audit = linked.audit_log.find_one({"action": "calendar_import.committed"})
    assert (audit["status_code"], audit["metadata"]["counts"]) == (response.status_code, {"created": 1})
    summaries = list(linked.notifications.find({"event_type": "lesson.calendar_import"}))
    assert {n["user_id"] for n in summaries} == {"ada_user", target}
    assert len(summaries) == 2
    assert all(n["summary"].startswith("1 lesson") for n in summaries)


@pytest.mark.parametrize("code", ["timeout", "unavailable", "invalid_link", "too_large"])
def test_fetch_failure_never_puts_the_link_in_a_response_log_or_audit(client, linked, monkeypatch, caplog, code):
    from core import calendar_link_fetch
    cid = create(client)
    async def fail(url):
        raise calendar_link_fetch.CalendarFetchError(code)
    monkeypatch.setattr(calendar_link_fetch, "fetch_calendar", fail)
    response = use(client, cid)
    assert 400 <= response.status_code < 600
    assert "/private/synthetic-cal-token" not in (response.text + caplog.text + str(list(linked.audit_log.find({}))))


@pytest.mark.parametrize("path", [PATH + "/c/preview", "/api/calendar-import/preview", "/api/calendar-import/commit"])
def test_calendar_telemetry_omits_request_data_exceptions_spans_and_breadcrumbs(path):
    from core import monitoring
    def event():
        return {"request": {"url": "https://app.invalid" + path, "data": {"url": LINK}},
                "transaction": "POST " + path,
                "exception": {"values": [{"value": LINK}]}, "extra": {"raw": LINK}, "breadcrumbs": {"values": [{"message": LINK}]},
                "spans": [{"description": LINK}]}
    for hook in (monitoring._before_send, monitoring._before_send_transaction):
        assert "/private/synthetic-cal-token" not in str(hook(event(), {}))


def test_oversized_or_partial_feed_cannot_issue_a_receipt():
    from core.calendar_private_links import feed_digest
    from fastapi import HTTPException
    for partial in (cal(ev("one", "Lesson", "20990105T160000")).replace("END:VCALENDAR", ""),
                    cal("BEGIN:VEVENT\r\nUID:test\r\n"), "not a calendar"):
        with pytest.raises(HTTPException):
            feed_digest(partial)

def test_logs_and_breadcrumbs_are_omitted_while_handling_a_credential():
    from core import monitoring
    from core.logging_config import request_path_var
    token = request_path_var.set(PATH + "/c/preview")
    try:
        assert monitoring._before_send_log({"body": LINK}, {}) is None
        assert monitoring._before_breadcrumb({"message": LINK}, {}) is None
    finally:
        request_path_var.reset(token)

def test_only_a_successful_preview_or_confirm_counts_as_use(client, linked, monkeypatch):
    from core import calendar_link_connections as connections
    clock = datetime(2026, 1, 10, tzinfo=timezone.utc)
    monkeypatch.setattr(connections, "_now", lambda: clock)
    cid = create(client)

    def deadline():
        return linked.calendar_link_connections.find_one({"id": cid})["expires_at"].replace(tzinfo=timezone.utc)

    assert deadline() == datetime(2027, 1, 10, tzinfo=timezone.utc)
    used = []
    original = connections.mark_used
    async def record_use(db, user, lease):
        used.append(lease.connection_id)
        return await original(db, user, lease)
    monkeypatch.setattr(connections, "mark_used", record_use)
    first = cal(ev("lesson", "Lesson Ada Lovelace", "20990105T160000"))
    changed = first.replace("Ada Lovelace", "Bea Smith")
    feeds(monkeypatch, first, changed, first)
    clock += timedelta(days=1)
    result = use(client, cid)
    assert result.status_code == 200
    assert used == [cid]
    assert deadline() == datetime(2027, 1, 11, tzinfo=timezone.utc)
    payload = {"receipt": result.json()["receipt"], "rows": [{"key": result.json()["rows"][0]["key"]}]}
    clock += timedelta(days=1)
    assert use(client, cid, "commit", **payload).status_code == 409
    assert used == [cid]
    assert deadline() == datetime(2027, 1, 11, tzinfo=timezone.utc)
    clock += timedelta(days=1)
    assert use(client, cid, "commit", **payload).status_code == 200
    assert used == [cid, cid]
    assert deadline() == datetime(2027, 1, 13, tzinfo=timezone.utc)


def test_replaced_link_refuses_old_confirmation_before_another_provider_fetch(client, linked, monkeypatch):
    cid = create(client)
    feeds(monkeypatch, cal())  # Only the preview should reach the provider.
    receipt = use(client, cid).json()["receipt"]
    replacement = client.put(f"{PATH}/{cid}", headers=h(), json={"url": LINK + "-replacement"})
    assert replacement.status_code == 200

    assert use(client, cid, "commit", receipt=receipt, rows=[]).status_code == 409
    row = linked.calendar_link_connections.find_one({"id": cid})
    assert len(row["fetches"]) == 1


def test_confirm_declares_training_write_after_both_feature_gates(app):
    from core import calendar_private_links as links

    route = next(r for r in app.routes if r.path == PATH + "/{connection_id}/commit")
    dependencies = [d.dependency for d in route.dependencies]
    capabilities = [getattr(call, "equinesync_capability", None) for call in dependencies]
    assert "training:write" in capabilities
    assert dependencies.index(links.require_enabled) < capabilities.index("training:write")


@pytest.mark.parametrize("has_receipt", [True, False], ids=["with-preview", "without-preview"])
def test_revoked_supplier_confirm_removes_connection_even_before_a_fetch(client, linked, monkeypatch, has_receipt):
    cid = create(client)
    feeds(monkeypatch, cal())
    receipt = use(client, cid).json()["receipt"] if has_receipt else None
    linked.users.update_one({"id": "trainer_cal"}, {"$set": {"role": "groom"}})
    assert use(client, cid, "commit", receipt=receipt, rows=[]).status_code in (403, 404)
    assert linked.calendar_link_connections.find_one({"id": cid}) is None


@pytest.mark.parametrize(("features", "who", "status", "expected"), [
    ("", "trainer_cal", 404, None),
    ("calendar_private_links", "trainer_cal", 404, None),
    ("calendar_import", "trainer_cal", 200, (True, False, True)),
    (BOTH, "manager_cal", 200, (True, True, True)),
    (BOTH, "groom_cal", 404, None),
    (BOTH, "owner", 200, (False, True, False)),
    ("calendar_import", "owner", 404, None),
])
def test_normal_lessons_screen_discovers_only_its_available_import_modes(client, db, monkeypatch, features, who, status, expected):
    from tests.test_calendar_import import ROLES
    if features == BOTH:
        monkeypatch.setenv(RETENTION, " YeS ")
    else:
        monkeypatch.delenv(RETENTION, raising=False)
    if who == "owner":
        monkeypatch.setitem(ROLES, who, "barn_owner")
        db.users.insert_one({"id": who, "email": "facility@example.test", "full_name": "Facility",
                             "role": "barn_owner", "barn_id": "barn_cal", "email_verified": True,
                             "account_status": "active", "role_status": "active", "minor_status": "adult"})
    monkeypatch.setenv("TRAINING_FEATURES", features)
    response = client.get("/api/calendar-import/availability", headers=h(who))
    assert response.status_code == status
    if expected:
        assert response.json() == {**dict(zip(("file_import", "private_links", "can_supply"), expected)),
                                   "can_select_trainer": who == "manager_cal"}


@pytest.mark.parametrize("change", ["barn_timezone", "rider", "lesson_horse", "training_horse"])
def test_signed_review_binds_barn_time_and_matches_even_if_the_client_omits_them(client, linked, monkeypatch, change):
    cid = create(client)
    story = (ev("session", "Schooling Apple", past_stamp(1)) if change == "training_horse" else
             ev("session", "Lesson Ada Lovelace on Apple", "20990105T160000", "DTSTART:20990105T160000"))
    feeds(monkeypatch, cal(story), cal(story))
    before = use(client, cid).json()
    if change == "barn_timezone":
        linked.barns.update_one({"id": "barn_cal"}, {"$set": {"timezone": "America/New_York"}})
    elif change == "rider":
        linked.riders.update_one({"id": "r_ada"}, {"$set": {"full_name": "Former Rider"}})
        linked.riders.update_one({"id": "r_bea"}, {"$set": {"full_name": "Ada Lovelace"}})
    else:
        linked.horses.update_one({"id": "h_apple"}, {"$set": {"name": "Former Horse"}})
        linked.horses.update_one({"id": "h_berry"}, {"$set": {"name": "Apple"}})
    result = use(client, cid, "commit", receipt=before["receipt"], rows=[{"key": before["rows"][0]["key"]}])
    assert result.status_code == 409
    assert "preview" in result.text.lower()
    assert linked.lessons.count_documents({}) == linked.training.count_documents({}) == 0


def test_file_confirm_accepts_deliberate_picks_but_rejects_a_changed_reviewed_match(client, linked):
    from tests.test_calendar_import_commit import commit
    text = cal(ev("a", "Lesson Ada Lovelace on Apple", "20990105T160000"))
    row = file_import.rows(client, text)[0]
    matched = dict(rider_id="r_ada", horse_id="h_apple", start=row["start"])
    pick = {"key": row["key"], "rider_id": "r_bea", "horse_id": None, "reviewed_match": matched}
    linked.horses.update_one({"id": "h_apple"}, {"$set": {"name": "Different"}})
    response = commit(client, text, [pick])
    assert response.status_code == 409
    assert linked.lessons.count_documents({}) == 0
    linked.horses.update_one({"id": "h_apple"}, {"$set": {"name": "Apple"}})
    response = commit(client, text, [pick])
    assert response.is_success, response.text
    lesson = linked.lessons.find_one({"calendar_event_key": row["key"]})
    assert lesson["rider_id"] == "r_bea" and lesson["horse_id"] is None


@pytest.mark.parametrize("source", ["file", "link"])
def test_preview_omits_retired_riders_and_blank_labels_without_hiding_current_matches(client, linked, monkeypatch, source):
    barn = file_import.BARN
    for collection, field, uid in ((linked.riders, "full_name", "r_blank"), (linked.horses, "name", "h_blank")):
        collection.insert_one({"id": uid, "barn_id": barn, field: " \t ", "minor_status": "adult"})
    # rider_access.is_live_record uses recorded retirement markers, not the event date.
    retired = [
        ("Deleted Flag", {"deleted": True}), ("Deleted Time", {"deleted_at": "2026-01-03"}),
        ("Archived Time", {"archived_at": "2026-01-03"}), ("Inactive Status", {"status": " Inactive "}),
        ("Archived Status", {"status": "archived"}), ("Deleted Status", {"status": "deleted"}),
    ]
    linked.riders.insert_many([
        {"id": f"r_retired_{i}", "barn_id": barn, "full_name": name, **fields}
        for i, (name, fields) in enumerate(retired)
    ])
    linked.riders.update_one({"id": "r_bea"}, {"$set": {
        "deleted": False, "deleted_at": "", "archived_at": None, "status": "",
    }})
    text = cal(
        ev("ready", "Lesson Bea Smith on Apple", "20990105T160000"),
        ev("unmatched", "Lesson " + " · ".join(name for name, _ in retired), "20990105T180000"),
    )
    review, confirm = review_and_confirm(client, monkeypatch, source, text)
    ready, unmatched = review["rows"]
    options = review["participant_options"]
    assert {p["id"] for p in options["riders"]} == {"r_ada", "r_ada2", "r_bea"}
    assert {p["id"] for p in options["horses"]} == {"h_apple", "h_berry"}
    assert (ready["status"], ready["rider_id"], ready["horses"]) == (
        "ready", "r_bea", [{"id": "h_apple", "name": "Apple"}],
    )
    assert unmatched["status"] == "needs_choice" and unmatched.get("rider_id") is None
    assert unmatched["riders"] == unmatched["horses"] == []
    response = confirm([{"key": ready["key"]}, {"key": unmatched["key"], "rider_id": "r_ada", "horse_id": None}])
    assert response.is_success, response.text
    assert response.json()["counts"] == {"created": 2}
    assert {r["calendar_uid"]: (r["rider_id"], r.get("horse_id")) for r in linked.lessons.find({})} == {
        "ready": ("r_bea", "h_apple"), "unmatched": ("r_ada", None),
    }


@pytest.mark.parametrize("source", ["file", "link"])
def test_manual_choices_are_rechecked_when_rider_retires_or_a_label_becomes_blank(client, linked, monkeypatch, source):
    text = cal(ev("retired", "Lesson", "20990105T150000"),
               ev("blank-rider", "Lesson", "20990105T160000"),
               ev("blank-horse", "Lesson", "20990105T170000"),
               ev("valid", "Lesson Ada Lovelace on Apple", "20990105T180000"))
    review, confirm = review_and_confirm(client, monkeypatch, source, text)
    retired, blank_rider, blank_horse, valid = review["rows"]
    assert all(r["status"] == "needs_choice" and r["riders"] == r["horses"] == []
               for r in (retired, blank_rider, blank_horse))
    options = review["participant_options"]
    assert {"r_bea", "r_ada2"} <= {p["id"] for p in options["riders"]}
    assert "h_berry" in {p["id"] for p in options["horses"]}
    linked.riders.update_one({"id": "r_bea"}, {"$set": {"archived_at": "2026-01-03"}})
    linked.riders.update_one({"id": "r_ada2"}, {"$set": {"full_name": " \t "}})
    linked.horses.update_one({"id": "h_berry"}, {"$set": {"name": " \t "}})
    response = confirm([
        {"key": retired["key"], "rider_id": "r_bea"},
        {"key": blank_rider["key"], "rider_id": "r_ada2"},
        {"key": blank_horse["key"], "rider_id": "r_ada", "horse_id": "h_berry"},
        {"key": valid["key"]},
    ])
    assert response.is_success, response.text
    assert response.json()["counts"] == {"needs_choice": 3, "created": 1}
    assert list(linked.lessons.find({}, {"_id": 0, "calendar_uid": 1, "rider_id": 1, "horse_id": 1})) == [
        {"calendar_uid": "valid", "rider_id": "r_ada", "horse_id": "h_apple"},
    ]


@pytest.mark.parametrize("source", ["file", "link"])
def test_inferred_rider_retirement_requires_a_fresh_review_even_with_an_eligible_override(client, linked, monkeypatch, source):
    text = cal(ev("inferred", "Lesson Ada Lovelace", "20990105T160000"))
    review, confirm = review_and_confirm(client, monkeypatch, source, text)
    row, = review["rows"]
    assert row["rider_id"] == "r_ada"
    linked.riders.update_one({"id": "r_ada"}, {"$set": {"archived_at": "2026-01-03"}})
    pick = {"key": row["key"], "rider_id": "r_bea"}
    if source == "file":
        pick["reviewed_match"] = {"rider_id": "r_ada", "horse_id": None, "start": row["start"]}
    # The private receipt independently binds the former inference, even without reviewed_match in the pick.
    response = confirm([pick])
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "calendar_preview_required"
    assert linked.lessons.count_documents({}) == 0


def test_both_previews_offer_only_eligible_participants_beyond_the_lessons_page(client, linked, monkeypatch):
    from core import horse_ledger_grants as hlg
    from tests.test_calendar_import_commit import commit

    barn, viewer, trainer = file_import.BARN, "manager_cal", "trainer_two"
    for collection, field, prefix in ((linked.riders, "full_name", "r"), (linked.horses, "name", "h")):
        collection.insert_many([
            {"id": f"{prefix}_page_{i:03d}", "barn_id": barn, field: f"Page {i:03d}",
             "minor_status": "adult", "created_at": "2026-01-02"}
            for i in range(500)
        ])

    rider_names = {"r_z_inferred": "Zoe North", "r_z_a": "Zoe West", "r_z_b": "Zoe West"}
    horse_names = {"h_z_inferred": "Zinnia", "h_z_a": "Zephyr", "h_z_b": "Zephyr"}
    linked.riders.insert_many([
        {"id": uid, "barn_id": barn, "full_name": name, "minor_status": "adult", "created_at": "2026-01-01"}
        for uid, name in rider_names.items()
    ] + [{"id": "r_z_other", "barn_id": "another_barn", "full_name": "Zoe North"}])
    excluded_horses = [
        {"id": "h_z_other", "barn_id": "another_barn"},
        {"id": "h_z_inactive", "status": "inactive"},
        {"id": "h_z_merged", "lifecycle_state": "merged"},
        {"id": "h_z_deleted", "deleted_at": "2026-01-03"},
        {"id": "h_z_trainer_blocked", hlg.REMOVED_FIELD: [trainer]},
        {"id": "h_z_viewer_blocked", hlg.REMOVED_FIELD: [viewer]},
    ]
    linked.horses.insert_many([
        {"id": uid, "barn_id": barn, "name": name, "created_at": "2026-01-01"}
        for uid, name in horse_names.items()
    ] + [{"barn_id": barn, "name": "Zinnia", "owner_id": "other_owner", **horse} for horse in excluded_horses])

    cid = create(client, who=viewer, trainer=trainer)
    for source, day in (("file", "20990105"), ("link", "20990106")):
        text = cal(ev(f"{source}-inferred", "Lesson Zoe North on Zinnia", day + "T160000"),
                   ev(f"{source}-ambiguous", "Lesson Zoe West on Zephyr", day + "T180000"))
        if source == "link":
            feeds(monkeypatch, text, text)
            preview = use(client, cid, who=viewer)
        else:
            preview = file_import.preview(client, text, user=viewer, trainer_user_id=trainer)
        assert preview.is_success, preview.text
        data = preview.json()
        inferred, ambiguous = data["rows"]
        assert (inferred["status"], inferred["rider_id"], inferred["horses"]) == (
            "ready", "r_z_inferred", [{"id": "h_z_inferred", "name": "Zinnia"}],
        )
        assert ambiguous["status"] == "needs_choice"
        assert {item["id"] for item in ambiguous["riders"]} == {"r_z_a", "r_z_b"}
        assert {item["id"] for item in ambiguous["horses"]} == {"h_z_a", "h_z_b"}

        choices = data["participant_options"]
        assert set(choices) == {"riders", "horses"}
        for kind, prefix, late_names, existing in (
            ("riders", "r", rider_names, {"r_ada", "r_ada2", "r_bea"}),
            ("horses", "h", horse_names, {"h_apple", "h_berry"}),
        ):
            assert all(set(item) == {"id", "name"} for item in choices[kind])
            by_id = {item["id"]: item["name"] for item in choices[kind]}
            assert set(by_id) == existing | late_names.keys() | {f"{prefix}_page_{i:03d}" for i in range(500)}
            assert {uid: by_id[uid] for uid in late_names} == late_names

        picks = []
        for row, baseline_rider, baseline_horse, rider_id, horse_id in (
            (inferred, "r_z_inferred", "h_z_inferred", "r_z_inferred", "h_z_inferred"),
            (ambiguous, None, None, "r_z_b", "h_z_b"),
        ):
            picks.append({"key": row["key"], "rider_id": rider_id, "horse_id": horse_id,
                          "reviewed_match": {"start": row["start"], "rider_id": baseline_rider, "horse_id": baseline_horse}})
        result = (use(client, cid, "commit", who=viewer, receipt=data["receipt"], rows=picks) if source == "link"
                  else commit(client, text, picks, user=viewer, trainer_user_id=trainer))
        assert result.is_success, result.text
        assert result.json()["counts"] == {"created": 2}
        saved = {row["calendar_event_key"]: (row["rider_id"], row["horse_id"]) for row in linked.lessons.find(
            {"calendar_event_key": {"$in": [pick["key"] for pick in picks]}, "trainer_id": trainer},
        )}
        assert saved == {pick["key"]: (pick["rider_id"], pick["horse_id"]) for pick in picks}


def test_disconnect_after_completed_import_preserves_response_and_audit(client, linked, monkeypatch):
    from core import calendar_link_connections as connections
    cid = create(client)
    story = cal(ev("lesson", "Lesson Ada Lovelace", "20990105T160000"))
    feeds(monkeypatch, story, story)
    before = use(client, cid).json()
    original = connections.mark_used

    async def disconnect_then_mark(db, user, lease):
        await connections.disconnect(db, user, lease.connection_id)
        return await original(db, user, lease)

    monkeypatch.setattr(connections, "mark_used", disconnect_then_mark)
    result = use(client, cid, "commit", receipt=before["receipt"], rows=[{"key": before["rows"][0]["key"]}])
    assert result.status_code == 200, result.text
    assert result.json()["counts"] == {"created": 1}
    assert linked.lessons.count_documents({"calendar_connection_id": cid}) == 1
    assert linked.calendar_link_connections.find_one({"id": cid}) is None
    audit = linked.audit_log.find_one({"action": "calendar_import.committed"})
    assert audit["status_code"] == 200 and audit["outcome"] == "success"


@pytest.mark.parametrize("source", ["file", "link"])
@pytest.mark.parametrize("kind", ["lesson", "past_training"])
def test_only_an_unstamped_occupied_event_can_offer_another_participant(client, linked, monkeypatch, source, kind):
    from tests.test_calendar_import_commit import commit

    if kind == "lesson":
        event = ev("occupied", "Lesson Ada Lovelace", "20990105T160000")
        existing = client.post("/api/lessons", headers=h(), json={
            "rider_id": "r_ada", "start_time": "2099-01-05T22:00:00Z",
        })
        collection, field, alternative, other = linked.lessons, "rider_id", "r_bea", "r_ada2"
    else:
        stamp = past_stamp(3)
        event = ev("occupied", "Schooling Apple", stamp)
        linked.horses.insert_one({"id": "h_clover", "barn_id": file_import.BARN, "name": "Clover"})
        existing = client.post("/api/training", headers=h(), json={
            "horse_id": "h_apple", "date": f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}",
        })
        collection, field, alternative, other = linked.training, "horse_id", "h_berry", "h_clover"
    assert existing.is_success, existing.text
    text = cal(event)

    if source == "link":
        cid = create(client)
        feeds(monkeypatch, text, text, text, text)

    def preview():
        response = use(client, cid) if source == "link" else file_import.preview(client, text)
        assert response.is_success, response.text
        return response.json()

    def confirm(review, participant):
        pick = {"key": review["rows"][0]["key"], field: participant}
        response = (use(client, cid, "commit", receipt=review["receipt"], rows=[pick]) if source == "link"
                    else commit(client, text, [pick]))
        assert response.is_success, response.text
        result, = response.json()["results"]
        return result["status"]

    before = preview()
    row, = before["rows"]
    assert row["status"] == "already_here" and row["can_choose_another_participant"] is True
    assert confirm(before, alternative) == "created"

    after = preview()
    row, = after["rows"]
    assert row["status"] == "already_here" and row.get("can_choose_another_participant", False) is False
    assert confirm(after, other) == "already_here"
    saved, = collection.find({"calendar_event_key": row["key"]})
    assert saved[field] == alternative


@pytest.mark.parametrize(("kind", "change"), [
    ("lesson", None), ("past_training", None), ("lesson", "rider"), ("past_training", "horse"), ("lesson", "start"),
])
def test_link_review_when_an_unselected_event_was_independently_imported(client, linked, monkeypatch, kind, change):
    from tests.test_calendar_import_commit import ok_commit

    first_event = (ev("unselected", "Schooling Apple", past_stamp(3)) if kind == "past_training" else
                   ev("unselected", "Lesson Ada Lovelace", "20990105T160000"))
    remaining_event = ev("selected", "Lesson Ada King", "20990106T160000")
    original = cal(first_event, remaining_event)
    updated = original.replace("20990105T160000", "20990105T163000") if change == "start" else original
    cid = create(client)
    feeds(monkeypatch, original, updated)
    response = use(client, cid)
    assert response.is_success, response.text
    review = response.json()
    unselected, selected = review["rows"]

    # Independently import just the other event through the file path, with an explicit override.
    override = {"horse_id": "h_berry"} if kind == "past_training" else {"rider_id": "r_bea"}
    key = unselected["key"]
    assert ok_commit(client, cal(first_event), [{"key": key, **override}])[key]["status"] == "created"
    if change == "rider":
        linked.riders.update_one({"id": "r_ada"}, {"$set": {"full_name": "Former Rider"}})
        linked.riders.update_one({"id": "r_bea"}, {"$set": {"full_name": "Ada Lovelace"}})
    if change == "horse":
        linked.horses.update_one({"id": "h_apple"}, {"$set": {"name": "Former Horse"}})
        linked.horses.update_one({"id": "h_berry"}, {"$set": {"name": "Apple"}})

    result = use(client, cid, "commit", receipt=review["receipt"], rows=[{"key": selected["key"]}])
    if change is None:
        assert result.is_success, result.text
        assert result.json()["counts"] == {"created": 1}
        assert linked.lessons.count_documents({"calendar_event_key": selected["key"], "calendar_connection_id": cid}) == 1
    else:
        assert result.status_code == 409
        assert linked.lessons.count_documents({"calendar_event_key": selected["key"]}) == 0


def test_same_label_connections_keep_their_public_ids_through_replace_confirm_and_disconnect(client, linked, monkeypatch):
    from core import calendar_link_fetch

    second_url, replacement_url = LINK + "-second", LINK + "-replacement"
    first = create(client)
    saved = client.post(PATH, headers=h(), json={"trainer_user_id": "trainer_cal", "url": second_url})
    assert saved.is_success, saved.text
    second = saved.json()["id"]
    assert first != second
    stored = linked.calendar_link_connections.find_one({"id": first})
    # Keep exactly the original persisted fields on one row, including its authenticated envelope.
    legacy_fields = {"_id", "id", "revision", "barn_id", "trainer_user_id", "supplier_user_id", "status",
                     "last_fetched_at", "fetches", "created_at", "expires_at", "envelope"}
    linked.calendar_link_connections.replace_one({"id": first}, {k: stored[k] for k in legacy_fields})

    listing = client.get(PATH, headers=h())
    assert listing.is_success, listing.text
    before = {row["id"]: row for row in listing.json()["connections"]}
    assert set(before) == {first, second}
    assert before[second] == saved.json()
    for row in before.values():
        assert row["supplier_user_id"] == row["trainer_user_id"] == "trainer_cal"

    event = cal(ev("legacy-feed", "Lesson Ada Lovelace", "20990105T160000"))
    fetched = []

    async def fetch(url):
        fetched.append(url)
        assert url in (LINK, replacement_url)
        return event

    monkeypatch.setattr(calendar_link_fetch, "fetch_calendar", fetch)
    preview = use(client, first)
    assert preview.is_success, preview.text
    review = preview.json()
    payload = {"receipt": review["receipt"], "rows": [{"key": review["rows"][0]["key"]}]}
    assert use(client, second, "commit", **payload).status_code == 409

    replacement = client.put(f"{PATH}/{first}", headers=h(), json={"url": replacement_url})
    assert replacement.is_success and replacement.json()["id"] == first
    assert use(client, first, "commit", **payload).status_code == 409

    preview = use(client, first)
    assert preview.is_success, preview.text
    confirmed = use(client, first, "commit", **{**payload, "receipt": preview.json()["receipt"]})
    assert confirmed.is_success and confirmed.json()["counts"] == {"created": 1}
    assert fetched == [LINK, replacement_url, replacement_url]
    assert linked.lessons.count_documents({"calendar_connection_id": first}) == 1
    assert linked.lessons.count_documents({"calendar_connection_id": second}) == 0

    assert client.delete(f"{PATH}/{second}", headers=h()).is_success
    remaining = client.get(PATH, headers=h())
    assert remaining.is_success
    assert [row["id"] for row in remaining.json()["connections"]] == [first]
    for response in (saved, listing, replacement, preview, confirmed, remaining):
        assert "synthetic-cal-token" not in response.text


TRAINER_OPTIONS = "/api/calendar-import/trainer-options"


@pytest.mark.parametrize("who,retirement", [
    pytest.param("manager_cal", {"role_status": "suspended"}, id="manager-suspended-role"),
    pytest.param("manager_cal", {"account_status": "closed"}, id="manager-closed-account"),
    pytest.param("manager_cal", {"status": "suspended"}, id="manager-legacy-suspension"),
    pytest.param("manager_cal", {"status": "disabled"}, id="manager-legacy-disablement"),
    pytest.param("trainer_cal", {"role_status": "suspended"}, id="trainer-suspended-role"),
])
def test_file_import_rechecks_current_actor_like_private_links(client, linked, app, monkeypatch, who, retirement):
    from core.auth import get_current_user
    from tests.test_calendar_import_commit import commit

    trainer = "trainer_two" if who == "manager_cal" else who
    # Both missing and empty statuses are current for these legacy accounts.
    linked.users.update_one({"id": who}, {"$unset": {"role_status": ""}, "$set": {"account_status": ""}})
    text = cal(ev("lesson", "Lesson Ada Lovelace", "20990105T160000"))
    cid = create(client, who=who, trainer=trainer)
    feeds(monkeypatch, text)
    link = use(client, cid, who=who)
    assert link.is_success, link.text
    row = file_import.one(client, text, user=who, trainer_user_id=trainer)
    if who == "manager_cal":
        options = client.get(TRAINER_OPTIONS, headers=h(who))
        assert options.is_success and {p["id"] for p in options.json()["trainers"]} == {"trainer_cal", "trainer_two"}
    stale = linked.users.find_one({"id": who}, {"_id": 0})
    linked.users.update_one({"id": who}, {"$set": retirement})

    assert client.post(PATH, headers=h(who), json={"trainer_user_id": trainer, "url": LINK}).status_code == 403
    assert file_import.preview(client, text, user=who, trainer_user_id=trainer).status_code == 403
    if who == "manager_cal":
        assert client.get(TRAINER_OPTIONS, headers=h(who)).status_code == 403

    async def previously_authenticated():
        return dict(stale)

    # Only the request identity is stale. Commit sees the real, changed user row.
    monkeypatch.setitem(app.dependency_overrides, get_current_user, previously_authenticated)
    picks = [{"key": row["key"]}]
    assert use(client, cid, "commit", who=who, receipt=link.json()["receipt"], rows=picks).status_code in (403, 404)
    assert commit(client, text, picks, user=who, trainer_user_id=trainer).status_code == 403
    assert linked.lessons.count_documents({}) == 0


def test_visiting_manager_authority_uses_the_active_membership_and_ends_with_it(client, linked, app, monkeypatch):
    from core.auth import get_current_user

    barn, visitor, target = file_import.BARN, "manager_cal", "trainer_two"
    linked.barns.insert_one({"id": "away", "name": "Away Barn", "status": "active"})
    linked.users.update_one({"id": visitor}, {"$set": {"barn_id": "away", "role": "groom"}})
    membership = {"id": "manager-visit", "user_id": visitor, "barn_id": barn, "account_id": barn,
                  "account_type": "facility", "membership_status": "active", "source": "invite", "role": "barn_manager"}
    linked.account_memberships.insert_one(membership)
    headers = {**h(visitor), "X-Active-Barn": barn}
    text = cal(ev("visit", "Lesson Ada Lovelace", "20990105T160000"))
    body = {"ics": text, "trainer_user_id": target}
    assert client.get(TRAINER_OPTIONS, headers=h(visitor)).status_code == 403
    options = client.get(TRAINER_OPTIONS, headers=headers)
    assert options.is_success, options.text
    assert {p["id"] for p in options.json()["trainers"]} == {"trainer_cal", target}
    assert all(set(p) == {"id", "full_name"} for p in options.json()["trainers"])
    response = client.post("/api/calendar-import/preview", headers=headers, json=body)
    assert response.is_success, response.text
    row, = response.json()["rows"]
    connection = client.post(PATH, headers=headers, json={"trainer_user_id": target, "url": LINK})
    assert connection.is_success, connection.text
    path = f"{PATH}/{connection.json()['id']}"
    feeds(monkeypatch, text)
    link = client.post(path + "/preview", headers=headers, json={})
    assert link.is_success, link.text

    stale = linked.users.find_one({"id": visitor}, {"_id": 0})
    stale.update(barn_id=barn, role="barn_manager", home_barn_id="away", home_role="groom",
                 active_membership_id=membership["id"])
    linked.account_memberships.update_one({"id": membership["id"]}, {"$set": {"membership_status": "ended"}})

    async def previously_authenticated_visit():
        return dict(stale)

    monkeypatch.setitem(app.dependency_overrides, get_current_user, previously_authenticated_visit)
    picks = [{"key": row["key"]}]
    assert client.get(TRAINER_OPTIONS, headers=headers).status_code == 403
    assert client.post("/api/calendar-import/commit", headers=headers, json={**body, "rows": picks}).status_code == 403
    assert client.post(path + "/commit", headers=headers,
                       json={"receipt": link.json()["receipt"], "rows": picks}).status_code in (403, 404)
    assert linked.lessons.count_documents({}) == 0


@pytest.mark.parametrize("change", [
    pytest.param({"account_status": "closed"}, id="closed-account"),
    pytest.param({"role": "barn_manager"}, id="manager-is-not-a-trainer-target"),
])
def test_manager_needs_a_current_trainer_target_for_file_and_saved_link(client, linked, monkeypatch, change):
    from tests.test_calendar_import_commit import commit

    manager, trainer = "manager_cal", "trainer_two"
    text = cal(ev("lesson", "Lesson Ada Lovelace", "20990105T160000"))
    row = file_import.one(client, text, user=manager, trainer_user_id=trainer)
    cid = create(client, who=manager, trainer=trainer)
    feeds(monkeypatch, text, text)
    review = use(client, cid, who=manager)
    assert review.is_success, review.text
    linked.users.update_one({"id": trainer}, {"$set": change})
    response = client.get(TRAINER_OPTIONS, headers=h(manager))
    assert response.is_success and {p["id"] for p in response.json()["trainers"]} == {"trainer_cal"}
    picks = [{"key": row["key"]}]
    assert (
        file_import.preview(client, text, user=manager, trainer_user_id=trainer).status_code,
        commit(client, text, picks, user=manager, trainer_user_id=trainer).status_code,
        client.post(PATH, headers=h(manager), json={"trainer_user_id": trainer, "url": LINK}).status_code,
        use(client, cid, "commit", who=manager, receipt=review.json()["receipt"], rows=picks).status_code,
    ) == (422, 422, 422, 404)
    assert client.get(PATH, headers=h(manager)).json()["connections"] == []
    assert linked.calendar_link_connections.find_one({"id": cid}) is None
    assert linked.lessons.count_documents({}) == 0


def test_manager_calendar_trainer_options_follow_writer_eligibility_past_500(client, linked, monkeypatch):
    from tests.test_calendar_import_commit import ok_commit

    barn = file_import.BARN

    def account(uid, name, home, role, **extra):
        return {"id": uid, "email": f"{uid}@example.test", "full_name": name, "barn_id": home,
                "role": role, "account_status": "active", "role_status": "active", **extra}

    home = [account(f"trainer_{i:03d}", f"Trainer {i:03d}", barn, "trainer") for i in range(501)]
    linked.barns.insert_one({"id": "away", "name": "Away Barn", "status": "active"})
    linked.users.insert_many([*home, account("visitor", "Visiting Trainer", "away", "groom"),
                              account("suspended", "Suspended Trainer", "away", "trainer", role_status="suspended"),
                              account("first_role_groom", "First Role Groom", "away", "trainer"),
                              account("other_barn", "Other Barn Trainer", "away", "trainer")])

    def membership(uid, role):
        return {"id": f"{uid}_{role}", "user_id": uid, "barn_id": barn, "account_id": barn,
                "account_type": "facility", "membership_status": "active", "source": "invite", "role": role}

    linked.account_memberships.insert_many([
        membership("visitor", "trainer"), membership("suspended", "trainer"),
        membership("first_role_groom", "groom"), membership("first_role_groom", "trainer"),
    ])
    manager = h("manager_cal")
    response = client.get(TRAINER_OPTIONS, headers=manager)
    assert response.is_success, response.text
    options = response.json()["trainers"]
    assert all(set(option) == {"id", "full_name"} for option in options)
    assert len(options) == 504
    assert {option["id"] for option in options} == {
        "trainer_cal", "trainer_two", "visitor", *(row["id"] for row in home),
    }
    assert {"id": "visitor", "full_name": "Visiting Trainer"} in options
    for who in ("trainer_cal", "groom_cal"):
        assert client.get(TRAINER_OPTIONS, headers=h(who)).status_code == 403

    file_text = cal(ev("visitor-file", "Lesson Ada Lovelace", "20990105T160000"))
    row, = file_import.rows(client, file_text, user="manager_cal", trainer_user_id="visitor")
    result = ok_commit(client, file_text, [{"key": row["key"]}], user="manager_cal", trainer_user_id="visitor")
    assert result[row["key"]]["status"] == "created"

    cid = create(client, who="manager_cal", trainer="visitor")
    link_text = cal(ev("visitor-link", "Lesson Ada King", "20990106T160000"))
    feeds(monkeypatch, link_text, link_text)
    preview = use(client, cid, who="manager_cal")
    assert preview.is_success, preview.text
    review = preview.json()
    row, = review["rows"]
    result = use(client, cid, "commit", who="manager_cal", receipt=review["receipt"], rows=[{"key": row["key"]}])
    assert result.is_success and result.json()["counts"] == {"created": 1}
    assert linked.lessons.count_documents({"trainer_id": "visitor"}) == 2

    monkeypatch.setenv("TRAINING_FEATURES", "lessons,programs,calendar_import")
    assert client.get(TRAINER_OPTIONS, headers=manager).is_success
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,programs,calendar_private_links")
    assert client.get(TRAINER_OPTIONS, headers=manager).status_code == 404
