"""FF-43-R004 PR 1: typed audit context (IDENTITY_FEATURES=audit_context), built to the lead's answers on #1672
(comment 7862021769, 19 Dec 2026).

With the switch off every audit row is exactly as before and a caller's context is neither read nor checked. With it
on, every row written during a request carries ``context.correlation_id``: an id the server makes for that request,
never the caller's ``X-Request-ID``. A row whose caller gives a context also carries who acted (from the signed-in
user), exactly what allowed it (a closed list of kinds), the reason, and references to the record before and after
(names of the fields that changed, not their values). The fail-open writer drops a context that doesn't validate and
flags ``context_invalid``; the two fail-closed writers refuse before anything happens. A barn reader receives neither
field until the drawer PR decides what it may see.
"""
from __future__ import annotations

import ast
import asyncio
import logging
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from core import audit
from core import audit_barn_view
from core.auth import create_token
from core.logging_config import audit_correlation_var, request_id_var
from core.middleware import RequestContextMiddleware

BACKEND = Path(__file__).resolve().parents[1]
TODAY_KEYS = {"id", "ts", "barn_id", "actor_user_id", "actor_email", "actor_role", "action", "resource_type",
              "resource_id", "outcome", "status_code", "ip", "user_agent", "metadata"}
SUPPORT = {"id": "sa-1", "role": "admin", "platform_role": "support_admin", "barn_id": "platform",
           "email": "support@example.invalid"}
OPERATOR = {"user_id": "sa-1", "role": "admin", "platform_role": "support_admin"}
GIVEN = {"authority": {"kind": "platform_role", "ref": "support_admin"},
         "reason": {"text": "Typed 2019 for 1979 at sign-in; support ticket S-12"},
         "before": {"resource_type": "user", "id": "kid-1", "fields": ["birthdate", "minor_status"]},
         "after": {"resource_type": "user", "id": "kid-1", "fields": ["birthdate", "minor_status"]}}


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "birthdate_required, audit_context")


@pytest.fixture
def off(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "birthdate_required")


@pytest.fixture
def in_request():
    """As RequestContextMiddleware leaves it for the handler: this request's server-made correlation id."""
    token = audit_correlation_var.set("corr-1")
    yield "corr-1"
    audit_correlation_var.reset(token)


class _Store:
    def __init__(self, fail=False):
        self.rows, self.fail = [], fail

    async def insert_one(self, row):
        if self.fail:
            raise RuntimeError("synthetic store failure")
        self.rows.append(dict(row))
        return type("Ack", (), {"acknowledged": True})()


class _Db:
    def __init__(self, fail=False):
        self.audit_log = _Store(fail)


def _entry(**extra):
    return audit.build_entry(action="account.birthdate_corrected", user=SUPPORT, resource_type="user",
                             resource_id="kid-1", metadata={"old_birthdate": "2019-08-15"}, **extra)


# ------------------------------------------------------------------ the switch

def test_the_switch_is_its_own_token():
    assert audit.context_enabled({"IDENTITY_FEATURES": "audit_context"})
    assert audit.context_enabled({"IDENTITY_FEATURES": "break_glass, Audit_Context "})
    for raw in (None, "", "audit_contexts", "audit", "birthdate_required"):
        assert not audit.context_enabled({} if raw is None else {"IDENTITY_FEATURES": raw})


@pytest.mark.parametrize("context", [None, GIVEN, {"authority": {"kind": "system", "ref": "x"}}, "not an object"])
def test_with_the_switch_off_a_row_is_as_before_and_its_context_is_not_read(off, in_request, context):
    row = _entry(context=context)
    assert set(row) == TODAY_KEYS
    assert row["metadata"] == {"old_birthdate": "2019-08-15"}


def test_with_the_switch_off_an_invalid_context_is_neither_flagged_nor_refused(off, in_request, caplog):
    caplog.set_level(logging.WARNING, logger="core.audit")   # where a dropped or refused context is logged

    async def go():
        bad = {"authority": {"kind": "system", "ref": "x"}}
        db, refused = _Db(), []
        await audit.record(action="x.done", user=SUPPORT, context=bad, _db=db)
        try:
            await audit.record_required(action="x.read", user=SUPPORT, context=bad, _db=db)
        except audit.AuditUnavailable as exc:
            refused.append(("record_required", exc.detail))
        try:
            async with audit.required_action(action="x.act", user=SUPPORT, context=bad, _db=db):
                pass
        except audit.AuditUnavailable as exc:
            refused.append(("required_action", exc.detail))
        return db.audit_log.rows, refused
    rows, refused = asyncio.run(go())
    assert refused == []
    assert [set(row) for row in rows] == [TODAY_KEYS] * 4
    assert "audit context" not in caplog.text


