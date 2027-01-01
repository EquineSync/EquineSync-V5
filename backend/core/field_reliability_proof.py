from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.source_boundary_checks import frontend_test_fixture_imports


ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class SourceMarker:
    key: str
    label: str
    path: str
    required_terms: tuple[str, ...]
    note: str


@dataclass(frozen=True)
class CapabilityProbe:
    key: str
    label: str
    paths: tuple[str, ...]
    terms: tuple[str, ...]
    expected: str
    note: str
    bounded_paths: tuple[str, ...] = ()


SOURCE_MARKERS: tuple[SourceMarker, ...] = (
    SourceMarker(
        key="task_queue",
        label="Task completion queue",
        path="frontend/src/lib/taskSync.js",
        required_terms=(
            "localStorage",
            "enqueueComplete",
            "enqueueSkip",
            "enqueueBulkComplete",
            "client_completion_id",
        ),
        note="Task complete/skip/bulk-complete have a local retry queue (since WS-D4 an adapter over writeQueue.js).",
    ),
    SourceMarker(
        key="write_queue",
        label="Shared field write queue (WS-D4)",
        path="frontend/src/lib/writeQueue.js",
        required_terms=(
            "equine_write_queue_v1",
            "setWriteQueueContext",
            "_expectedUser",
            'window.addEventListener("online"',
            "client_write_id",
            "queued_at",
            "held",
            "never silently lost, never silently duplicated",
        ),
        note="One queue for task completion and the D4 field writes: idempotent client id, visible unsent and failed states, held-for-review on a 202 conflict.",
    ),
    SourceMarker(
        key="task_idempotency",
        label="Task completion idempotency",
        path="backend/task_engine.py",
        required_terms=(
            "client_completion_id",
            '[("task_id", 1), ("client_completion_id", 1)]',
            "unique=True",
            "return existing",
        ),
        note="Server side duplicate completion protection is keyed by task and client completion id.",
    ),
    SourceMarker(
        key="today_filter_recovery",
        label="Today filter recovery",
        path="frontend/src/pages/Today.jsx",
        required_terms=(
            "equine_today_filter",
            "sessionStorage",
            "phone-lock",
            "enqueueComplete",
            "enqueueBulkComplete",
        ),
        note="The Today view restores its active filter after remount or phone-lock style interruption.",
    ),
    SourceMarker(
        key="quick_add_drafts",
        label="QuickAdd draft preservation",
        path="frontend/src/components/QuickAddSheet.jsx",
        required_terms=(
            "useProtectedDraft",
            "quickAddRecoveryAdapter",
            "await recovery.preserve",
            "await recovery.complete",
        ),
        note="Registered QuickAdd raw inputs use authorized encrypted private recovery; preservation is separate from domain submission and configuration remains gated.",
    ),
    SourceMarker(
        key="horseops_drafts",
        label="HorseOps draft preservation",
        path="frontend/src/pages/CareLedgerTab.jsx",
        required_terms=(
            "useProtectedDraft",
            'adapter: "care_daily_check"',
            "subjectId: horseId",
            "await recovery.preserve",
        ),
        note="Daily care raw inputs use protected per-person/facility/horse recovery; existing care submission queue authority is unchanged.",
    ),
    SourceMarker(
        key="protected_private_journal", label="Protected private recovery journal",
        path="frontend/src/lib/protectedDraftJournal.js",
        required_terms=("AES-GCM", "tx.oncomplete", "validateContext", "_expectedUser", "_expectedBarn", "conflict_archive", "async complete"),
        note="Bounded ciphertext draft journal with authorized keys, durable commit, retained branches and known-completion markers; not a domain outbox or offline bootstrap.",
    ),
    SourceMarker(
        key="protected_recovery_authority", label="Recovery authorization and activation gate",
        path="backend/core/input_recovery.py",
        required_terms=("INPUT_RECOVERY_ENABLED", "INPUT_RECOVERY_RETENTION_POLICY_ID", "INPUT_RECOVERY_KEYRING_JSON", "async def authorize", "source_version", "expected_revision"),
        note="Source presence does not prove activation, key custody, retention approval, executed device acceptance, or deployment.",
    ),
    SourceMarker(
        key="mobile_readiness_scaffold",
        label="Mobile readiness scaffold",
        path="frontend/src/pages/MobileReadiness.jsx",
        required_terms=(
            "equinesync_offline_action_queue",
            "Stage Offline",
            "/feature-modules/offline-sync",
            "localStorage",
        ),
        note="A planning surface can stage local offline-action examples, but it is not a universal sync engine.",
    ),
    SourceMarker(
        key="offline_sync_backlog",
        label="Offline sync backlog record",
        path="backend/routes/backlog.py",
        required_terms=(
            '"offline-sync"',
            "Offline Sync Queue",
            "offline_sync_queue",
            "Native background sync and conflict resolution remain app-layer work.",
        ),
        note="Backlog foundations document offline-sync metadata only and defer native conflict handling.",
    ),
)


