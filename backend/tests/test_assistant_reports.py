"""Report This Answer: the reports it stores, who reads them, and how they leave (FD-2026-12-18-01, step 1d).

routes/assistant_chat takes a reported answer at POST /api/assistant/chat/reports and core/assistant/reports stores
it. Decided for step 1d: the server keeps no copy of any answer, so a report holds the conversation and the answer as
the reporter's screen sent them, capped and labelled as the reporter's copy, with the reporter and the barn or private
workspace, and nothing from the provider. So:

* the route is behind the chat's switch, guard, asker and payer; it stores exactly that row, spends no question and
  sends nothing; a body past its caps, or not shaped as a conversation that ends with the question answered, is a 422;
  a person's reports a day are capped;
* platform staff read the reports at GET /api/admin/assistant/reports, newest first, a page at a time, on a privileged
  session, each read audited before anything is shown;
* the person's own reports are in their export and leave with their account; the retention job removes every report
  30 days after it was sent, and a legal hold keeps what it covers.

The route tests run the real app; the lifecycle tests run against a database of their own (test_assistant_counts_
lifecycle's ``on_mongo``). Real MongoDB.
"""
from __future__ import annotations

import csv
import logging
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from core import account_lifecycle as al
from core import retention
from core.assistant import counters, reports
from core.assistant.access import NOT_AVAILABLE
from core.audit import _MAX_LIST, PLATFORM_AUDIT_BARN_ID
from core.auth import create_token
from routes import assistant_chat
from privileged_session_support import establish_privileged_session
from test_assistant_chat import (BARN, DAY, NOW, OTHER_BARN, _bearer, _member, _person, _private_account,
                                 _sign_up_barn, barn, counts, model)  # noqa: F401 - barn and model are fixtures
from test_assistant_counts_lifecycle import ASKER, PEER, PLATFORM, audited, on_mongo  # noqa: F401 - fixtures

URL = "/api/assistant/chat/reports"
STAFF_URL = "/api/admin/assistant/reports"
CONVERSATION = [{"role": "user", "text": "What does Hay eat?"}, {"role": "assistant", "text": "Two flakes."},
                {"role": "user", "text": "And at night?"}]
ANSWER = "Three flakes and a bucket of warm water."
BODY = {"conversation": CONVERSATION, "answer": ANSWER}


def send(client, body=None, *, uid="manager", role="barn_manager", barn_id=BARN, headers=None):
    sent = {"Authorization": _bearer(uid, role, barn_id), **(headers or {})}
    return client.post(URL, json=BODY if body is None else body, headers=sent)


def stored(db):
    return list(db[reports.COLLECTION].find({}, {"_id": 0}).sort("created_at", 1))


def at(monkeypatch, when):
    monkeypatch.setattr(counters, "now_utc", lambda: when)


# --- the route ------------------------------------------------------------------------------------------------------

def test_with_the_switch_off_neither_route_is_found(client, barn, model, monkeypatch):
    monkeypatch.setenv("AI_FEATURES", "lane_registry")
    assert client.post(URL, json=BODY).status_code == 404
    assert send(client).status_code == 404
    staff, _ = _staff(barn)
    assert client.get(STAFF_URL, headers=staff).status_code == 404
    assert stored(barn) == []


def test_a_report_is_stored_as_the_reporters_copy_and_spends_nothing(client, barn, model):
    """The row holds the conversation and the answer as sent, the note trimmed, the reporter, the barn, the day and the
    time, labelled as the reporter's copy, and nothing else: no provider id. No question is counted, nothing is sent."""
    sent = send(client, {**BODY, "note": "  It said three flakes.  "})
    assert sent.status_code == 201, sent.text
    assert sent.headers["cache-control"] == "no-store, private"
    [row] = stored(barn)
    assert sent.json() == {"id": row["id"], "created_at": row["created_at"]}
    assert row == {"id": row["id"], "user_id": "manager", "barn_id": BARN, "day": DAY, "created_at": NOW.isoformat(),
                   "whose_copy": reports.WHOSE_COPY, "conversation": CONVERSATION, "answer": ANSWER,
                   "note": "It said three flakes."}
    assert counts(barn) == {} and model.requests == []
    blank = send(client, {**BODY, "note": "   "})
    assert blank.status_code == 201, blank.text
    # Found by its id: the two reports share the pinned clock's time, so their order in ``stored`` is by chance.
    second = barn[reports.COLLECTION].find_one({"id": blank.json()["id"]})
    assert second is not None and "note" not in second