# ------------------------------------------------------------------ correlation

def test_every_row_in_a_request_carries_the_servers_own_correlation_id(on, in_request):
    row = _entry()
    assert set(row) == TODAY_KEYS | {"context"}
    assert row["context"] == {"correlation_id": "corr-1"}


def test_a_row_written_outside_a_request_has_no_correlation_id_and_no_context(on):
    assert audit_correlation_var.get() is None
    assert set(_entry()) == TODAY_KEYS
    assert "correlation_id" not in _entry(context=GIVEN)["context"]


def _probe_app():
    app = FastAPI()

    @app.get("/probe")
    async def probe():
        return {"correlation_id": audit_correlation_var.get(), "request_id": request_id_var.get()}
    return RequestContextMiddleware(app)


def test_the_middleware_makes_a_fresh_correlation_id_and_ignores_the_callers_request_id():
    async def go():
        transport = httpx.ASGITransport(app=_probe_app())
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            first = await client.get("/probe", headers={"X-Request-ID": "chosen-by-the-caller"})
            second = await client.get("/probe", headers={"X-Request-ID": "chosen-by-the-caller"})
            third = await client.get("/probe")
            after = audit_correlation_var.get()   # the app ran in this task: the middleware must have reset it
        return first, second, third, after
    first, second, third, after = asyncio.run(go())
    # X-Request-ID and the log id are as before: the caller's, when it sent a usable one.
    assert first.headers["x-request-id"] == first.json()["request_id"] == "chosen-by-the-caller"
    ids = [r.json()["correlation_id"] for r in (first, second, third)]
    assert all(isinstance(i, str) and len(i) == 32 and int(i, 16) >= 0 for i in ids)
    assert len(set(ids)) == 3 and "chosen-by-the-caller" not in ids
    assert third.headers["x-request-id"] != ids[2]
    assert after is None   # reset when the request ends


def test_the_correlation_id_alone_never_makes_a_row_invalid(on, in_request):
    async def go():
        db = _Db()
        await audit.record(action="x.done", user=None, _db=db)   # no operator, but no context was given
        return db.audit_log.rows[0]
    row = asyncio.run(go())
    assert row["context"] == {"correlation_id": "corr-1"} and "context_invalid" not in row


# ------------------------------------------------------------------ a given context

def test_a_given_context_is_typed_with_the_operator_from_the_signed_in_user(on, in_request):
    row = _entry(context=GIVEN)
    assert set(row) == TODAY_KEYS | {"context"}
    assert row["context"] == {"operator": OPERATOR, **GIVEN, "correlation_id": "corr-1"}
    assert row["metadata"] == {"old_birthdate": "2019-08-15"}   # values stay where the domain put them


def test_on_behalf_of_goes_with_the_operator_and_version_is_kept(on, in_request):
    given = {**GIVEN, "on_behalf_of": {"kind": "student_profile", "id": "sp-1"},
             "before": {**GIVEN["before"], "version": 3}, "after": {**GIVEN["after"], "version": 4}}
    context = _entry(context=given)["context"]
    assert context["operator"] == {**OPERATOR, "on_behalf_of": {"kind": "student_profile", "id": "sp-1"}}
    assert "on_behalf_of" not in {k for k in context if k != "operator"}
    assert (context["before"]["version"], context["after"]["version"]) == (3, 4)


@pytest.mark.parametrize("kind", ["barn_role", "platform_role", "delegation", "guardian_link", "break_glass",
                                  "assist_case", "provider_grant", "trainer_link", "self"])
def test_every_kind_on_the_list_is_an_authority(on, in_request, kind):
    row = _entry(context={"authority": {"kind": kind, "ref": "ref-1"}})
    assert row["context"]["authority"] == {"kind": kind, "ref": "ref-1"} and "context_invalid" not in row


def test_the_list_of_authority_kinds_is_closed():
    # FF-43-R004 PR 3a (the owner, 20 Dec, on #1672): ``trainer_link``, a trainer who reaches a rider through a
    # trainer-client link, the link's id as ``ref``.
    assert audit.AUTHORITY_KINDS == {"barn_role", "platform_role", "delegation", "guardian_link", "break_glass",
                                     "assist_case", "provider_grant", "trainer_link", "self"}


