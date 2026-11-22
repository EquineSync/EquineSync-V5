"""Issue #1589. Real importer and database; calendar providers are simulated at the fetch boundary."""
import base64
import json
import os

import pytest

from tests import test_calendar_import as file_import
from tests.test_calendar_import import cal, ev, h, past_stamp

db = file_import.db  # reuse the same barn, trainers and import window as the file path

PATH = "/api/calendar-import/connections"
LINK = "https://calendar.example.test/private/synthetic-cal-token"
BOTH = "lessons,programs,calendar_import,calendar_private_links"


@pytest.fixture
def linked(db, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", BOTH)
    monkeypatch.setenv("CALENDAR_LINK_ACTIVE_KEY_ID", "test")
    monkeypatch.setenv("CALENDAR_LINK_KEYRING_JSON", json.dumps({"test": base64.b64encode(os.urandom(32)).decode()}))
    return db


def create(client, who="trainer_cal", trainer="trainer_cal"):
    response = client.post(PATH, headers=h(who), json={"trainer_user_id": trainer, "url": LINK})
    assert response.is_success, response.text
    assert "/private/synthetic-cal-token" not in response.text
    return response.json()["id"]


def use(client, cid, verb="preview", **params):
    return client.post(f"{PATH}/{cid}/{verb}", headers=h(), json=params)


def feeds(monkeypatch, *items):
    from core import calendar_link_fetch
    items = iter(items)

    async def fetch(url):
        assert url == LINK
        return next(items)

    monkeypatch.setattr(calendar_link_fetch, "fetch_calendar", fetch)


@pytest.mark.parametrize("tokens", ["", "calendar_import", "calendar_private_links"])
def test_private_links_require_both_switches(client, db, monkeypatch, tokens):
    monkeypatch.setenv("TRAINING_FEATURES", tokens)
    for method, suffix in [("get", ""), ("post", ""), ("put", "/c"), ("delete", "/c"),
                           ("post", "/c/preview"), ("post", "/c/commit")]:
        assert client.request(method, PATH + suffix, headers=h(), json={}).status_code == 404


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
    cid = create(client)
    used = []
    original = connections.mark_used
    async def record_use(db, user, lease):
        used.append(lease.connection_id)
        return await original(db, user, lease)
    monkeypatch.setattr(connections, "mark_used", record_use)
    first = cal(ev("lesson", "Lesson Ada Lovelace", "20990105T160000"))
    changed = first.replace("Ada Lovelace", "Bea Smith")
    feeds(monkeypatch, first, changed, first)
    result = use(client, cid)
    assert result.status_code == 200
    assert used == [cid]
    payload = {"receipt": result.json()["receipt"], "rows": [{"key": result.json()["rows"][0]["key"]}]}
    assert use(client, cid, "commit", **payload).status_code == 409
    assert used == [cid]
    assert use(client, cid, "commit", **payload).status_code == 200
    assert used == [cid, cid]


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