CAPABILITY_PROBES: tuple[CapabilityProbe, ...] = (
    CapabilityProbe(
        key="service_worker_app_shell",
        label="Service worker app shell",
        paths=("frontend/src", "frontend/public"),
        terms=("serviceWorker.register", "navigator.serviceWorker.register", "workbox"),
        expected="absent",
        note="No launch-grade PWA app-shell offline implementation is claimed in BN18D.",
    ),
    CapabilityProbe(
        key="indexeddb_outbox",
        label="IndexedDB-backed universal outbox",
        paths=("frontend/src",),
        terms=("indexedDB", "openDB", "createObjectStore"),
        expected="absent",
        note="An authorized encrypted private-draft journal is present; it is not a universal domain outbox, cached reads, offline authentication or native sync.",
        # deviceClear.js (FF-39-R009, the lost-device clear) only deletes the app's databases and opens none;
        # test_rf16_pwa_native_app_store_readiness pins that it never opens or creates a store.
        bounded_paths=("frontend/src/lib/protectedDraftJournal.js", "frontend/src/lib/privateAttachments.js",
                       "frontend/src/lib/deviceClear.js"),
    ),
    CapabilityProbe(
        key="conflict_review_ui",
        label="Offline conflict review UI",
        paths=("frontend/src",),
        terms=("offline conflict", "conflict review", "sync-review", "merge conflict"),
        expected="absent",
        note="No broad merge or conflict-review surface. WS-D4 (FD-2026-09-20-06) adds only the narrow held-write review for daily checks, medication notes and incident reports.",
    ),
)