def test_a_reference_at_the_caps_is_kept_whole(on, in_request):
    # FF-43-R004 (1): the version's cap is the largest whole number the admin drawer shows exactly, 2^53 - 1.
    ref = {"resource_type": "user", "id": "k" * 500, "version": 2 ** 53 - 1, "fields": [f"f{i}" for i in range(50)]}
    entry = _entry(context={**GIVEN, "before": ref, "after": {**ref, "version": -(2 ** 53 - 1)}})
    context = entry.get("context", {})
    assert (entry.get("context_invalid"), context.get("before"), context.get("after")) == (
        None, ref, {**ref, "version": -(2 ** 53 - 1)})


def test_the_stored_whole_number_range_stays_64_bit():
    # Only a reference's version is kept to what the drawer shows exactly; core/corrections reuses the stored range.
    from core import corrections
    assert (audit._VERSION_RANGE, corrections._WHOLE_NUMBERS) == (range(-(2 ** 63), 2 ** 63),) * 2


def test_the_reason_is_capped_as_metadata_strings_are(on, in_request):
    long = "x" * 600
    reason = _entry(context={**GIVEN, "reason": {"text": long}})["context"]["reason"]["text"]
    assert reason == "x" * 500 + "…"


INVALID = [
    ("not an object", "a reason", SUPPORT, "the context is not an object"),
    ("operator given", {**GIVEN, "operator": {"user_id": "someone-else"}}, SUPPORT, "unknown part: operator"),
    ("correlation given", {**GIVEN, "correlation_id": "mine"}, SUPPORT, "unknown part: correlation_id"),
    ("no signed-in user", GIVEN, None, "no signed-in operator"),
    ("user without an id", GIVEN, {"role": "admin"}, "no signed-in operator"),
    ("no authority", {"reason": GIVEN["reason"]}, SUPPORT, "authority: missing"),
    ("authority with more", {"authority": {"kind": "self", "ref": "a", "extra": 1}}, SUPPORT,
     "authority: needs exactly kind and ref"),
    ("unknown kind", {"authority": {"kind": "system", "ref": "job"}}, SUPPORT, "authority: unknown kind"),
    ("kind as a list", {"authority": {"kind": ["self"], "ref": "a"}}, SUPPORT, "authority: unknown kind"),
    ("kind as an object", {"authority": {"kind": {"self": 1}, "ref": "a"}}, SUPPORT, "authority: unknown kind"),
    ("empty ref", {"authority": {"kind": "self", "ref": ""}}, SUPPORT, "authority: ref must be text"),
    ("reason not text", {**GIVEN, "reason": {"text": 5}}, SUPPORT, "reason: needs exactly text, as text"),
    ("reason as a bare string", {**GIVEN, "reason": "why"}, SUPPORT, "reason: needs exactly text, as text"),
    ("before without an id", {**GIVEN, "before": {"resource_type": "user", "fields": ["a"]}}, SUPPORT,
     "before: needs resource_type and id as text"),
    ("after with a value", {**GIVEN, "after": {**GIVEN["after"], "value": "1979-08-15"}}, SUPPORT,
     "after: unknown key"),
    ("version as text", {**GIVEN, "before": {**GIVEN["before"], "version": "3"}}, SUPPORT,
     "before: version must be a whole number"),
    ("version as a flag", {**GIVEN, "before": {**GIVEN["before"], "version": True}}, SUPPORT,
     "before: version must be a whole number"),
    ("fields as one name", {**GIVEN, "after": {**GIVEN["after"], "fields": "birthdate"}}, SUPPORT,
     "after: fields must be a non-empty list of names"),
    ("no fields", {**GIVEN, "after": {**GIVEN["after"], "fields": []}}, SUPPORT,
     "after: fields must be a non-empty list of names"),
    ("on behalf of with no id", {**GIVEN, "on_behalf_of": {"kind": "student_profile"}}, SUPPORT,
     "on_behalf_of: needs exactly kind and id, as text"),
    # Identifiers are checked against the caps the redaction pass applies, so none is stored cut short or unstorable.
    ("an id too long to keep whole", {**GIVEN, "before": {**GIVEN["before"], "id": "k" * 501}}, SUPPORT,
     "before: resource_type and id must be at most 500 characters"),
    ("a field name too long to keep whole", {**GIVEN, "after": {**GIVEN["after"], "fields": ["f" * 501]}}, SUPPORT,
     "after: a field name must be at most 500 characters"),
    ("more fields than are kept", {**GIVEN, "after": {**GIVEN["after"], "fields": [f"f{i}" for i in range(51)]}},
     SUPPORT, "after: at most 50 fields"),
    ("a version MongoDB can't store", {**GIVEN, "before": {**GIVEN["before"], "version": 2 ** 63}}, SUPPORT,
     "before: version must be a whole number"),
    # FF-43-R004 (1): past 2^53 - 1 the admin drawer would show a different number, so it is refused as well.
    ("a version the drawer can't show exactly", {**GIVEN, "before": {**GIVEN["before"], "version": 2 ** 53}}, SUPPORT,
     "before: version must be a whole number"),
    ("a negative one it can't show exactly", {**GIVEN, "after": {**GIVEN["after"], "version": -(2 ** 53)}}, SUPPORT,
     "after: version must be a whole number"),
    ("a ref too long to keep whole", {"authority": {"kind": "self", "ref": "r" * 501}}, SUPPORT,
     "authority: ref must be at most 500 characters"),
    ("on behalf of too long to keep whole", {**GIVEN, "on_behalf_of": {"kind": "student_profile", "id": "s" * 501}},
     SUPPORT, "on_behalf_of: kind and id must be at most 500 characters"),
]


