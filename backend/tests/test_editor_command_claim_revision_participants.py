"""CP-INIT: dormant shared-claim initialization, not native readiness.

Only fixed in-memory stores and the real private-loaded shared wrapper run.
The isolated qualification bootstrap installs the reviewed refusal guard once,
before these/other selected modules import FastAPI or PyMongo. Normal CI does
not patch process globals. Existing P0 helpers/controls are reused unchanged.
"""
import copy
import importlib.util
from pathlib import Path
import sys
import uuid

import pytest


OMITTED = object()


@pytest.fixture(scope="module")
def support():
    name = "_claim_initializer_support_" + uuid.uuid4().hex
    path = Path(__file__).with_name("test_editor_command_domain_receipts.py")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert name not in sys.modules
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        if sys.modules.get(name) is module:
            del sys.modules[name]


@pytest.fixture
def wrapper(support):
    with support.load_wrapper() as module:
        yield module


def registration(s, m, marker=OMITTED, *, h=None, extra=None):
    h = h or s.Harness(m)
    router = s.APIRouter()
    kwargs = dict(db=h.db, get_current_user=lambda: s.USER,
                  adapter=s.ADAPTER, action=s.ACTION, model=dict,
                  authorize=h.authorize_callback, execute=h.execute_callback,
                  preflight=h.prepare_callback, receipt_handler=h.handler,
                  data_fields={"horse_ids", "initialize_guard_revision", "_domain_guard_revision"})
    if marker is not OMITTED:
        kwargs["initialize_guard_revision"] = marker
    kwargs.update(extra or {})
    m.register_editor_command(router, **kwargs)
    h.post = next(r.endpoint for r in router.routes if "POST" in r.methods)
    h.get = next(r.endpoint for r in router.routes if "GET" in r.methods)
    return h


def test_fresh_revision_is_native_atomic_and_never_reset_on_replay(support, wrapper):
    h = registration(support, wrapper, True)
    assert h.submit()["state"] == "completed"
    scope = support.original(wrapper)
    inserted = [row for kind, row, _ in h.db.receipts.calls if kind == "insert"]
    assert len(inserted) == 1
    row = inserted[0]
    assert type(row["_domain_guard_revision"]) is wrapper.Int64
    assert row["_domain_guard_revision"] == 0
    assert row == {**scope["receipt_key"], **{k: scope[k] for k in
                  ("context", "fingerprint", "base_version")},
                  "state": "pending", "started_at": row["started_at"],
                  "_domain_guard_revision": wrapper.Int64(0)}
    saved = h.db.receipts.rows[row["_id"]]
    saved["_domain_guard_revision"] = wrapper.Int64(7)
    assert h.submit()["state"] == "completed"
    assert saved["_domain_guard_revision"] == 7 and h.executions == 1
    assert len([x for x in h.db.receipts.calls if x[0] == "insert"]) == 1
    assert wrapper._DOMAIN_GUARD_BINDINGS == ()


@pytest.mark.parametrize("marker", [OMITTED, False], ids=["omitted", "false"])
def test_default_registration_preserves_original_claim_shape(support, wrapper, marker):
    h = registration(support, wrapper, marker)
    assert h.submit()["state"] == "completed"
    inserted = [row for kind, row, _ in h.db.receipts.calls if kind == "insert"]
    assert len(inserted) == 1 and "_domain_guard_revision" not in inserted[0]
    assert "_domain_guard_revision" not in next(iter(h.db.receipts.rows.values()))


@pytest.mark.parametrize("marker", [None, 0, 1, "true", [], {}],
                         ids=["null", "zero", "one", "text", "list", "object"])
def test_marker_requires_exact_boolean(support, wrapper, marker):
    with pytest.raises(ValueError, match="Boolean domain-protocol"):
        registration(support, wrapper, marker)