def test_a_report_goes_with_the_barn_the_request_is_in(client, barn, model):
    """X-Active-Barn naming a barn the person holds a membership in: the report is that barn's, as the question is."""
    person = _private_account(barn, "solo_reporter", "trainer")
    barn.account_memberships.insert_one({"id": "m_solo_r", "user_id": "solo_reporter", "barn_id": OTHER_BARN,
                                         "role": "trainer", "role_status": "active",
                                         "membership_status": "active", "account_type": "facility"})
    sent = send(client, uid="solo_reporter", role="trainer", barn_id=person["barn_id"],
                headers={"X-Active-Barn": OTHER_BARN})
    assert sent.status_code == 201, sent.text
    assert [(r["user_id"], r["barn_id"]) for r in stored(barn)] == [("solo_reporter", OTHER_BARN)]


LONG = assistant_chat.REPORT_MAX_TURN_CHARS


@pytest.mark.parametrize("body", [
    {"conversation": [], "answer": ANSWER},
    {"conversation": [{"role": "assistant", "text": "Hello."}, *CONVERSATION], "answer": ANSWER},
    {"conversation": CONVERSATION[:2], "answer": ANSWER},
    {"conversation": [{"role": "user", "text": "Q"}] * (assistant_chat.REPORT_MAX_TURNS + 1), "answer": ANSWER},
    {"conversation": [{"role": "user", "text": "x" * (LONG + 1)}], "answer": ANSWER},
    {"conversation": [{"role": "user", "text": "Q"}], "answer": "x" * (LONG + 1)},
    {"conversation": [{"role": "user", "text": "x" * LONG}, {"role": "user", "text": "x" * LONG}],
     "answer": "x" * (assistant_chat.REPORT_MAX_CHARS - 2 * LONG + 1)},
    {"conversation": CONVERSATION, "answer": "   "},
    {"conversation": [{"role": "user", "text": "  "}], "answer": ANSWER},
    {"conversation": CONVERSATION, "answer": ANSWER, "note": "x" * (assistant_chat.REPORT_MAX_NOTE_CHARS + 1)},
    {"conversation": CONVERSATION, "answer": ANSWER, "sources": []},
    {"conversation": [{"role": "user", "text": "Q", "id": "msg_1"}], "answer": ANSWER},
    {"conversation": [{"role": "tool", "text": "Q"}], "answer": ANSWER},
], ids=["no-conversation", "starts-with-the-answer", "ends-with-an-answer", "too-many-turns", "a-turn-too-long",
        "the-answer-too-long", "too-long-in-all", "a-blank-answer", "a-blank-turn", "the-note-too-long",
        "a-field-it-does-not-take", "a-turn-field-it-does-not-take", "another-role"])
def test_a_body_the_route_does_not_take_is_a_422_and_nothing_is_stored(client, barn, model, body):
    refused = send(client, body)
    assert refused.status_code == 422, refused.text
    assert stored(barn) == []


def test_a_report_at_every_cap_is_taken(client, barn, model):
    turns = [{"role": "user", "text": "x" * LONG}, {"role": "user", "text": "x" * assistant_chat.MAX_QUESTION_CHARS}]
    body = {"conversation": turns, "answer": "y" * LONG, "note": "n" * assistant_chat.REPORT_MAX_NOTE_CHARS}
    assert sum(len(t["text"]) for t in turns) + LONG == assistant_chat.REPORT_MAX_CHARS
    assert send(client, body).status_code == 201
    many = [{"role": "user", "text": "Q"}] * assistant_chat.REPORT_MAX_TURNS
    assert send(client, {"conversation": many, "answer": ANSWER}).status_code == 201
    assert len(stored(barn)) == 2


def test_who_may_not_ask_may_not_report(client, isolated_app_database, model, monkeypatch):
    """The chat's own checks: a role that may not ask, and a member of a barn that never paid, are refused with the
    chat's answers, and nothing is stored."""
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Assistant 1d", "status": "active", "timezone": "America/Denver"})
    db.users.insert_one(_person("rider_account", "rider"))
    refused = send(client, uid="rider_account", role="rider")
    assert (refused.status_code, refused.json()["detail"]) == (403, NOT_AVAILABLE), refused.text
    _owner, barn_id, _clock = _sign_up_barn(client, db, monkeypatch, "never-paid")
    member = _member(db, barn_id, "trainer")
    refused = client.post(URL, json=BODY, headers=member)
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"] == assistant_chat.UNPAID_BARN
    assert stored(db) == []


