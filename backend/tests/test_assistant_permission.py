"""The permission for the in-app AI assistant (FD-2026-12-18-01, step 1d-2; core/assistant/permission): the chat asks
once per account before a question goes to its AI provider, and the server refuses a question until it has the answer.

The rest of the chat's tests run with permission given (test_assistant_chat's ``model`` fixture); here the real rule is
put back. Nothing leaves the process: the provider is that file's script.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

import pytest

from core.assistant import permission, provider, runner
from routes import assistant_chat
from test_assistant_chat import (AVAILABILITY, BARN, OTHER_BARN, PERSON, _bearer, _person, ask, barn,  # noqa: F401
                                 call, counts, model, reply, words)

URL = "/api/assistant/chat/permission"
FIRST, SECOND, THIRD = (f"2026-12-21T0{hour}:00:00+00:00" for hour in (6, 7, 8))
REAL_RULE = permission.given   # as the module defines it, taken before any fixture replaces it


@pytest.fixture
def asked(model, monkeypatch):  # noqa: F811
    """The scripted provider with the real rule, and a clock that gives FIRST, SECOND, THIRD to each write in turn."""
    monkeypatch.setattr(permission, "given", REAL_RULE)
    times = iter((FIRST, SECOND, THIRD))
    monkeypatch.setattr(permission, "now_iso", lambda: next(times))
    return model


@pytest.fixture
def audited(monkeypatch):
    """What the two routes ask the audit log to keep: (which call, its arguments)."""
    kept = []

    async def required(**kwargs):
        kept.append(("required", kwargs))

    async def best_effort(**kwargs):
        kept.append(("best effort", kwargs))
    monkeypatch.setattr("core.audit.record_required", required)
    monkeypatch.setattr("core.audit.record", best_effort)
    return kept


def _headers(uid="manager", role="barn_manager", barn_id=BARN, **more):
    return {"Authorization": _bearer(uid, role, barn_id), **more}


def _allow(client, version=permission.VERSION, headers=None):
    return client.post(URL, json={"version": version}, headers=headers or _headers())


def _held(db, uid="manager"):
    return db.users.find_one({"id": uid}).get(permission.FIELD)


def _permission_rows(kept):
    return [(how, row["action"], row["user"]["id"], row["resource_id"], row.get("metadata"))
            for how, row in kept if row["action"].startswith("assistant.permission")]


NOT_GIVEN = {"given": False, "version": permission.VERSION, "notice": list(permission.NOTICE)}
GIVEN = {**NOT_GIVEN, "given": True}   # the notice comes either way, for a chat that has to ask again


def _withdraw_in(db, uid="manager"):
    """Withdrawn on another device: straight in the database, while a request here is under way."""
    db.users.update_one({"id": uid}, {"$set": {f"{permission.FIELD}.withdrawn_at": SECOND}})


# --- the notice ----------------------------------------------------------------------------------------------------

def test_the_notice_names_the_provider_and_its_version_changes_with_its_words():
    """A person allowed the words they read: the version kept with their answer must stand for those words alone. A
    change here is a new version in core/assistant/permission.py and its hash below, and everyone is asked again."""
    assert "Anthropic, an AI company" in permission.NOTICE[0]
    words_hash = hashlib.sha256("\n\n".join(permission.NOTICE).encode("utf-8")).hexdigest()
    assert (permission.VERSION, words_hash) == (
        "2026-12-21", "7413d0349c0ed5552931226fc1f341b597657fac820f753c3ae2f6e45d268282")
    # The first paragraph says which records are sent. A new tool needs its records covered there, and a new version
    # when they are not.
    assert {tool.name for tool in runner.TOOLS} == {"horse_feed", "lessons_on_day"}


@pytest.mark.parametrize("held", [
    None, True, "yes", [], {}, {"version": permission.VERSION}, {"allowed_at": FIRST},
    {"version": permission.VERSION, "allowed_at": ""}, {"version": permission.VERSION, "allowed_at": 5},
    {"version": "2026-01-01", "allowed_at": FIRST, "withdrawn_at": None},
    {"version": permission.VERSION, "allowed_at": FIRST, "withdrawn_at": SECOND},
], ids=["none", "true", "text", "list", "empty", "no-time", "no-version", "empty-time", "number-time", "earlier-version",
        "withdrawn"])
def test_only_a_current_record_that_can_be_read_counts(held):
    assert REAL_RULE({"id": "u", permission.FIELD: held}) is False
    assert REAL_RULE({"id": "u", permission.FIELD: permission.record(FIRST)}) is True
    assert REAL_RULE({"id": "u"}) is False and REAL_RULE(None) is False


# --- giving it -----------------------------------------------------------------------------------------------------

def test_until_it_is_given_a_question_is_refused_before_any_count_or_call(client, barn, asked):  # noqa: F811
    """The availability read shows the notice; the chat route refuses with its own code, whatever a screen does."""
    left = client.get(AVAILABILITY, headers=_headers())
    assert left.status_code == 200, left.text
    assert (left.json()["may_ask"], left.json()["permission"]) == (True, NOT_GIVEN)
    refused = ask(client)
    assert (refused.status_code, refused.json()["detail"], refused.headers.get("x-refusal-code")) == (
        403, permission.NEEDED, permission.NEEDED_CODE), refused.text
    assert counts(barn) == {} and asked.requests == []


def test_the_permission_is_asked_for_after_the_key_and_before_any_name_is_read(client, barn, asked,  # noqa: F811
                                                                              monkeypatch):
    read = []

    async def names(db, user):
        read.append(user["id"])
        return []
    monkeypatch.setattr("core.ai_minor_names.barn_minor_names", names)
    assert ask(client).status_code == 403 and read == []
    monkeypatch.delenv(provider.KEY_ENV)
    refused = ask(client)
    assert refused.status_code == 503, refused.text
    assert refused.json()["detail"] == assistant_chat.NOT_SET_UP


def test_given_once_it_holds_for_the_account_in_every_barn(client, barn, asked, audited):  # noqa: F811
    """One answer, on the account: the person's other barn does not ask again, and a second tap keeps the first
    answer's time. Another person in the barn has not answered."""
    barn.account_memberships.insert_one({"id": "m_both", "user_id": "manager", "barn_id": OTHER_BARN,
                                         "role": "barn_manager", "role_status": "active",
                                         "membership_status": "active", "account_type": "facility"})
    barn.users.insert_one(_person("trainer_peer", "trainer"))
    given = _allow(client)
    assert (given.status_code, given.json()) == (200, GIVEN), given.text
    assert _held(barn) == {"version": permission.VERSION, "allowed_at": FIRST, "withdrawn_at": None}
    assert _allow(client).json() == GIVEN and _held(barn)["allowed_at"] == FIRST
    assert _permission_rows(audited) == [("required", "assistant.permission_given", "manager", "manager",
                                          {"version": permission.VERSION})]
    for headers in ({}, {"X-Active-Barn": OTHER_BARN}):
        assert client.get(AVAILABILITY, headers=_headers(**headers)).json()["permission"] == GIVEN
        asked.script(reply(words("Two flakes.")))
        assert ask(client, headers=headers).status_code == 200
    assert client.get(AVAILABILITY, headers=_headers("trainer_peer", "trainer")).json()["permission"] == NOT_GIVEN