WORKFLOW_ROWS: tuple[dict[str, str], ...] = (
    {
        "workflow": "Today task list read",
        "current_state": "partial",
        "source": "Today page uses live task APIs plus filter recovery.",
        "launch_gate": "Founder must accept online-read limitation or approve read cache build.",
        "privacy": "staff/facility",
    },
    {
        "workflow": "Task complete",
        "current_state": "queued_write",
        "source": "taskSync queue plus task_engine client_completion_id idempotency.",
        "launch_gate": "Proof required only; narrow queued write exists.",
        "privacy": "staff/facility",
    },
    {
        "workflow": "Task skip/refuse",
        "current_state": "queued_write",
        "source": "taskSync enqueueSkip plus backend refusal endpoint idempotency.",
        "launch_gate": "Proof required only; narrow queued write exists.",
        "privacy": "staff/facility",
    },
    {
        "workflow": "Bulk task complete",
        "current_state": "queued_write",
        "source": "taskSync enqueueBulkComplete submits each task with client ids.",
        "launch_gate": "Proof required only; narrow queued write exists.",
        "privacy": "staff/facility",
    },
    {
        "workflow": "QuickAdd task or event draft",
        "current_state": "draft_only",
        "source": "Registered QuickAdd adapters use protected encrypted private draft recovery; no new queued domain writes.",
        "launch_gate": "Founder can accept draft-only limitation or approve queue build.",
        "privacy": "facility",
    },
    {
        "workflow": "HorseOps form draft",
        "current_state": "draft_only",
        "source": "Daily care and owner request adapters use protected encrypted private recovery; adjacent forms are not implied covered.",
        "launch_gate": "Founder can accept draft-only limitation or approve queue build.",
        "privacy": "horse/staff",
    },
    {
        "workflow": "Staff shift notes",
        "current_state": "online_only",
        "source": "No workflow-specific offline queue proof found.",
        "launch_gate": "Requires online-only acceptance or later draft/queue build.",
        "privacy": "staff/internal",
    },
    {
        "workflow": "Time clock / attendance",
        "current_state": "online_only",
        "source": "No offline clock reconciliation model found.",
        "launch_gate": "Requires explicit acceptance before launch if offered in pilot.",
        "privacy": "staff/payroll-like",
    },
    {
        "workflow": "Barn map / location board",
        "current_state": "online_only",
        "source": "No last-known-good read cache proof found.",
        "launch_gate": "Requires online-only acceptance or cached-read build.",
        "privacy": "facility",
    },
    {
        "workflow": "Horse list",
        "current_state": "online_only",
        "source": "No universal offline read cache proof found.",
        "launch_gate": "Requires online-only acceptance or cached-read build.",
        "privacy": "horse/facility",
    },
    {
        "workflow": "Horse profile view",
        "current_state": "online_only",
        "source": "HorseOps reads exist; offline read cache not proven.",
        "launch_gate": "Requires online-only acceptance or owner-safe cached-read build.",
        "privacy": "horse/owner",
    },
    {
        "workflow": "Daily care check",
        "current_state": "queued_write",
        "source": "WS-D4: POST/PATCH daily-checks take client_write_id; a repeat returns the original row; a queued same-window match is held for review; a late amendment is held for that review (FF-39-R006 D5).",
        "launch_gate": "Queued retry with idempotency and duplicate review (FD-2026-09-20-06); never a cached read.",
        "privacy": "horse care",
    },
    {
        "workflow": "Feed note",
        "current_state": "queued_write",
        "source": "WS-D4: rides task completion (client_completion_id) and feed daily checks (client_write_id).",
        "launch_gate": "Queued retry with idempotency and duplicate review (FD-2026-09-20-06).",
        "privacy": "horse care",
    },
    {
        "workflow": "Water note",
        "current_state": "queued_write",
        "source": "WS-D4: a water daily check with the client_write_id contract.",
        "launch_gate": "Queued retry with idempotency and duplicate review (FD-2026-09-20-06).",
        "privacy": "horse care",
    },
    {
        "workflow": "Hay / hay-net note",
        "current_state": "queued_write",
        "source": "WS-D4: a hay or hay-net daily check with the client_write_id contract; staff-only sensitivity unchanged.",
        "launch_gate": "Queued retry with idempotency and duplicate review (FD-2026-09-20-06).",
        "privacy": "horse care",
    },
    {
        "workflow": "Stall bedding note",
        "current_state": "queued_write",
        "source": "WS-D4: a bedding daily check with the client_write_id contract; staff-only sensitivity unchanged.",
        "launch_gate": "Queued retry with idempotency and duplicate review (FD-2026-09-20-06).",
        "privacy": "horse care",
    },
    {
        "workflow": "Medication log",
        "current_state": "queued_write",
        "source": "WS-D4: /medication-logs takes client_write_id; a queued note hitting the schedule-conflict rule is held (202) for review; a note after a voided slot is refused.",
        "launch_gate": "Queued retry for the administration note only; schedule edits stay online (FD-2026-09-20-06).",
        "privacy": "medical-like",
    },
    {
        "workflow": "Incident report",
        "current_state": "queued_write",
        "source": "WS-D4: /incidents takes client_write_id; the initial report is never dropped and a same-horse report within five minutes is flagged for review.",
        "launch_gate": "Queued retry for the initial report only; escalation stays online (FD-2026-09-20-06).",
        "privacy": "safety/legal",
    },
    {
        "workflow": "Owner request",
        "current_state": "online_only",
        "source": "Owner request surfaces exist; offline proof missing.",
        "launch_gate": "Requires online-only acceptance or privacy-safe queue build.",
        "privacy": "owner/facility",
    },
    {
        "workflow": "Owner portal view",
        "current_state": "online_only",
        "source": "Owner-safe projection exists; offline cache not proven.",
        "launch_gate": "Requires online-only acceptance or owner-safe cached-read build.",
        "privacy": "owner-safe horse data",
    },
    {
        "workflow": "Provider visit note",
        "current_state": "online_only",
        "source": "Provider surfaces exist; offline proof missing.",
        "launch_gate": "Requires online-only acceptance or provider queue build.",
        "privacy": "provider/horse",
    },
    {
        "workflow": "DocuSign send/status",
        "current_state": "provider_online_only",
        "source": "External signing provider requires live network.",
        "launch_gate": "Provider online-only is expected and should be documented.",
        "privacy": "legal/provider",
    },
    {
        "workflow": "Billing checkout / customer portal",
        "current_state": "provider_online_only",
        "source": "Stripe checkout and portal require live network.",
        "launch_gate": "Provider online-only is expected and should be documented.",
        "privacy": "billing/provider",
    },
    {
        "workflow": "Admin portal operations",
        "current_state": "online_only",
        "source": "Admin Portal is live-read/write control surface.",
        "launch_gate": "Online-only is recommended for launch.",
        "privacy": "platform/admin",
    },
)