def test_a_persons_reports_a_day_are_capped(client, barn, model, monkeypatch):
    """REPORTS_PER_DAY a person a UTC day; the next is a 429 with the reset time. Another person's day is their own, and
    the next day starts again."""
    barn.users.insert_one(_person("trainer_peer", "trainer"))
    for _ in range(reports.REPORTS_PER_DAY):
        assert send(client).status_code == 201
    full = send(client)
    assert full.status_code == 429, full.text
    assert full.json()["detail"] == {"code": "report_limit", "message": reports.REPORT_LIMIT,
                                     "resets_at": "2026-12-21T00:00:00+00:00"}
    assert str(reports.REPORTS_PER_DAY) in reports.REPORT_LIMIT
    assert send(client, uid="trainer_peer", role="trainer").status_code == 201
    at(monkeypatch, NOW + timedelta(days=1))
    assert send(client).status_code == 201
    assert len(stored(barn)) == reports.REPORTS_PER_DAY + 2


def test_no_report_text_reaches_a_log_record(client, barn, model, caplog):
    caplog.set_level(logging.DEBUG)
    assert send(client, {**BODY, "note": "A note to keep out of logs"}).status_code == 201
    staff, _ = _staff(barn)
    assert client.get(STAFF_URL, headers=staff).status_code == 200
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert ANSWER not in logged and "A note to keep out of logs" not in logged and CONVERSATION[0]["text"] not in logged


def test_the_first_report_makes_the_indexes_and_a_failure_to_make_them_stops_nothing(client, barn, model,
                                                                                     monkeypatch):
    barn[reports.COLLECTION].drop()   # with the indexes an earlier test's report made: clearing the rows leaves them
    monkeypatch.setattr(reports, "_INDEXED", set())
    assert send(client).status_code == 201
    keys = [tuple(index["key"].items()) for index in barn[reports.COLLECTION].list_indexes()]
    assert all(tuple(index) in keys for index in reports.INDEXES), keys
    barn[reports.COLLECTION].drop_indexes()
    monkeypatch.setattr(reports, "_INDEXED", set())

    async def refused(*args, **kwargs):
        raise RuntimeError("synthetic index failure")
    from motor.motor_asyncio import AsyncIOMotorCollection
    monkeypatch.setattr(AsyncIOMotorCollection, "create_index", refused)
    assert send(client).status_code == 201
    assert len(stored(barn)) == 2 and reports._INDEXED == set()


# --- the staff read -------------------------------------------------------------------------------------------------

def _staff(db, platform_role="super_admin", session=True):
    """A platform account; with ``session``, on a real privileged session (enrolled, MFA proven on this session)."""
    uid = f"staff_{uuid.uuid4().hex[:10]}"
    db.users.insert_one({**_person(uid, "admin", "hq"), "platform_role": platform_role})
    token = (establish_privileged_session(db, uid, role="admin", barn_id="hq") if session
             else create_token(uid, "admin", "hq"))
    return {"Authorization": f"Bearer {token}"}, uid


def _three_reports(client, barn, monkeypatch):
    barn.users.insert_one(_person("trainer_peer", "trainer"))
    for minutes, (uid, role) in enumerate((("manager", "barn_manager"), ("trainer_peer", "trainer"),
                                           ("manager", "barn_manager"))):
        at(monkeypatch, NOW + timedelta(minutes=minutes))
        assert send(client, {**BODY, "answer": f"Answer {minutes}"}, uid=uid, role=role).status_code == 201
    return stored(barn)