def test_a_screen_that_showed_other_words_records_nothing(client, barn, asked, audited):  # noqa: F811
    stale = _allow(client, version="2026-01-01")
    assert stale.status_code == 409, stale.text
    assert stale.json()["detail"] == {"code": "notice_changed", "message": permission.CHANGED}
    assert _held(barn) is None and _permission_rows(audited) == []


def test_a_screen_that_showed_other_words_is_told_so_even_once_it_is_given(client, barn, asked):  # noqa: F811
    assert _allow(client).status_code == 200
    stale = _allow(client, version="2026-01-01")
    assert stale.status_code == 409, stale.text
    assert _held(barn) == permission.record(FIRST)


@pytest.mark.parametrize("body", [{}, {"version": ""}, {"version": 20261221}, {"version": "x" * 41},
                                  {"version": permission.VERSION, "allowed_at": FIRST}],
                         ids=["empty", "no-version", "a-number", "too-long", "its-own-time"])
def test_a_body_that_is_not_the_notices_version_is_refused(client, barn, asked, body):  # noqa: F811
    assert client.post(URL, json=body, headers=_headers()).status_code == 422
    assert _held(barn) is None


def test_an_answer_whose_audit_row_cant_be_stored_is_not_recorded(client, barn, asked, monkeypatch):  # noqa: F811
    from core.audit import AuditUnavailable

    async def unavailable(**kwargs):
        raise AuditUnavailable(kwargs["action"])
    monkeypatch.setattr("core.audit.record_required", unavailable)
    refused = _allow(client)
    assert (refused.status_code, refused.json()["detail"]["code"]) == (503, "audit_unavailable"), refused.text
    assert _held(barn) is None and ask(client).status_code == 403