@pytest.mark.parametrize("protocol", ["legacy", "protected", "d07", "domain_plus_protected", "domain_plus_d07"])
def test_true_rejects_other_protocols_before_routes(support, wrapper, protocol):
    h = support.Harness(wrapper)
    router = support.APIRouter()
    async def observer(*args, **kwargs):
        return None
    options = dict(receipt_handler=None)
    if "protected" in protocol:
        options.update(protected_receipt_handler=observer, project_result=lambda value: value)
    if "d07" in protocol:
        options.update(not_applied=observer, reconcile=observer)
    if protocol.startswith("domain_plus_"):
        options["receipt_handler"] = h.handler
    with pytest.raises(ValueError):
        wrapper.register_editor_command(router, db=h.db, get_current_user=lambda: support.USER,
            adapter=support.ADAPTER, action=support.ACTION, model=dict,
            authorize=h.authorize_callback, execute=h.execute_callback,
            initialize_guard_revision=True, **options)
    assert not router.routes and not h.db.receipts.calls


@pytest.mark.parametrize("marker", [False, True], ids=["server_false", "server_true"])
def test_client_input_cannot_select_or_override_revision(support, wrapper, marker):
    h = registration(support, wrapper, marker)
    command = support.body(wrapper, data={"horse_ids": ["horse-a"],
        "initialize_guard_revision": not marker, "_domain_guard_revision": 999})
    assert h.submit(command)["state"] == "completed"
    row = next(iter(h.db.receipts.rows.values()))
    assert "initialize_guard_revision" not in row
    if marker:
        assert type(row["_domain_guard_revision"]) is wrapper.Int64 and row["_domain_guard_revision"] == 0
    else:
        assert "_domain_guard_revision" not in row


@pytest.mark.parametrize("state", ["pending", "completed"])
@pytest.mark.parametrize("revision", ["missing", "native", "wrong_type", "null", "boolean"])
def test_existing_claim_keeps_revision_and_authorized_recovery(support, wrapper, state, revision):
    h = registration(support, wrapper, True)
    scope = h.seed(state="pending", with_proof=True)
    row = h.db.receipts.rows[scope["receipt_key"]["_id"]]
    row["state"] = state
    if revision != "missing":
        row["_domain_guard_revision"] = {"native": wrapper.Int64(9), "wrong_type": 9,
                                          "null": None, "boolean": True}[revision]
    before = copy.deepcopy(row)
    assert h.submit()["state"] == "completed"
    assert h.executions == 0 and not any(kind == "insert" for kind, *_ in h.db.receipts.calls)
    if revision == "missing":
        assert "_domain_guard_revision" not in row
    else:
        assert type(row["_domain_guard_revision"]) is type(before["_domain_guard_revision"])
        assert row["_domain_guard_revision"] == before["_domain_guard_revision"]


@pytest.mark.parametrize("mode", ["duplicate", "landed_lost", "absent_lost", "missing_ack", "false_ack", "wrong_id"])
def test_uncertain_insert_never_reexecutes_or_resets(support, wrapper, mode):
    h = registration(support, wrapper, True)
    h.db.receipts.insert_mode = mode
    if mode == "absent_lost":
        support.held(h.submit)
    else:
        assert h.submit() == {"state": "pending"}
    assert h.executions == 0
    assert not any(kind == "update" for kind, *_ in h.db.receipts.calls)
    if h.db.receipts.rows:
        row = next(iter(h.db.receipts.rows.values()))
        assert type(row["_domain_guard_revision"]) is wrapper.Int64
        row["_domain_guard_revision"] = wrapper.Int64(8)
        assert h.submit() == {"state": "pending"}
        assert row["_domain_guard_revision"] == 8 and h.executions == 0


@pytest.mark.parametrize("kind", ["unread", "old_context"])
def test_unknown_initial_lookup_or_old_context_cannot_initialize(support, wrapper, kind):
    h = registration(support, wrapper, True)
    if kind == "unread":
        h.db.receipts.first_read_failure = True
        call = h.submit
    else:
        call = lambda: h.submit(user={**support.USER, "barn_id": "different-barn"})
    support.held(call)
    assert not h.db.receipts.rows and h.executions == 0
    assert not any(kind in {"insert", "update"} for kind, *_ in h.db.receipts.calls)


