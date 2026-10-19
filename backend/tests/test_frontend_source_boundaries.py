"""Source-report boundaries, using temporary text fixtures only (no app or DB)."""
from pathlib import Path
import pytest
from core.field_reliability_proof import CAPABILITY_PROBES, _evaluate_capability_probe
from core.rf15_offline_lock_screen_field_reliability import ABSENCE_CHECKS as RF15, _evaluate_absence_check as rf15
from core.rf16_pwa_native_app_store_readiness import ABSENCE_CHECKS as RF16, _evaluate_absence_check as rf16

CHECKS = [
    (_evaluate_capability_probe, next(c for c in CAPABILITY_PROBES if c.key == "indexeddb_outbox")),
    (rf15, next(c for c in RF15 if c.key == "indexeddb_universal_outbox")),
    (rf16, next(c for c in RF16 if c.key == "broad_offline_native_absent")),
]

@pytest.mark.parametrize("evaluate,check", CHECKS)
@pytest.mark.parametrize("statement", [
    "import { storage } from './testSupport/storage.test.fixture';",
    "export { storage } from './testSupport/storage.test.fixture';",
    "export * from '@/testSupport/storage.test.fixture';",
    "const storage = require('./testSupport/storage.test.fixture');",
    "const storage = import('./testSupport/storage.test.fixture');",
])
def test_runtime_test_fixture_import_is_not_hidden_by_test_filename(tmp_path, evaluate, check, statement):
    src = tmp_path / "frontend/src"
    (src / "testSupport").mkdir(parents=True)
    (src / "testSupport/storage.test.fixture.js").write_text("export const storage = { createObjectStore() {} };")
    (src / "runtime.js").write_text(statement)
    result = evaluate(tmp_path, check)
    assert result["status"] in {"present", "unexpected_present"}
    assert any("runtime.js" in item for item in result["matches"])

@pytest.mark.parametrize("evaluate,check", CHECKS)
def test_test_only_fixture_is_excluded_but_new_runtime_storage_still_blocks(tmp_path, evaluate, check):
    src = tmp_path / "frontend/src"
    (src / "testSupport").mkdir(parents=True)
    (src / "testSupport/storage.test.fixture.js").write_text("createObjectStore('test-only')")
    (src / "consumer.test.js").write_text("import './testSupport/storage.test.fixture';")
    assert evaluate(tmp_path, check)["status"] == "absent"
    (src / "newRuntimeStorage.js").write_text("indexedDB.open('ordinary-new-cache')")
    result = evaluate(tmp_path, check)
    assert result["status"] in {"present", "unexpected_present"}
    assert "frontend/src/newRuntimeStorage.js" in result["matches"]


def test_owner_request_note_exception_is_limited_to_returned_request_component():
    from core.source_boundary_checks import own_request_note_is_bounded
    root = Path(__file__).resolve().parents[2]
    source = (root / "frontend/src/pages/OwnerCareLedger.jsx").read_text()
    assert own_request_note_is_bounded(source)
    assert not own_request_note_is_bounded(source + "\nconst leaked = raw.staff_note;")
    assert not own_request_note_is_bounded(source.replace("{request.staff_note}", "{dailyCheck.staff_note}"))
    assert not own_request_note_is_bounded(source.replace("{request.staff_note}", "{JSON.stringify(request)}"))
    assert not own_request_note_is_bounded(source.replace("requests={data.recent_owner_requests}", "requests={data.raw_daily_checks}"))