def test_a_slow_answer_does_not_write_over_a_withdrawal_made_after_it(client, barn, asked,  # noqa: F811
                                                                      monkeypatch):
    """While this Allow waits for its audit row, another device allows and withdraws: the withdrawal stands, and the
    person is told to try again."""
    meanwhile = {**permission.record(FIRST), "withdrawn_at": SECOND}

    rows = []

    async def slow(**kwargs):
        rows.append((kwargs["action"], kwargs["status_code"]))
        barn.users.update_one({"id": "manager"}, {"$set": {permission.FIELD: meanwhile}})

    async def kept(**kwargs):
        rows.append((kwargs["action"], kwargs["status_code"], kwargs["outcome"]))
    monkeypatch.setattr("core.audit.record_required", slow)
    monkeypatch.setattr("core.audit.record", kept)
    refused = _allow(client)
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"] == {"code": "permission_changed", "message": permission.CHANGED_ELSEWHERE}
    assert _held(barn) == meanwhile and ask(client).status_code == 403
    assert rows[:2] == [("assistant.permission_given", 200), ("assistant.permission_given", 409, "failure")]


def test_an_account_that_may_not_ask_cannot_give_it(client, barn, asked):  # noqa: F811
    from core.assistant.access import NOT_AVAILABLE
    refused = _allow(client, headers=_headers("rider_account", "rider"))
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"] == NOT_AVAILABLE
    assert _held(barn, "rider_account") is None


@pytest.mark.parametrize("call", [lambda c, h: c.post(URL, json={"version": permission.VERSION}, headers=h),
                                  lambda c, h: c.delete(URL, headers=h)], ids=["give", "withdraw"])
def test_signed_out_is_refused_and_with_the_switch_off_there_is_no_such_route(client, barn, asked,  # noqa: F811
                                                                              monkeypatch, call):
    assert call(client, {}).status_code == 401
    monkeypatch.setenv("AI_FEATURES", "lane_registry")
    assert call(client, _headers()).status_code == 404 and call(client, {}).status_code == 404
    assert _held(barn) is None


# --- withdrawing it ------------------------------------------------------------------------------------------------