@pytest.mark.parametrize("winner_revision", ["missing", "native"])
def test_duplicate_loser_cannot_initialize_or_reset_distinct_race_winner(support, wrapper, winner_revision):
    h = registration(support, wrapper, True)
    class WinnerRows(support.Rows):
        async def insert_one(self, row):
            self.calls.append(("insert", copy.deepcopy(row), {}))
            winner = copy.deepcopy(row)
            winner["started_at"] = "earlier-winner"
            if winner_revision == "missing":
                winner.pop("_domain_guard_revision")
            else:
                winner["_domain_guard_revision"] = wrapper.Int64(13)
            self.rows[row["_id"]] = winner
            self.winner_before = copy.deepcopy(winner)
            raise support.DuplicateKeyError("synthetic distinct race winner")
    h.db.receipts = WinnerRows()
    assert h.submit() == {"state": "pending"}
    assert h.executions == 0
    assert next(iter(h.db.receipts.rows.values())) == h.db.receipts.winner_before
    assert not any(kind == "update" for kind, *_ in h.db.receipts.calls)


@pytest.mark.parametrize("kind", ["ordinary", "cancelled"])
def test_post_insert_error_preserves_scope_cleanup_and_original_revision(support, wrapper, kind):
    h = registration(support, wrapper, True)
    h.commit_effect = False
    h.execute_error = RuntimeError("synthetic") if kind == "ordinary" else support.asyncio.CancelledError()
    req = support.request()
    if kind == "cancelled":
        with pytest.raises(support.asyncio.CancelledError):
            h.submit(req=req)
    else:
        assert h.submit(req=req) == {"state": "pending"}
    assert not hasattr(req.state, wrapper._DOMAIN_OPERATION_ATTRIBUTE)
    assert h.executions == 1
    assert h.receipt() == {"state": "pending"}
    assert h.executions == 1
    assert next(iter(h.db.receipts.rows.values()))["_domain_guard_revision"] == 0


def test_initialized_row_still_requires_native_binding_and_exact_guard(support, wrapper):
    h = registration(support, wrapper, True)
    h.submit()
    scope = support.original(wrapper)
    row = h.db.receipts.rows[scope["receipt_key"]["_id"]]
    h.db.client = object()
    session = support.GuardSession(h.db.client)
    view = support.GuardView(session)
    kwargs = dict(locator=scope["receipt_key"], expected_scope=scope,
                  expected_plan_digest=row["operation_plan_digest"], session=session, view=view)
    support.held(lambda: support.run(wrapper.guard_domain_operation(h.db, **kwargs)))
    assert row["_domain_guard_revision"] == 0 and wrapper._DOMAIN_GUARD_BINDINGS == ()
    h.db.receipts = support.GuardRows(wrapper, h.db.receipts.rows)
    def attempt(db, actual_session, actual_view):
        assert db is h.db and actual_session is session and actual_view is view and view.active
        return str(session.epoch).encode()
    wrapper._DOMAIN_GUARD_BINDINGS = (wrapper._DomainGuardBinding(db=h.db,
        session_type=support.GuardSession, attempt_id=attempt,
        contracts={k: wrapper.version({"synthetic_only": k}) for k in wrapper._DOMAIN_GUARD_CONTRACTS}),)
    witness = support.run(wrapper.guard_domain_operation(h.db, **kwargs))
    wrapper.require_domain_operation_guard(witness, db=h.db, **kwargs)
    assert type(row["_domain_guard_revision"]) is wrapper.Int64 and row["_domain_guard_revision"] == 1
    assert h.db.receipts.updates == [{"$set": {"_domain_guard_revision": wrapper.Int64(1)}}]
    session.epoch += 1
    support.held(lambda: wrapper.require_domain_operation_guard(witness, db=h.db, **kwargs))