@pytest.mark.parametrize("label, context, user, why", INVALID, ids=[case[0] for case in INVALID])
def test_the_fail_open_writer_drops_a_context_that_does_not_validate_flags_it_and_logs_it(
        on, in_request, caplog, label, context, user, why):
    async def go():
        db = _Db()
        with caplog.at_level(logging.WARNING, logger="core.audit"):
            await audit.record(action="x.done", user=user, context=context, metadata={"kept": True}, _db=db)
        return db.audit_log.rows
    rows = asyncio.run(go())
    assert len(rows) == 1, "the row was lost: the fail-open writer must still write it"
    row = rows[0]
    assert row["context_invalid"] == why
    assert row["context"] == {"correlation_id": "corr-1"}   # the request's id is kept
    assert row["metadata"] == {"kept": True}
    assert set(row) == TODAY_KEYS | {"context", "context_invalid"}
    assert f"audit context not recorded ({why}) action=x.done" in caplog.text


@pytest.mark.parametrize("label, context, user, why", INVALID, ids=[case[0] for case in INVALID])
def test_the_fail_closed_writers_refuse_a_context_that_does_not_validate_before_anything(
        on, in_request, label, context, user, why):
    async def go():
        db = _Db()
        with pytest.raises(audit.AuditContextInvalid) as required:
            await audit.record_required(action="x.read", user=user, context=context, _db=db)
        ran = []
        with pytest.raises(audit.AuditContextInvalid) as acted:
            async with audit.required_action(action="x.act", user=user, context=context, _db=db):
                ran.append(True)
        return db.audit_log.rows, ran, required.value, acted.value
    rows, ran, required, acted = asyncio.run(go())
    assert rows == [] and ran == []
    for refused in (required, acted):
        assert isinstance(refused, audit.AuditUnavailable) and refused.status_code == 503
        assert refused.detail["code"] == "audit_context_invalid" and refused.detail["why"] == why
    assert acted.before_effect is True   # a caller holding a receipt may release it as no effect


def test_an_actions_intent_and_outcome_rows_carry_the_same_context(on, in_request):
    async def go():
        db = _Db()
        async with audit.required_action(action="account.birthdate_corrected", user=SUPPORT, resource_type="user",
                                         resource_id="kid-1", context=GIVEN, _db=db) as act:
            act.effect_started()
        return db.audit_log.rows, act
    (intent, outcome), act = asyncio.run(go())
    assert intent["metadata"]["phase"] == "intent" and outcome["metadata"]["phase"] == "outcome"
    assert intent["metadata"]["action_id"] == outcome["metadata"]["action_id"] == act.action_id
    expected = {"operator": OPERATOR, **GIVEN, "correlation_id": "corr-1"}
    assert intent["context"] == outcome["context"] == expected
    assert act.outcome_recorded is True


def test_a_refused_or_failed_action_still_writes_its_outcome_with_the_context(on, in_request):
    from fastapi import HTTPException

    async def go():
        db = _Db()
        with pytest.raises(HTTPException):
            async with audit.required_action(action="x.act", user=SUPPORT, context=GIVEN, _db=db):
                raise HTTPException(409, "changed meanwhile")
        return db.audit_log.rows
    intent, outcome = asyncio.run(go())
    assert outcome["outcome"] == "refused" and outcome["context"] == intent["context"]