def build_field_reliability_proof(root: Path | str | None = None) -> dict[str, Any]:
    base = Path(root) if root is not None else ROOT
    source_evidence = [_evaluate_source_marker(base, marker) for marker in SOURCE_MARKERS]
    capability_evidence = [_evaluate_capability_probe(base, probe) for probe in CAPABILITY_PROBES]

    issues: list[dict[str, str]] = []
    for item in source_evidence:
        if item["status"] != "present":
            issues.append({
                "severity": "blocker",
                "category": "source_evidence",
                "kind": "required_marker_missing",
                "message": f"{item['label']} source evidence is missing: {item['missing_terms']}",
            })

    for item in capability_evidence:
        if item["status"] == "absent":
            issues.append({
                "severity": "decision_required",
                "category": "offline_scope",
                "kind": item["key"],
                "message": item["note"],
            })
        elif item["status"] == "unexpected_present":
            issues.append({
                "severity": "warning",
                "category": "offline_scope",
                "kind": item["key"],
                "message": f"{item['label']} evidence was found unexpectedly; review before claiming BN18D is proof-only.",
            })

    workflow_counts = Counter(row["current_state"] for row in WORKFLOW_ROWS)
    for row in WORKFLOW_ROWS:
        if row["current_state"] in {"partial", "online_only"}:
            issues.append({
                "severity": "decision_required",
                "category": "workflow_scope",
                "kind": row["current_state"],
                "message": f"{row['workflow']}: {row['launch_gate']}",
            })

    issue_counts = Counter(issue["severity"] for issue in issues)
    status = "blocked" if issue_counts.get("blocker", 0) else "ready_for_founder_review"
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "overall_status": status,
        "source_evidence": source_evidence,
        "capability_evidence": capability_evidence,
        "workflow_rows": list(WORKFLOW_ROWS),
        "workflow_counts": dict(sorted(workflow_counts.items())),
        "issue_counts": dict(sorted(issue_counts.items())),
        "issues": issues,
        "scope": {
            "behavior_changes": "none",
            "database_writes": "none",
            "network_calls": "none",
            "founder_acceptance": "not_marked_by_script",
        },
    }