def test_staff_read_the_reports_newest_first_and_each_read_is_audited(client, barn, model, monkeypatch):
    rows = _three_reports(client, barn, monkeypatch)
    staff, staff_id = _staff(barn)
    read = client.get(STAFF_URL, headers=staff)
    assert read.status_code == 200, read.text
    assert read.headers["cache-control"] == "no-store, private"
    body = read.json()
    assert body == {"reports": [reports.staff_view(row) for row in reversed(rows)], "next": None,
                    "retention_days": reports.RETENTION_DAYS}
    assert body["reports"][0] == {"id": rows[2]["id"], "created_at": rows[2]["created_at"], "reporter_id": "manager",
                                  "barn_id": BARN, "whose_copy": "reporter", "conversation": CONVERSATION,
                                  "answer": "Answer 2", "note": None}
    [audited] = list(barn.audit_log.find({"action": "assistant.answer_reports.read"}, {"_id": 0}))
    assert audited["actor_user_id"] == staff_id
    assert audited["barn_id"] == PLATFORM_AUDIT_BARN_ID == "platform"
    assert audited["metadata"]["count"] == 3
    assert audited["metadata"]["report_ids"] == [row["id"] for row in reversed(rows)]
    assert ANSWER not in repr(audited) and "Answer 2" not in repr(audited)


@pytest.mark.parametrize("query", [{}, {"limit": assistant_chat.STAFF_PAGE_MAX}], ids=["the-default", "the-longest"])
def test_a_full_page_is_audited_with_every_id_it_shows(client, barn, model, monkeypatch, query):
    """core/audit keeps 50 items of a list, so a page may show no more than that."""
    [row] = _three_reports(client, barn, monkeypatch)[:1]
    barn[reports.COLLECTION].insert_many([{**row, "id": f"more-{n:03d}"} for n in range(120)])
    staff, _ = _staff(barn)
    page = client.get(STAFF_URL, headers=staff, params=query)
    assert page.status_code == 200, page.text
    shown = [r["id"] for r in page.json()["reports"]]
    [audited] = list(barn.audit_log.find({"action": "assistant.answer_reports.read"}, {"_id": 0}))
    assert audited["metadata"]["report_ids"] == shown
    assert audited["metadata"]["count"] == len(shown) == 50 and page.json()["next"]


def test_a_page_of_51_is_refused_and_not_audited(client, barn, model, monkeypatch):
    _three_reports(client, barn, monkeypatch)
    staff, _ = _staff(barn)
    refused = client.get(STAFF_URL, headers=staff, params={"limit": 51})
    assert refused.status_code == 422, refused.text
    assert barn.audit_log.count_documents({"action": "assistant.answer_reports.read"}) == 0


def test_a_page_never_shows_more_than_an_audit_row_can_name():
    """Raising the page or lowering the audit's list cap would leave reports shown and not named."""
    assert assistant_chat.STAFF_PAGE_DEFAULT <= assistant_chat.STAFF_PAGE_MAX <= _MAX_LIST


def test_the_staff_members_own_barn_does_not_see_the_read_in_its_log(client, barn, model, monkeypatch):
    """The read is a platform read. ``theirs`` shows this admin is served rows, so the missing one means something."""
    _three_reports(client, barn, monkeypatch)
    barn.barns.insert_one({"id": "hq", "name": "HQ", "status": "active", "timezone": "America/Denver"})
    barn.users.insert_one(_person("hq_admin", "admin", "hq"))
    staff, _ = _staff(barn)
    assert client.get(STAFF_URL, headers=staff).status_code == 200
    assert barn.audit_log.count_documents({"action": "assistant.answer_reports.read"}) == 1
    barn.audit_log.insert_one({"id": "theirs", "ts": "2026-12-19T00:00:00+00:00", "barn_id": "hq",
                               "action": "horse.updated"})
    log = client.get("/api/audit-logs", headers={"Authorization": _bearer("hq_admin", "admin", "hq")},
                     params={"limit": 200})
    assert log.status_code == 200, log.text
    served = [row["action"] for row in log.json()["items"]]
    assert "horse.updated" in served
    assert "assistant.answer_reports.read" not in served


def test_staff_page_through_the_reports_and_no_report_is_skipped_on_a_shared_time(client, barn, model, monkeypatch):
    """``next`` names the last report shown; a report sent at the same instant as it is on the next page."""
    rows = _three_reports(client, barn, monkeypatch)
    twin = {**rows[1], "id": "zzzz-same-time-as-the-second", "answer": "Twin"}
    barn[reports.COLLECTION].insert_one(dict(twin))
    staff, _ = _staff(barn)
    seen, query = [], {"limit": 1}
    for _ in range(10):
        page = client.get(STAFF_URL, headers=staff, params=query).json()
        seen += [r["id"] for r in page["reports"]]
        if not page["next"]:
            break
        query = {"limit": 1, **page["next"]}
    assert seen == [rows[2]["id"], twin["id"], rows[1]["id"], rows[0]["id"]]