def test_a_store_failure_is_still_the_stores_refusal_not_the_contexts(on, in_request):
    async def go():
        with pytest.raises(audit.AuditUnavailable) as refused:
            await audit.record_required(action="x.read", user=SUPPORT, context=GIVEN, _db=_Db(fail=True))
        return refused.value
    refused = asyncio.run(go())
    assert not isinstance(refused, audit.AuditContextInvalid)
    assert refused.detail["code"] == "audit_unavailable"


# ------------------------------------------------------------------ readers

def test_a_barn_reader_is_shown_neither_field_and_a_platform_reader_both(on, in_request):
    row = audit.build_entry(action="x.done", user=SUPPORT, barn_id="barn-1", context={"reason": {"text": "r"}})
    assert {"context", "context_invalid"} <= set(row)
    barn = {"id": "u-admin", "role": "admin", "barn_id": "barn-1"}
    assert set(audit_barn_view.shown(row, barn)) == TODAY_KEYS
    assert audit_barn_view.shown(row, {**barn, "platform_role": "support_admin"}) == row
    assert {"context", "context_invalid"} <= set(row)   # the stored row is unchanged


BARN = "barn-ctx"
READERS = {"ctx-admin": ("admin", None), "ctx-manager": ("barn_manager", None),
           "ctx-support": ("admin", "support_admin")}


def _seed_readers(db):
    db.barns.insert_one({"id": BARN, "name": "Synthetic Barn", "status": "active"})
    for uid, (role, platform) in READERS.items():
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid, "email_verified": True,
                             "email": f"{uid}@example.invalid", "account_status": "active", "role_status": "active",
                             **({"platform_role": platform} if platform else {})})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})


def _served_keys(client, uid):
    """The top-level keys of each row this reader is served, by action (rows of one action share their keys)."""
    headers = {"Authorization": "Bearer " + create_token(uid, READERS[uid][0], BARN), "X-Active-Barn": BARN}
    got = client.get("/api/audit-logs", headers=headers, params={"limit": 200})
    assert got.status_code == 200, got.text
    by_action = {}
    for row in got.json()["items"]:
        assert by_action.setdefault(row["action"], set(row)) == set(row), row["action"]
    return by_action


@pytest.mark.parametrize("switch", ["off", "on"])
def test_the_exact_top_level_keys_a_barn_reader_receives(client, isolated_app_database, monkeypatch, switch):
    """``shown`` filters only ``metadata`` and these two fields: a new top-level field fails this test until the reader
    it may reach is decided. The rows are written with the switch on and read with it on, or off again (a rollback)."""
    monkeypatch.setenv("IDENTITY_FEATURES", "audit_context")
    _seed_readers(isolated_app_database)
    token = audit_correlation_var.set("corr-seeded")
    try:
        for action, context in (("x.plain", None), ("x.typed", GIVEN), ("x.invalid", {"authority": {"kind": "?"}})):
            isolated_app_database.audit_log.insert_one(dict(audit.build_entry(
                action=action, user=SUPPORT, barn_id=BARN, resource_type="user", resource_id="kid-1",
                context=context)))
    finally:
        audit_correlation_var.reset(token)
    monkeypatch.setenv("IDENTITY_FEATURES", "audit_context" if switch == "on" else "")
    for reader in ("ctx-admin", "ctx-manager"):
        served = _served_keys(client, reader)
        assert {"x.plain", "x.typed", "x.invalid"} <= set(served), reader
        # Every row served, the earlier reader's audit_logs.view row (written during a request) included.
        for action, keys in served.items():
            assert keys == TODAY_KEYS, (reader, action)
    assert "audit_logs.view" in served   # the manager was served the admin's view row
    platform = _served_keys(client, "ctx-support")
    extra = {"x.plain": {"context"}, "x.typed": {"context"}, "x.invalid": {"context", "context_invalid"}}
    for action, added in extra.items():
        assert platform[action] == TODAY_KEYS | added, action   # a platform reader of this route: the stored row