@pytest.mark.parametrize("removed", [
    'api.post(`/horse-ledger/${encodeURIComponent(horseId)}/owner-service-requests`',
    'read(`/horse-ledger/${encodeURIComponent(horseId)}/owner-summary`)',
    'const read=useCareRead(',
    'if (r.data?.horse_id !== horseId)',
])
def test_rf7_missing_endpoint_or_current_reader_is_still_blocked(tmp_path, removed):
    from core.rf7_owner_client_portal_hardening import build_rf7_owner_client_portal_hardening
    root = Path(__file__).resolve().parents[2]
    paths = [
        'frontend/src/pages/OwnerPortal.jsx', 'frontend/src/pages/OwnerCareLedger.jsx',
        'backend/core/service_editor_commands.py', 'backend/routes/horse_ledger.py',
        'backend/routes/backlog.py', 'backend/routes/owner_updates.py',
        'docs/RF5_WEB_ENROLLMENT_ACCOUNT_HEALTH.md', 'docs/RF6_CANONICAL_SYSTEMS_CONSOLIDATION.md',
        'frontend/src/lib/enrollmentPaths.js',
    ]
    for name in paths:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((root / name).read_bytes())
    def row():
        return next(r for r in build_rf7_owner_client_portal_hardening(tmp_path)['rows']
                    if r.key == 'backend_owner_summary_and_request_contract_remains_safe')
    assert row().status == 'ready'
    target = tmp_path / 'frontend/src/pages/OwnerCareLedger.jsx'
    source = target.read_text()
    assert removed in source
    target.write_text(source.replace(removed, 'REMOVED_REQUIRED_CONTRACT'))
    assert row().status == 'blocked'


@pytest.mark.parametrize("additional", [
    "<RecentOwnerRequests requests={data.raw_daily_checks} />",
    "<RecentOwnerRequests requests={getRequests()} />",
    "<RecentOwnerRequests {...data} />",
    "<RecentOwnerRequests requests={data.recent_owner_requests} {...extra} />",
    "<RecentOwnerRequests requests={data.recent_owner_requests} requests={data.raw_daily_checks} />",
    "<RecentOwnerRequests requests={Data.recent_owner_requests} />",
    "<RecentOwnerRequests requests={data.Recent_Owner_Requests} />",
    "<RecentOwnerRequests requests={data.recent_owner_requests} showEmpty={otherValue} />",
    "<RecentOwnerRequests requests={data.recent_owner_requests}>{data.raw_daily_checks}</RecentOwnerRequests>",
    "<RecentOwnerRequests requests={data.recent_owner_requests} unexpected />",
])
def test_every_recent_owner_request_caller_must_use_only_the_scoped_source(additional):
    from core.source_boundary_checks import own_request_note_is_bounded
    root = Path(__file__).resolve().parents[2]
    source = (root / "frontend/src/pages/OwnerCareLedger.jsx").read_text()
    marker = "<RecentOwnerRequests requests={data.recent_owner_requests} />"
    assert marker in source
    assert not own_request_note_is_bounded(source.replace(marker, marker + "\n" + additional, 1))


def test_both_purpose_and_full_care_request_callers_remain_scoped_and_required():
    from core.source_boundary_checks import own_request_note_is_bounded
    root = Path(__file__).resolve().parents[2]
    source = (root / "frontend/src/pages/OwnerCareLedger.jsx").read_text()
    callers = ["<RecentOwnerRequests requests={data.recent_owner_requests} showEmpty />",
               "<RecentOwnerRequests requests={data.recent_owner_requests} />"]
    assert all(caller in source for caller in callers)
    assert own_request_note_is_bounded(source)
    for caller in callers:
        assert not own_request_note_is_bounded(source.replace(caller, caller.replace("data.recent_owner_requests", "data.raw_daily_checks"), 1))
    assert not own_request_note_is_bounded(source.replace(callers[0], "").replace(callers[1], ""))


def test_request_component_alias_cannot_silently_bypass_scoped_call_audit():
    from core.source_boundary_checks import own_request_note_is_bounded
    root = Path(__file__).resolve().parents[2]
    source = (root / "frontend/src/pages/OwnerCareLedger.jsx").read_text()
    assert not own_request_note_is_bounded(source + "\nconst OtherRequests = RecentOwnerRequests;\n<OtherRequests requests={data.raw_daily_checks} />")


@pytest.mark.parametrize("additional", [
    "<RecentOwnerRequests requests={request.raw_daily_checks} />",
    "<RecentOwnerRequests requests={getRequests(request)} />",
    "<RecentOwnerRequests {...request} />",
])
def test_nested_request_component_callers_are_also_audited(additional):
    from core.source_boundary_checks import own_request_note_is_bounded
    root = Path(__file__).resolve().parents[2]
    source = (root / "frontend/src/pages/OwnerCareLedger.jsx").read_text()
    marker = '<p className="break-words">{request.message}</p>'
    assert source.count(marker) == 1
    assert own_request_note_is_bounded(source)
    assert not own_request_note_is_bounded(source.replace(marker, marker + additional, 1))