@pytest.mark.parametrize("platform_role", ["super_admin", "platform_admin", "support_admin"])
def test_each_of_the_three_staff_roles_reads_them(client, barn, model, monkeypatch, platform_role):
    rows = _three_reports(client, barn, monkeypatch)
    staff, _ = _staff(barn, platform_role)
    read = client.get(STAFF_URL, headers=staff)
    assert read.status_code == 200, read.text
    assert [r["id"] for r in read.json()["reports"]] == [row["id"] for row in reversed(rows)]


@pytest.mark.parametrize("platform_role,session", [(None, True), ("billing_admin", True), ("read_only_auditor", True),
                                                   ("super_admin", False)],
                         ids=["no-platform-role", "billing-admin", "auditor", "no-privileged-session"])
def test_only_the_staff_roles_on_a_privileged_session_read_them(client, barn, model, monkeypatch, platform_role,
                                                                session):
    from core import privileged_session
    from core.permissions import PLATFORM_DENIAL_MESSAGE_PREFIXES
    _three_reports(client, barn, monkeypatch)
    if platform_role is None:
        barn.users.insert_one(_person("facility_admin", "admin"))
        headers = {"Authorization": _bearer("facility_admin", "admin")}
    else:
        headers, _ = _staff(barn, platform_role, session=session)
    refused = client.get(STAFF_URL, headers=headers)
    assert refused.status_code == 403, refused.text
    if session:
        assert refused.json()["detail"].startswith(PLATFORM_DENIAL_MESSAGE_PREFIXES), refused.text
    else:
        assert refused.headers.get(privileged_session.HEADER), refused.headers
    assert ANSWER not in refused.text and "Answer" not in refused.text
    assert barn.audit_log.count_documents({"action": "assistant.answer_reports.read"}) == 0


def test_the_permission_matrix_names_exactly_the_roles_that_may_read_them():
    short = {"super_admin": "SA", "platform_admin": "PA", "support_admin": "SUP", "billing_admin": "BA",
             "read_only_auditor": "AUD"}
    matrix = Path(__file__).resolve().parents[2] / "docs" / "admin_portal" / "APG-01_PERMISSION_MATRIX_D02_D05.csv"
    with matrix.open(encoding="utf-8", newline="") as fh:
        ours = [row for row in csv.DictReader(fh) if (row["method"], row["path"]) == ("GET", STAFF_URL)]
    may_read = {short[role] for role in reports.STAFF_ROLES}
    assert [(set(row["current_allowed"].split()), set(row["d02_target_allowed"].split())) for row in ours] \
        == [(may_read, may_read)]


def test_a_read_the_audit_store_does_not_confirm_shows_nothing(client, barn, model, monkeypatch):
    from core import audit
    _three_reports(client, barn, monkeypatch)
    staff, _ = _staff(barn)

    async def unconfirmed(**kwargs):
        raise audit.AuditUnavailable(kwargs["action"])
    monkeypatch.setattr(audit, "record_required", unconfirmed)
    refused = client.get(STAFF_URL, headers=staff)
    assert refused.status_code == 503, refused.text
    assert "Answer" not in refused.text and CONVERSATION[0]["text"] not in refused.text


# --- the export, the deletion and the retention job -----------------------------------------------------------------

START = datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc)


async def report(db, monkeypatch, person, when, answer=ANSWER):
    at(monkeypatch, when)
    return await reports.store(db, person, conversation=CONVERSATION, answer=answer, note=None)


async def user_row(db, person):
    return await db.users.find_one({"id": person["id"]}, {"_id": 0})


async def kept(db):
    return sorted([row["answer"] async for row in db[reports.COLLECTION].find({}, {"_id": 0})])


async def two_and_one(db, monkeypatch):
    """The asker's two reports, the second a day later, and the peer's one."""
    await report(db, monkeypatch, ASKER, START + timedelta(days=1), "Asker later")
    await report(db, monkeypatch, ASKER, START, "Asker first")
    await report(db, monkeypatch, PEER, START, "Peer")