def test_the_portals_audit_list_projects_neither_field():
    """GET /api/admin/portal/audit-logs and its detail serve a fixed projection (admin refs in place of ids, scrubbed
    metadata), not whole rows. Neither field is in it. Only the detail adds them, shaped for the drawer and only with
    the switch on (FF-43-R004 PR 4, pinned in test_audit_drawer_context.py)."""
    from routes.admin_portal import audit_logs as portal
    assert not {"context", "context_invalid"} & set(portal._AUDIT_SAFE_FIELDS)


# ------------------------------------------------------------------ callers

WRITERS = {"record", "record_required", "required_action", "build_entry"}
# Every caller that passes a context, and the test that drives it with the switch on: a new caller is added here
# with its own test, so no context reaches the store unchecked.
CALLERS = {("routes/birthdate_corrections.py", "correct_birthdate"):
           "tests/test_birthdate_correction_audit_context.py",
           # FF-43-R004 PR 3b: a message correction, and the audit row a replayed one writes if it is missing.
           ("core/message_corrections.py", "correct"): "tests/test_message_correction_records.py",
           ("core/message_corrections.py", "_audit_a_replay"): "tests/test_message_correction_records.py",
           # FF-43-R004 PR 3c: a care-task outcome's correction.
           ("routes/care_task_corrections.py", "correct_outcome"):
               "tests/test_care_task_outcome_correction_records.py",
           # FF-43-R004 PR 3d: a barn age correction, on the barn's route and on support's rider route.
           ("routes/care.py", "set_rider_age"): "tests/test_barn_age_correction_records.py",
           ("routes/birthdate_corrections.py", "correct_rider_birthdate"): "tests/test_barn_age_correction_records.py"}
# The writer calls whose arguments come from a ``**`` mapping, which a scan for ``context=`` can't see into. None of
# them builds a context today; a new one is added here only once it is known not to, or is listed in CALLERS.
KWARGS_CALLERS = {
    ("core/invoice_checkout_lookup.py", "apply"), ("core/lesson_client_cancel.py", "_apply_cancel"),
    ("core/lesson_client_cancel.py", "_counted_cancel"), ("core/provider_client_decision_policy.py", "required_audit"),
    ("core/rider_assessments.py", "_account_release_receipts"), ("core/rider_assessments.py", "_notify"),
    ("core/rider_assessments.py", "_recheck_held"), ("core/rider_assessments.py", "_record_notice_skips"),
    ("core/staff_offboarding_apply.py", "apply"), ("routes/ai_assistant.py", "_default_audit_record"),
    ("routes/billing.py", "create_document"), ("routes/invites.py", "agreement_gate"),
    ("routes/provider_booking_requests.py", "_record_once"),
}


class _Callers(ast.NodeVisitor):
    """Each call to an audit writer with ``context=``, under the innermost function that makes it."""

    def __init__(self, rel, found, spread=None, aliased=None):
        self.rel, self.found, self.stack = rel, found, []
        self.spread = spread if spread is not None else set()
        self.aliased = aliased if aliased is not None else set()

    def _function(self, node):
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = _function

    def visit_Call(self, node):
        name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
        where = (self.rel, self.stack[-1] if self.stack else "<module>")
        if name in WRITERS and any(k.arg == "context" for k in node.keywords):
            self.found.add(where)
        if name in WRITERS and any(k.arg is None for k in node.keywords):
            self.spread.add(where)
        self.generic_visit(node)

    def visit_ImportFrom(self, node):
        if node.module == "core.audit":
            self.aliased.update((self.rel, a.name) for a in node.names if a.asname and a.name in WRITERS)
        self.generic_visit(node)


def _context_callers():
    found, spread, aliased = set(), set(), set()
    for path in sorted(BACKEND.rglob("*.py")):
        rel = path.relative_to(BACKEND).as_posix()
        if rel.startswith(("tests/", ".venv/")) or "/node_modules/" in rel or rel == "core/audit.py":
            continue
        _Callers(rel, found, spread, aliased).visit(ast.parse(path.read_text(encoding="utf-8")))
    return found, spread, aliased


def test_every_caller_that_passes_a_context_has_a_test_with_the_switch_on():
    found, spread, aliased = _context_callers()
    assert found == set(CALLERS)
    assert spread - set(CALLERS) == KWARGS_CALLERS   # a new ``**`` call is looked at before it is listed
    assert aliased == set()                          # a writer renamed on import would escape the scan
    for (rel, _fn), test_file in CALLERS.items():
        text = (BACKEND / test_file).read_text(encoding="utf-8")
        module = rel[:-3].replace("/", ".")
        assert "audit_context" in text and module.split(".")[-1] in text, (test_file, rel)