def test_withdrawn_the_next_question_is_refused_until_it_is_given_again(client, barn, asked, audited):  # noqa: F811
    assert _allow(client).status_code == 200
    gone = client.delete(URL, headers=_headers())
    assert (gone.status_code, gone.json()) == (200, NOT_GIVEN), gone.text
    assert _held(barn) == {"version": permission.VERSION, "allowed_at": FIRST, "withdrawn_at": SECOND}
    refused = ask(client)
    assert (refused.status_code, refused.headers.get("x-refusal-code")) == (403, permission.NEEDED_CODE), refused.text
    assert counts(barn) == {} and asked.requests == []
    assert _allow(client).json() == GIVEN
    assert _held(barn) == {"version": permission.VERSION, "allowed_at": THIRD, "withdrawn_at": None}
    asked.script(reply(words("Two flakes.")))
    assert ask(client).status_code == 200
    given = ("required", "assistant.permission_given", "manager", "manager", {"version": permission.VERSION})
    withdrawn = ("best effort", "assistant.permission_withdrawn", "manager", "manager", None)
    assert _permission_rows(audited) == [given, withdrawn, given]


def test_a_second_withdrawal_keeps_the_first_ones_time(client, barn, asked, audited):  # noqa: F811
    assert _allow(client).status_code == 200
    for _ in range(2):
        assert client.delete(URL, headers=_headers()).json() == NOT_GIVEN
    assert _held(barn)["withdrawn_at"] == SECOND
    assert [row[1] for row in _permission_rows(audited)] == ["assistant.permission_given",
                                                             "assistant.permission_withdrawn"]


def test_permission_given_to_earlier_words_can_be_withdrawn(client, barn, asked):  # noqa: F811
    """It lets no question go, but it is still the person's answer on record, and theirs to take back."""
    earlier = {"version": "2026-01-01", "allowed_at": "2026-01-02T00:00:00+00:00", "withdrawn_at": None}
    barn.users.update_one({"id": "manager"}, {"$set": {permission.FIELD: earlier}})
    gone = client.delete(URL, headers=_headers())
    assert gone.status_code == 200, gone.text
    assert _held(barn) == {**earlier, "withdrawn_at": FIRST}


def test_with_nothing_given_a_withdrawal_writes_nothing(client, barn, asked, audited):  # noqa: F811
    assert client.delete(URL, headers=_headers()).json() == NOT_GIVEN
    assert permission.FIELD not in barn.users.find_one({"id": "manager"}) and _permission_rows(audited) == []


def test_a_person_who_may_no_longer_ask_can_still_withdraw(client, barn, asked):  # noqa: F811
    barn.users.update_one({"id": "rider_account"}, {"$set": {permission.FIELD: permission.record(FIRST)}})
    gone = client.delete(URL, headers=_headers("rider_account", "rider"))
    assert gone.status_code == 200, gone.text
    assert _held(barn, "rider_account")["withdrawn_at"] == FIRST   # the test clock's first time


def test_a_withdrawal_stands_when_its_audit_row_fails(client, barn, asked, monkeypatch):  # noqa: F811
    assert _allow(client).status_code == 200
    tried = []

    def broken(**kwargs):
        tried.append((kwargs["action"], _held(barn)["withdrawn_at"]))   # written before the row is built
        raise RuntimeError("synthetic audit failure")
    monkeypatch.setattr("core.audit.build_entry", broken)
    gone = client.delete(URL, headers=_headers())
    assert (gone.status_code, gone.json()) == (200, NOT_GIVEN), gone.text
    assert tried == [("assistant.permission_withdrawn", SECOND)] and _held(barn)["withdrawn_at"] == SECOND


def test_withdrawn_while_a_question_is_answered_nothing_more_is_sent(client, barn, asked):  # noqa: F811
    """The first request had gone, so the question counts; the records read for it are not sent on."""
    assert _allow(client).status_code == 200

    async def withdrawn_meanwhile():
        _withdraw_in(barn)
        return reply(call("horse_feed", horse_id="h1"), stop="tool_use")
    asked.script(withdrawn_meanwhile, reply(words("Two flakes.")))
    refused = ask(client)
    assert (refused.status_code, refused.headers.get("x-refusal-code")) == (403, permission.NEEDED_CODE), refused.text
    assert refused.json()["detail"] == permission.NEEDED
    assert len(asked.requests) == 1 and counts(barn)[PERSON]["questions"] == 1