def test_the_export_lists_the_persons_own_reports_oldest_first(on_mongo, monkeypatch):
    async def scenario(db):
        await two_and_one(db, monkeypatch)
        out = await al.export_user_data(db, await user_row(db, ASKER))
        rows = out["assistant_answer_reports"]
        assert [r["answer"] for r in rows] == ["Asker first", "Asker later"]
        assert all(set(r) == {"created_at", "conversation", "answer"} for r in rows), rows
        assert rows[0] == {"created_at": START.isoformat(), "conversation": CONVERSATION, "answer": "Asker first"}
        assert out["cut_off"]["assistant_answer_reports"] is False
        assert "the AI assistant answers you reported" in out["note"]
        theirs = (await al.export_user_data(db, await user_row(db, PEER)))["assistant_answer_reports"]
        assert [r["answer"] for r in theirs] == ["Peer"]
    on_mongo(scenario)


def test_with_no_reports_there_is_no_section_and_the_note_does_not_name_them(on_mongo, monkeypatch):
    async def scenario(db):
        await report(db, monkeypatch, PEER, START)
        out = await al.export_user_data(db, await user_row(db, ASKER))
        assert "assistant_answer_reports" not in out
        assert out["cut_off"]["assistant_answer_reports"] is False
        assert "answers you reported" not in out["note"]
    on_mongo(scenario)


def test_a_cut_off_export_says_so_and_keeps_the_oldest(on_mongo, monkeypatch):
    monkeypatch.setattr(al, "EXPORT_CAP", 1)

    async def scenario(db):
        await two_and_one(db, monkeypatch)
        out = await al.export_user_data(db, await user_row(db, ASKER))
        assert out["cut_off"]["assistant_answer_reports"] is True
        assert [r["answer"] for r in out["assistant_answer_reports"]] == ["Asker first"]
    on_mongo(scenario)


def test_deleting_the_account_removes_its_reports_and_no_one_elses(on_mongo, monkeypatch):
    async def scenario(db):
        await two_and_one(db, monkeypatch)
        await al.anonymize_and_deactivate_user(db, await user_row(db, ASKER), performed_by=ASKER)
        assert await kept(db) == ["Peer"]
        row = await user_row(db, ASKER)
        assert row["account_status"] == "deleted" and not row.get("deletion_cleanup_incomplete")
    on_mongo(scenario)


def test_the_deletion_page_and_the_lists_behind_it_name_the_reports():
    removed = next(s for s in al.DELETION_PREVIEW if s["kind"] == "removed")["items"]
    assert "The AI assistant answers you reported, and the conversation you sent with each." in removed
    assert al._PERSONAL_LIST_STEPS[al.ASSISTANT_REPORTS_STEP] == reports.COLLECTION
    assert al._list_field(al.ASSISTANT_REPORTS_STEP) == "user_id"
    assert al.deletion_rows()[reports.COLLECTION] == ("user_id",)


class _FailingReports:
    """The real database, except that removing reports fails."""

    def __init__(self, real):
        self._real = real

    def __getitem__(self, name):
        return self._real[name]

    def __getattr__(self, name):
        real = getattr(self._real, name)
        if name != reports.COLLECTION:
            return real

        class _Failing:
            async def delete_many(self, *args, **kwargs):
                raise RuntimeError("synthetic database failure")

            def __getattr__(self, attr):
                return getattr(real, attr)
        return _Failing()


def test_a_failed_removal_is_stamped_and_finished_by_the_hourly_pass(on_mongo, monkeypatch):
    async def scenario(db):
        await two_and_one(db, monkeypatch)
        await al.anonymize_and_deactivate_user(_FailingReports(db), await user_row(db, ASKER), performed_by=ASKER)
        stamped = await user_row(db, ASKER)
        assert stamped["account_status"] == "deleted"
        assert stamped["deletion_cleanup_incomplete"] == [al.ASSISTANT_REPORTS_STEP]
        assert len(await kept(db)) == 3
        done = await al.finish_removals_of_deleted_accounts(db)
        assert done["accounts"] == 1 and done["removed"] == 2 and done["failed"] == 0
        assert await kept(db) == ["Peer"]
    on_mongo(scenario)


def test_a_hold_on_one_of_their_reports_stops_the_deletion(on_mongo, monkeypatch):
    async def scenario(db):
        theirs = await report(db, monkeypatch, ASKER, START)
        hold = await retention.place_legal_hold(db, reference="Notice synthetic 1d", reason="One report",
                                                scope={"record_id": theirs["id"]}, placed_by=PLATFORM)
        with pytest.raises(al.AccountDeletionHeld):
            await al.anonymize_and_deactivate_user(db, await user_row(db, ASKER), performed_by=ASKER)
        assert await kept(db) == [ANSWER] and (await user_row(db, ASKER))["account_status"] == "active"
        await retention.lift_legal_hold(db, hold["id"], lifted_by=PLATFORM, note="Synthetic lift")
        await al.anonymize_and_deactivate_user(db, await user_row(db, ASKER), performed_by=ASKER)
        assert await kept(db) == []
    on_mongo(scenario)


