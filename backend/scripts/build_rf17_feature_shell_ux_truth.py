#!/usr/bin/env python3
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from core.rf17_feature_shell_ux_truth import (  # noqa: E402
    ROOT,
    build_rf17_feature_shell_ux_truth,
    render_rf17_report,
)


# V5 package: the RF17 module, script, and test, the sources the report reads, and the
# V5 references that replaced the V4 planning documents. The generated report is added
# under REPORT_PACKAGE_NAME when the package is written.
PACKAGE_FILES = [
    "backend/core/rf17_feature_shell_ux_truth.py",
    "backend/scripts/build_rf17_feature_shell_ux_truth.py",
    "backend/tests/test_rf17_feature_shell_ux_truth.py",
    "frontend/src/App.js",
    "frontend/src/lib/roleNavigation.js",
    "frontend/src/pages/AdvancedReports.jsx",
    "frontend/src/pages/GroupMessaging.jsx",
    "frontend/src/pages/Integrations.jsx",
    "frontend/src/pages/MobileReadiness.jsx",
    "frontend/src/pages/FormsSignatures.jsx",
    "docs/RF6_CANONICAL_SYSTEMS_CONSOLIDATION.md",
    "docs/role-intake/build_next_17c_role_journey_launch_trust_evidence.md",
    "docs/role-intake/build_next_17d_role_journey_cleanup_evidence.md",
    "docs/FOUNDER_DECISIONS_2026-09-09.md",
    "docs/READINESS_EVALUATION_REPORT.md",
]

REPORT_PACKAGE_NAME = "outputs/rf17_feature_shell_ux_truth_report.md"


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the RF17 feature-shell UX truth report.")
    parser.add_argument(
        "--output",
        default="outputs/rf17_feature_shell_ux_truth_report.md",
        help="Report output path.",
    )
    parser.add_argument(
        "--zip-output",
        default=None,
        help="Optional RF17 review package output path. Rebuilt after the report is written.",
    )
    parser.add_argument("--fail-on-blockers", action="store_true")
    args = parser.parse_args()

    report = build_rf17_feature_shell_ux_truth(ROOT)
    output_path = Path(args.output)
    if not output_path.is_absolute():
        output_path = ROOT / output_path
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(render_rf17_report(report), encoding="utf-8")

    if args.zip_output:
        zip_path = Path(args.zip_output)
        if not zip_path.is_absolute():
            zip_path = ROOT / zip_path
        _write_package(zip_path, report_path=output_path)
        print(f"RF17 package written: {zip_path}")

    blockers = report["issue_counts"].get("blocker", 0)
    print(f"RF17 report written: {output_path}")
    print(f"status={report['overall_status']} blockers={blockers}")
    if args.fail_on_blockers and blockers:
        return 1
    return 0


def _package_manifest() -> list[str]:
    return sorted(dict.fromkeys(PACKAGE_FILES))


def _write_package(zip_path: Path, report_path: Path | None = None) -> None:
    manifest = _package_manifest()
    missing = [item for item in manifest if not (ROOT / item).is_file()]
    if missing:
        raise FileNotFoundError(f"RF17 package manifest has missing files: {missing}")
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    if zip_path.exists():
        zip_path.unlink()
    with ZipFile(zip_path, "w", ZIP_DEFLATED) as zf:
        for item in manifest:
            zf.write(ROOT / item, item)
        if report_path is not None and report_path.is_file():
            zf.write(report_path, REPORT_PACKAGE_NAME)


if __name__ == "__main__":
    raise SystemExit(main())