def render_field_reliability_report(report: dict[str, Any]) -> str:
    lines: list[str] = [
        "# Build-Next-18D Field Reliability / Offline Proof Report",
        "",
        f"Generated at: `{report['generated_at']}`",
        "",
        "## Scope",
        "",
        "Read-only source-evidence proof for field reliability, offline, draft, retry, and lock-screen recovery boundaries.",
        "No product behavior, backend route, database, provider, billing, owner projection, service-worker, native-mobile, or workflow-engine changes are performed by this report.",
        "",
        "## Overall",
        "",
        f"- Status: `{report['overall_status']}`",
        f"- Behavior changes: `{report['scope']['behavior_changes']}`",
        f"- Database writes: `{report['scope']['database_writes']}`",
        f"- Network calls: `{report['scope']['network_calls']}`",
        f"- Founder acceptance: `{report['scope']['founder_acceptance']}`",
        "",
        "## Issue Summary",
        "",
        "| Severity | Count |",
        "| --- | ---: |",
    ]
    for severity in ("blocker", "warning", "decision_required"):
        lines.append(f"| {severity} | {report['issue_counts'].get(severity, 0)} |")

    lines.extend([
        "",
        "## Source Evidence",
        "",
        "| Key | Label | Status | Path | Evidence |",
        "| --- | --- | --- | --- | --- |",
    ])
    for item in report["source_evidence"]:
        evidence = item["note"] if item["status"] == "present" else f"Missing: {item['missing_terms']}"
        lines.append(f"| {item['key']} | {item['label']} | {item['status']} | `{item['path']}` | {evidence} |")

    lines.extend([
        "",
        "## Launch-Grade Offline Capability Probe",
        "",
        "| Key | Label | Status | Evidence |",
        "| --- | --- | --- | --- |",
    ])
    for item in report["capability_evidence"]:
        lines.append(f"| {item['key']} | {item['label']} | {item['status']} | {item['note']} |")

    lines.extend([
        "",
        "## Workflow Matrix",
        "",
        "| Workflow | Current state | Source basis | Launch gate | Privacy class |",
        "| --- | --- | --- | --- | --- |",
    ])
    for row in report["workflow_rows"]:
        lines.append(
            f"| {row['workflow']} | {row['current_state']} | {row['source']} | {row['launch_gate']} | {row['privacy']} |"
        )

    lines.extend([
        "",
        "## Workflow State Counts",
        "",
        "| State | Count |",
        "| --- | ---: |",
    ])
    for state, count in report["workflow_counts"].items():
        lines.append(f"| {state} | {count} |")

    lines.extend([
        "",
        "## Issues And Founder Decisions",
        "",
        "| Severity | Category | Kind | Message |",
        "| --- | --- | --- | --- |",
    ])
    if report["issues"]:
        for issue in report["issues"]:
            lines.append(f"| {issue['severity']} | {issue['category']} | {issue['kind']} | {issue['message']} |")
    else:
        lines.append("| - | - | - | No issues found. |")

    lines.extend([
        "",
        "## BN18D Acceptance Boundary",
        "",
        "- BN18D may be accepted as evidence that narrow task completion retry/idempotency and draft preservation exist.",
        "- BN18D must not be used to claim full offline app support, universal cached reads, universal queued writes, provider offline support, or native lock-screen recovery.",
        "- Any online-only or partial workflow must be founder-accepted as a launch limitation or moved into a later implementation phase.",
        "",
    ])
    return "\n".join(lines)


def _evaluate_source_marker(base: Path, marker: SourceMarker) -> dict[str, Any]:
    absolute = base / marker.path
    text = _read_text(absolute)
    missing = [term for term in marker.required_terms if term not in text]
    return {
        "key": marker.key,
        "label": marker.label,
        "path": marker.path,
        "status": "present" if text and not missing else "missing",
        "missing_terms": ", ".join(missing),
        "note": marker.note,
    }


def _evaluate_capability_probe(base: Path, probe: CapabilityProbe) -> dict[str, Any]:
    matches: list[str] = []
    if probe.key == "indexeddb_outbox":
        matches.extend(frontend_test_fixture_imports(base))
    for relative in probe.paths:
        path = base / relative
        if path.is_file():
            candidates = [path]
        elif path.is_dir():
            candidates = [candidate for candidate in path.rglob("*") if candidate.is_file()]
        else:
            candidates = []
        for candidate in candidates:
            relative_name = str(candidate.relative_to(base))
            if relative_name in probe.bounded_paths or ".test." in candidate.name:
                continue
            text = _read_text(candidate)
            if any(term in text for term in probe.terms):
                matches.append(str(candidate.relative_to(base)))

    found = bool(matches)
    if probe.expected == "absent":
        status = "unexpected_present" if found else "absent"
    else:
        status = "present" if found else "missing"
    return {
        "key": probe.key,
        "label": probe.label,
        "status": status,
        "matches": matches,
        "note": probe.note if not matches else f"{probe.note} Matches: {', '.join(matches[:5])}",
    }


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (FileNotFoundError, IsADirectoryError, UnicodeDecodeError):
        return ""