def test_the_policy_names_the_window_and_the_collection():
    assert retention.ASSISTANT_REPORT_RETENTION_DAYS == reports.RETENTION_DAYS == 30
    assert retention.ASSISTANT_REPORT_COLLECTIONS == {reports.COLLECTION: "created_at"}
    assert retention.policy()["assistant_report_retention_days"] == 30
    assert retention.policy()["assistant_report_collections"] == {reports.COLLECTION: "created_at"}


def test_the_register_and_the_job_guide_say_what_the_code_does():
    docs = Path(__file__).resolve().parents[2] / "docs"
    register = next(line for line in (docs / "SERVICE_PROVIDER_REGISTER.md").read_text(encoding="utf-8").splitlines()
                    if line.startswith("| In-app AI assistant reported answers"))
    assert f"`{reports.COLLECTION}`" in register
    assert f"{reports.RETENTION_DAYS} days after the report was sent" in register
    guide = next(line for line in (docs / "DATA_RETENTION_JOB.md").read_text(encoding="utf-8").splitlines()
                 if line.startswith("| AI assistant reports expired"))
    assert f"`{reports.COLLECTION}`" in guide
    assert f"{reports.RETENTION_DAYS} days after `created_at`" in guide
    assert f"first run at T + {reports.RETENTION_DAYS} days or later" in guide


def _phase(run):
    return run["phases"]["assistant_reports_expired"]


def test_the_job_removes_a_report_on_the_first_run_30_days_after_it_was_sent(on_mongo, audited, monkeypatch):
    rows = audited
    due = START + timedelta(days=30)

    async def scenario(db):
        await two_and_one(db, monkeypatch)
        early = await retention.run_retention_job(db, apply=True, now=due - timedelta(seconds=1))
        assert _phase(early)["collections"][reports.COLLECTION]["purged"] == 0 and len(await kept(db)) == 3
        dry = await retention.run_retention_job(db, apply=False, now=due)
        assert _phase(dry)["cutoff"] == START.isoformat()
        assert _phase(dry)["collections"][reports.COLLECTION]["purged"] == 2 and len(await kept(db)) == 3
        applied = await retention.run_retention_job(db, apply=True, now=due)
        assert _phase(applied)["collections"][reports.COLLECTION]["purged"] == 2
        assert applied["totals"]["purged"] == 2
        assert await kept(db) == ["Asker later"]   # a day younger, it stays
        purges = [row for row in rows if row.get("action") == "retention.purged"
                  and row.get("resource_id") == reports.COLLECTION]
        assert [row["metadata"]["count"] for row in purges] == [2]
        assert "record_ids" in purges[0]["metadata"]   # the row names the reports it removed
        assert len(purges[0]["metadata"]["record_ids"]) == 2
    on_mongo(scenario)


@pytest.mark.parametrize("scope_of, left", [
    (lambda first: {"user_id": ASKER["id"]}, ["Asker first"]),
    (lambda first: {"barn_id": ASKER["barn_id"]}, ["Asker first", "Peer"]),
    (lambda first: {"record_id": first["id"]}, ["Asker first"]),
    (lambda first: {"barn_id": "barn-elsewhere", "collection": reports.COLLECTION}, []),
], ids=["the-reporter", "the-barn", "one-report", "another-barn"])
def test_a_hold_keeps_what_it_covers_and_only_that(on_mongo, monkeypatch, scope_of, left):
    due = START + timedelta(days=30)

    async def scenario(db):
        first = await report(db, monkeypatch, ASKER, START, "Asker first")
        await report(db, monkeypatch, PEER, START, "Peer")
        await retention.place_legal_hold(db, reference="Notice synthetic 1d hold", reason="Synthetic",
                                         scope=scope_of(first), placed_by=PLATFORM)
        run = await retention.run_retention_job(db, apply=True, now=due)
        stats = _phase(run)["collections"][reports.COLLECTION]
        assert (stats["purged"], stats["held"]) == (2 - len(left), len(left))
        assert await kept(db) == left
    on_mongo(scenario)
