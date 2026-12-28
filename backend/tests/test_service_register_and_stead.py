"""FD-2026-09-09-20 and FD-2026-09-09-04 — the service provider register with
the retention table and deletion SLAs, and the Stead decision note with
accession by exact bytes.

Founder decisions, 9 Sep 2026 (with the same-day clarification that
Supabase is not used and is only an approved provider for later): these
tests pin the register's content against the decision text, the RF14 proof
row that reads it, the Stead note's supersession rule, and the accession
script's byte-exact record.

No database, no network.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from scripts import stead_accession  # noqa: E402

REGISTER = ROOT / "docs" / "SERVICE_PROVIDER_REGISTER.md"
STEAD = ROOT / "docs" / "STEAD_DECISION_NOTE.md"
DECISIONS = ROOT / "docs" / "FOUNDER_DECISIONS_2026-09-09.md"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# FD-20: the register
# ---------------------------------------------------------------------------

def test_register_records_r2_atlas_and_supabase_as_approved_but_unused():
    text = _read(REGISTER)
    assert "FD-2026-09-09-20" in text
    assert "Cloudflare R2" in text and "MongoDB Atlas" in text
    supabase_row = next(line for line in text.splitlines() if line.startswith("| **Supabase**"))
    assert "approved, not used" in supabase_row and "no data is held" in supabase_row
    assert "STORAGE_PROVIDER=r2" in text and "backend/storage.py" in text
    # Every provider the runtime is configured for has a row.
    for provider in ("Stripe", "Resend", "Twilio", "DocuSign", "OpenAI", "Render", "Vercel", "Sentry", "GitHub",
                     "Firebase Cloud Messaging", "RevenueCat"):
        assert f"| {provider} |" in text, provider
    assert "Twilio" in text and "TWILIO_SMS_ENABLED=false" in text  # SMS stays off (FD-18)
    assert "FD-OPS-036" in text  # vault policy: secrets never in the repo


def test_register_carries_the_decided_retention_table_and_slas():
    text = _read(REGISTER)
    for needle in (
        "| Active customer records", "while the account is active",
        "| Deleted-user private-draft export | 30 days after closure",
        "Account records are not exported after deletion",
        "| Soft-delete recovery | 30 days",
        "| Legal and audit records", "| 7 years |",
        "Complete within 90 days of the request unless a legal hold applies",
        "## 3. Archival and deletion SLAs",
        "| Irreversible deletion | 90-day target, subject to legal hold |",
        "Legal hold |",
        "Provider offboarding |",
    ):
        assert needle in text, needle
    # L26: production Atlas snapshots have different retention periods by frequency.
    backup = next(line for line in text.splitlines() if line.startswith("| Routine backups |"))
    for interval in ("every 6 hours for 7 days", "daily for 7 days", "weekly for 4 weeks",
                     "monthly for 12 months", "yearly for 1 year"):
        assert interval in backup, interval
    for qualification in ("Observed 13 Dec 2026", "30 days unless provider defaults require longer", "a 7-day restore window",
                          "existing snapshots expire on their original schedules"):
        assert qualification in backup, qualification
    assert "a snapshot can still contain the record after 90 days" in text
    # Founder 31-2 (14 Nov 2026): no export of account records after deletion; only frozen private drafts by code.
    assert "Deleted-user export window" not in text and "within the 30-day export window" not in text
    # Honest about what is built: the retention job exists and is dry run
    # until the founder flips RETENTION_JOB_APPLY (docs/DATA_RETENTION_JOB.md).
    assert "No automated deletion or archival job exists yet" not in text
    assert "backend/core/retention.py" in text and "POST /admin/retention/run" in text
    assert "RETENTION_JOB_APPLY=true" in text and "docs/DATA_RETENTION_JOB.md" in text
    assert "PIA v0.4" in text


def test_rf14_reads_the_register_and_the_decision_docs_point_to_it():
    rf14 = _read(BACKEND / "core" / "rf14_documents_signatures_storage_consolidation.py")
    assert 'service_register = _read(root, "docs/SERVICE_PROVIDER_REGISTER.md")' in rf14
    assert 'key="storage_retention_register_recorded"' in rf14
    assert "Accepted by FD-2026-09-09-20" in rf14
    cutover = _read(ROOT / "docs" / "V5_PRODUCTION_CUTOVER_PLAN.md")
    assert "docs/SERVICE_PROVIDER_REGISTER.md" in cutover
    retention_job = next(line for line in cutover.splitlines() if line.startswith("| Retention and deletion job"))
    guide = _read(ROOT / "docs" / "DATA_RETENTION_JOB.md")
    staged_activation = guide.split("## 4. Staged automation at cutover", 1)[1].split("## 5.", 1)[0]
    register = _read(REGISTER)
    implementation = register.split("## 4. Where the code stands today", 1)[1].split("\n## ", 1)[0]
    admin_apply = next(line for line in implementation.splitlines() if "POST /admin/retention/run" in line)
    assert "the irreversible-deletion SLA is met" not in admin_apply
    assert "beyond the 90-day target" in admin_apply
    for instruction in (admin_apply, retention_job, staged_activation):
        assert "meets the deletion SLA" not in instruction
        assert "the SLAs in the register's section 3 are met" not in instruction
        assert "eligible live records and objects" in instruction
        assert "Atlas snapshots expire independently" in instruction
    decisions = _read(DECISIONS)
    fd20 = next(line for line in decisions.splitlines() if line.startswith("| FD-2026-09-09-20 |"))
    assert "docs/SERVICE_PROVIDER_REGISTER.md" in fd20 and "Recorded" in fd20


# ---------------------------------------------------------------------------
# FD-04: Stead
# ---------------------------------------------------------------------------

def test_stead_note_records_supersession_until_an_accession_exists():
    """Both branches of FD-2026-09-09-04 are on the record: the supersession
    that held from 9 to 20 Sep 2026, and the byte-exact accession of the
    V0.3.1 material the founder supplied on 20 Sep, with the V5 component
    accessioned beside it."""
    import hashlib, json
    text = _read(STEAD)
    assert "FD-2026-09-09-04" in text and ("Status: `ACCESSIONED`" in text or "Status: `LIVE ON PRODUCTION`" in text)
    assert "explicitly superseded by the V5 implementation record" in text
    assert "backend/scripts/stead_accession.py" in text
    row = next(line for line in text.splitlines() if line.startswith("| 0.3.1 |"))
    assert "docs/stead/STEAD_V0.3.1_ACCESSION.json" in row and "Supersession lifted" in row
    v5 = next(line for line in text.splitlines() if line.startswith("| 1.0.0 (V5) |"))
    assert "docs/stead/STEAD_V5_1.0.0_ACCESSION.json" in v5
    record = json.loads(_read(ROOT / "docs" / "stead" / "STEAD_V0.3.1_ACCESSION.json"))
    artifact = ROOT / "docs" / "stead" / "v0.3.1"
    on_disk = sorted(p.relative_to(artifact).as_posix() for p in artifact.rglob("*") if p.is_file())
    assert [f["path"] for f in record["files"]] == on_disk and record["version"] == "0.3.1"
    for f in record["files"]:
        assert hashlib.sha256((artifact / f["path"]).read_bytes()).hexdigest() == f["sha256"], f["path"]
    assert record["manifest_sha256"] in text
    decisions = _read(DECISIONS)
    fd04 = next(line for line in decisions.splitlines() if line.startswith("| FD-2026-09-09-04 |"))
    assert "docs/STEAD_DECISION_NOTE.md" in fd04


# The in-app AI assistant's own files (FD-2026-12-18-01, 18 Dec 2026): the only
# new places that may name Stead. A path is the assistant's when it is one of
# these files or sits under one of these directories; any other file naming
# Stead must be listed by path, with its reason, in the test below.
ASSISTANT_STEAD_FILES = frozenset({
    "backend/routes/assistant_chat.py",
    "frontend/src/pages/AskStead.jsx", "frontend/src/pages/AskStead.test.jsx",
})
ASSISTANT_STEAD_DIRS = ("backend/core/assistant/", "frontend/src/components/assistant/")
ASSISTANT_STEAD_TESTS = "backend/tests/test_assistant_"


def _assistant_file(rel: str) -> bool:
    if rel in ASSISTANT_STEAD_FILES or rel.startswith(ASSISTANT_STEAD_DIRS):
        return True
    return rel.startswith(ASSISTANT_STEAD_TESTS) and rel.endswith(".py") and "/" not in rel[len(ASSISTANT_STEAD_TESTS):]


def _files_naming_stead(root: Path) -> list:
    """Every source or docs file under ``root`` with a line naming Stead."""
    hits = []
    # Source and docs only: CI logs and build outputs in the working tree
    # (collection logs list this test file's own name) are not the product.
    roots = [root / "backend", root / "frontend" / "src", root / "docs", root / "scripts"]
    candidates = [p for r in roots if r.exists() for p in r.rglob("*")] + list(root.glob("*.md"))
    ordinary = ("instead", "steady", "steadi", "homestead", "steadfast", "bedstead",
                # references to the note, the script, and this test by name
                "stead_decision_note", "stead_accession", "register_and_stead", "stead_options_note")
    for path in candidates:
        if not path.is_file() or "node_modules" in path.parts or "__pycache__" in path.parts:
            continue
        if path.suffix not in {".py", ".md", ".js", ".jsx", ".json", ".txt", ".yml", ".yaml", ".html"}:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for line in text.splitlines():
            lowered = line.lower()
            if "stead" in lowered and not any(w in lowered for w in ordinary):
                hits.append(path.relative_to(root).as_posix())
                break
    return hits


def test_stead_scan_admits_only_the_assistants_own_files(tmp_path):
    """FD-2026-12-18-01 lets the in-app AI assistant's own files name Stead.
    Every other file that names it, on any surface, still fails the scan:
    a near-miss directory, the drafts route, the menu list, a payment page."""
    assistant = ["backend/core/assistant/tools.py", "backend/routes/assistant_chat.py",
                 "backend/tests/test_assistant_chat.py", "frontend/src/components/assistant/AssistantPanel.jsx",
                 "frontend/src/pages/AskStead.jsx", "frontend/src/pages/AskStead.test.jsx"]
    others = ["backend/routes/ai_assistant.py", "backend/tests/test_assistant_chat/helpers.py",
              "backend/tests/test_assistant_notes.md",
              "frontend/src/components/assistants/Panel.jsx", "frontend/src/lib/roleNavigation.js",
              "frontend/src/pages/AskSteadAdmin.jsx", "frontend/src/pages/Billing.jsx"]
    for rel in assistant + others:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('const label = "Ask Stead";\n', encoding="utf-8")
    found = _files_naming_stead(tmp_path)
    assert sorted(found) == sorted(assistant + others)
    assert sorted(rel for rel in found if not _assistant_file(rel)) == sorted(others)


def test_repository_holds_no_stead_component():
    """Stead lives only where FD-2026-09-20-29 and FD-2026-12-18-01 authorize
    it: the policy helper, the component directory (accessioned by exact bytes
    under docs/stead/), the two approved surface cards and the two pages that
    mount them, the launch wave, the brand marketing scripts, their tests, the
    records, and the in-app AI assistant's own files (``_assistant_file``).
    Any other file naming Stead, in particular any page on a denied surface,
    fails this test. The denylist tests themselves are
    frontend/src/lib/steadPolicy.test.js and the component tests beside it."""
    hits = [rel for rel in _files_naming_stead(ROOT) if not _assistant_file(rel)]
    allowed = {"docs/STEAD_DECISION_NOTE.md", "docs/FOUNDER_DECISIONS_2026-09-09.md",
               # the AI assistant decision (FD-2026-12-18-01)
               "docs/FOUNDER_DECISIONS_2026-12-18.md",
               "docs/FOUNDER_DECISIONS_2026-09-20.md", "docs/FOUNDER_DIRECTIVE_QUEUE.md",
               "docs/G1_COMPLETION_PLAN.md", "docs/STEAD_OPTIONS_NOTE_2026-09-20.md",
               "docs/GATE_CLOSE_DATES_PROPOSAL_2026-09-20.md",
               "docs/stead/STEAD_V5_1.0.0_ACCESSION.json", "docs/stead/STEAD_V5_ACCESSION_EVIDENCE_2026-09-20.md",
               "docs/stead/STEAD_V0.3.1_ACCESSION.json",
               "docs/stead/GATE_D_SCREENSHOTS_2026-09-21.md", "docs/stead/gate_d_2026-09-21/results.json",
               "backend/scripts/stead_gate_d_capture.py",
               "docs/stead/v0.3.1/EquineSync_Core_Navigation_Visual_System_PIA_Section_V0_3_1_Founder_Approved.md",
               "backend/scripts/stead_accession.py", "backend/tests/test_service_register_and_stead.py",
               # the Codex APG-00 review evidence names this test module's tests; kept byte-exact for its checksum
               "docs/admin_portal/reviews/codex_2026-10-13/EquineSync_APG00_Codex_Review_Evidence_2026-10-13.json",
               # Codex #403 approval evidence cites backend/scripts/stead_gate_d_capture.py by path (byte-exact)
               "docs/admin_portal/reviews/codex_pr403_approval_de7124c_2026-10-13/preservation_review.py",
               "docs/admin_portal/reviews/codex_pr403_approval_de7124c_2026-10-13/preservation_review.json",
               "docs/admin_portal/reviews/codex_pr415_rework_0fc1595_2026-10-15/jest_summary.json",
               "docs/admin_portal/reviews/codex_pr415_approval_8c3d40d_2026-10-15/artifact_and_r41502_review.json",
               # Codex #416 approval: its review of these guard exceptions quotes the guarded term (byte-exact)
               "docs/admin_portal/reviews/codex_pr416_approval_6c65ce6_2026-10-15/pack_guard_review.json",
               # Codex #417 final-head approval: its allowlist integrity review quotes the guarded term (byte-exact)
               "docs/admin_portal/reviews/codex_pr417_final_head_approval_6b6a0fc_2026-10-15/integrity_review.json",
               "docs/admin_portal/reviews/codex_pr403_approval_de7124c_2026-10-13/"
               "EquineSync_PR403_Codex_Approval_de7124c_Evidence_2026-10-13.json",
               # the authorized implementation (FD-2026-09-20-29)
               "frontend/src/lib/steadPolicy.js", "frontend/src/lib/steadPolicy.test.js",
               "frontend/src/components/stead/Stead.jsx", "frontend/src/components/stead/stead.css",
               "frontend/src/components/Stead.test.jsx",
               "frontend/src/components/dashboard/EmptyBarnCard.jsx", "frontend/src/components/dashboard/EmptyBarnCard.test.jsx",
               "frontend/src/components/dashboard/EmptyBarnCard.truth.test.jsx",
               "frontend/src/components/onboarding/SetupCompletePanel.jsx", "frontend/src/components/onboarding/SetupCompletePanel.test.jsx",
               "frontend/src/pages/Dashboard.jsx", "frontend/src/pages/Onboarding.jsx",
               # the launch wave, V5 Stead 1.1.0 (founder answer, 8 Nov 2026: "Yes, once a day")
               # (mounted from LaunchMoment.jsx so the app root never names Stead)
               "frontend/src/components/stead/SteadLaunchWave.jsx", "frontend/src/components/LaunchMoment.jsx",
               "frontend/src/components/SteadLaunchWave.test.jsx",
               "backend/scripts/stead_wave_frames.py",
               "docs/stead/STEAD_V5_1.1.0_ACCESSION.json", "docs/stead/STEAD_LAUNCH_WAVE_2026-11-08.md",
               # brand animations with Stead (founder, 17 Nov 2026: "Yes, build all"): marketing
               # videos cut from the accessioned V0.3.1 strips, never the app or its surfaces
               "scripts/build_brand_animations.py", "scripts/tests/test_brand_animations.py",
               "docs/brand/marketing/animation/README.md", "docs/brand/marketing/animation/contrast.json",
               # the same marketing art in the colour-scheme kit and the brand book's Stead sheet
               "scripts/build_brand_scheme_kit.py", "scripts/build_brand_book.py",
               "scripts/tests/test_brand_book_web_motion.py",
               # the design reference (FF-47-R009) records each stylesheet's type rules by file, stead.css's
               # among them; only its own test reads it, so it puts Stead on no surface
               "frontend/src/lib/designReference.json"}
    assert set(hits) <= allowed, sorted(set(hits) - allowed)
    # the latest accession record (1.1.0) covers exactly the component
    # directory, by exact bytes; the 1.0.0 files it grew from are unchanged
    import hashlib, json
    record = json.loads(_read(ROOT / "docs" / "stead" / "STEAD_V5_1.1.0_ACCESSION.json"))
    component = ROOT / "frontend" / "src" / "components" / "stead"
    on_disk = sorted(p.relative_to(component).as_posix() for p in component.rglob("*") if p.is_file())
    assert [f["path"] for f in record["files"]] == on_disk and record["version"] == "1.1.0"
    for f in record["files"]:
        assert hashlib.sha256((component / f["path"]).read_bytes()).hexdigest() == f["sha256"], f["path"]
    first = json.loads(_read(ROOT / "docs" / "stead" / "STEAD_V5_1.0.0_ACCESSION.json"))
    assert {f["path"] for f in first["files"]} == {"Stead.jsx", "stead-default.png", "stead.css"}
    for f in first["files"]:
        assert hashlib.sha256((component / f["path"]).read_bytes()).hexdigest() == f["sha256"], f["path"]
    note = _read(STEAD)
    assert first["manifest_sha256"] in note and "FD-2026-09-20-29" in note
    v11 = next(line for line in note.splitlines() if line.startswith("| 1.1.0 (V5) |"))
    assert record["manifest_sha256"] in v11 and "docs/stead/STEAD_V5_1.1.0_ACCESSION.json" in v11


def test_wave_frames_are_derived_from_the_accessioned_strip(tmp_path):
    """The three launch-wave poses in the component directory are what
    backend/scripts/stead_wave_frames.py derives from the accessioned V0.3.1
    wave strip, so the shipped frames trace to the founder's artwork. Pixels
    are compared premultiplied (colour weighted by alpha), within two levels
    not file bytes: PNG compression may differ by platform or Pillow build
    while the image does not, and un-premultiplied colour at near-transparent
    edge pixels would turn a one-level drift into a large one. The shipped
    bytes themselves are pinned by the 1.1.0 accession."""
    import numpy as np
    from PIL import Image
    from scripts import stead_wave_frames
    source = ROOT / "docs" / "stead" / "v0.3.1" / "Equine Sync Stead Wave.jpeg"
    assert stead_wave_frames.main(["--source", str(source), "--out", str(tmp_path)]) == 0
    component = ROOT / "frontend" / "src" / "components" / "stead"
    names = [name for _, name in stead_wave_frames.FRAMES]
    assert names == ["stead-wave-rest.png", "stead-wave-lift.png", "stead-wave-reach.png"]
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(names)
    for name in names:
        made = np.asarray(Image.open(tmp_path / name).convert("RGBa"), dtype=np.int16)
        shipped = np.asarray(Image.open(component / name).convert("RGBa"), dtype=np.int16)
        assert made.shape == shipped.shape == (360, 360, 4), name
        # two: one level of drift in both colour and alpha moves a premultiplied value by two
        assert int(np.abs(made - shipped).max()) <= 2, name


def test_accession_record_is_byte_exact_and_stable(tmp_path):
    artifact = tmp_path / "stead-v0.3.1"
    (artifact / "lib").mkdir(parents=True)
    (artifact / "README.md").write_bytes(b"Stead V0.3.1\n")
    (artifact / "lib" / "core.js").write_bytes(b"export const stead = 1;\n")
    record = stead_accession.build_record(artifact, version="0.3.1")
    assert record["component"] == "Stead" and record["version"] == "0.3.1"
    assert record["decision"] == "FD-2026-09-09-04" and record["supersession"] == "lifted"
    assert [f["path"] for f in record["files"]] == ["README.md", "lib/core.js"]
    assert record["files"][0]["bytes"] == 13
    assert record["files"][0]["sha256"] == hashlib.sha256(b"Stead V0.3.1\n").hexdigest()
    assert record["file_count"] == 2 and record["total_bytes"] == 13 + 24
    first = record["manifest_sha256"]
    # Same bytes, same names: the same accession id. One byte changed: a different one.
    assert stead_accession.build_record(artifact, version="0.3.1")["manifest_sha256"] == first
    (artifact / "lib" / "core.js").write_bytes(b"export const stead = 2;\n")
    assert stead_accession.build_record(artifact, version="0.3.1")["manifest_sha256"] != first
    # A single file accessions too; an empty or missing artifact is refused.
    single = stead_accession.build_record(artifact / "README.md", version="0.3.1")
    assert single["file_count"] == 1 and single["files"][0]["path"] == "README.md"
    (tmp_path / "empty").mkdir()
    for bad in (tmp_path / "empty", tmp_path / "missing"):
        try:
            stead_accession.build_record(bad, version="0.3.1")
        except (FileNotFoundError, ValueError):
            continue
        raise AssertionError(f"expected a refusal for {bad}")


def test_accession_cli_writes_the_record_and_touches_nothing_else(tmp_path):
    artifact = tmp_path / "stead"
    artifact.mkdir()
    (artifact / "a.bin").write_bytes(b"\x00\x01\x02")
    out = tmp_path / "out" / "STEAD_V0.3.1_ACCESSION.json"
    result = subprocess.run(
        [sys.executable, str(BACKEND / "scripts" / "stead_accession.py"), "--artifact", str(artifact),
         "--version", "0.3.1", "--output", str(out)],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "accession record written" in result.stdout and "manifest_sha256=" in result.stdout
    record = json.loads(out.read_text(encoding="utf-8"))
    assert record["files"] == [{"path": "a.bin", "bytes": 3, "sha256": hashlib.sha256(b"\x00\x01\x02").hexdigest()}]
    assert sorted(p.name for p in artifact.iterdir()) == ["a.bin"]  # the artifact is untouched
    missing = subprocess.run(
        [sys.executable, str(BACKEND / "scripts" / "stead_accession.py"), "--artifact", str(tmp_path / "nope"),
         "--version", "0.3.1"], capture_output=True, text=True, check=False)
    assert missing.returncode == 2 and "artifact not found" in missing.stderr