def test_withdrawn_before_the_first_request_nothing_is_sent_or_counted(client, barn, asked, monkeypatch):  # noqa: F811
    assert _allow(client).status_code == 200

    async def names(db, user):
        _withdraw_in(barn)
        return []
    monkeypatch.setattr("core.ai_minor_names.barn_minor_names", names)
    refused = ask(client)
    assert (refused.status_code, refused.headers.get("x-refusal-code")) == (403, permission.NEEDED_CODE), refused.text
    assert asked.requests == [] and all(doc["questions"] == 0 for doc in counts(barn).values())


# --- where the record goes -----------------------------------------------------------------------------------------

def test_the_barns_audit_log_does_not_show_who_allowed_or_withdrew(client, barn, asked):  # noqa: F811
    """Both rows are kept, for platform readers: the answer is the account's, not the barn's to read."""
    assert _allow(client).status_code == 200 and client.delete(URL, headers=_headers()).status_code == 200
    actions = {"assistant.permission_given", "assistant.permission_withdrawn"}
    assert {row["action"] for row in barn.audit_log.find({"resource_id": "manager"})} >= actions
    shown = client.get("/api/audit-logs", headers=_headers(), params={"resource_type": "user"})
    assert shown.status_code == 200, shown.text
    assert actions.isdisjoint(row["action"] for row in shown.json()["items"])
    assert shown.json()["total"] == len(shown.json()["items"])


def test_only_the_persons_own_export_returns_the_record(client, barn, asked, monkeypatch):  # noqa: F811
    import pathlib
    from core import platform_assist
    from core.account_lifecycle import _account_export_row
    from core.helpers import USER_SECRET_FIELDS, _user_safe
    assert _allow(client).status_code == 200
    row = barn.users.find_one({"id": "manager"}, {"_id": 0})
    assert permission.FIELD in USER_SECRET_FIELDS and permission.FIELD not in _user_safe(row)
    me = client.get("/api/auth/me", headers=_headers())
    assert me.status_code == 200 and permission.FIELD not in me.text
    assert _account_export_row(row).get(permission.FIELD) == permission.record(FIRST)
    assert permission.FIELD not in platform_assist.scrub(row)
    monkeypatch.syspath_prepend(str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
    import apg_p01a_staging_specimens as specimens
    assert permission.FIELD in specimens.FORBIDDEN_RESPONSE_KEYS


def test_deletion_and_the_later_clean_up_keep_the_record_and_the_preview_says_so(monkeypatch):
    """A consent record: kept on the account row, as the Terms and the other agreements are."""
    from core import account_lifecycle as al, retention
    from test_deletion_preview import _deleted_person, run_db

    async def quiet(**kwargs):
        return None

    async def no_purge(db_, user_id, *, at):
        return {}
    monkeypatch.setattr("core.audit.record", quiet)
    monkeypatch.setattr("core.rider_health.purge_for_account", no_purge)
    past = (datetime.now(timezone.utc) - timedelta(days=retention.DELETED_ACCOUNT_PURGE_DAYS + 1)).isoformat()
    held = permission.record(past)
    kept = next(group["items"] for group in al.DELETION_PREVIEW if group["kind"] == "kept")
    assert len([line for line in kept if line.startswith("If you allowed the AI assistant to send your questions")]) == 1

    async def check(db):
        user = await _deleted_person(db, "dp-assistant")
        await db.users.update_one({"id": "dp-assistant"}, {"$set": {permission.FIELD: held}})
        await al.anonymize_and_deactivate_user(db, user, performed_by=user)
        await db.users.update_one({"id": "dp-assistant"}, {"$set": {"deleted_at": past}})
        await retention.run_retention_job(db, apply=True, trigger="admin",
                                          actor={"id": "support-1", "role": "super_admin", "full_name": "Support"})
        row = await db.users.find_one({"id": "dp-assistant"})
        assert row["retention_purged_at"] and row.get(permission.FIELD) == held
    run_db(check)
