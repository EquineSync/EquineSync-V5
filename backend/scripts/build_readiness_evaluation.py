#!/usr/bin/env python3
"""Render the readiness evaluation report (FD-2026-09-09-29).

    python backend/scripts/build_readiness_evaluation.py            # writes docs/READINESS_EVALUATION_REPORT.md
    python backend/scripts/build_readiness_evaluation.py --check    # exit 1 if the committed report is stale
                                                                    # or the rubric has findings

Read-only against the repository apart from the report file it writes.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import readiness_rubric as rubric  # noqa: E402

DEFAULT_OUTPUT = ROOT / "docs" / "READINESS_EVALUATION_REPORT.md"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Render the readiness evaluation report.")
    parser.add_argument("--out", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--check", action="store_true", help="verify the committed report and exit nonzero on drift")
    args = parser.parse_args(argv)

    report = rubric.evaluate(ROOT)
    text = rubric.render_markdown(report)
    out = Path(args.out)
    if args.check:
        current = out.read_text(encoding="utf-8") if out.exists() else ""
        stale = current != text
        for f in report["findings"]:
            print(f"finding: {f['item']} {f['rule']}: {f['detail']}")
        print(f"rubric valid: {report['rubric_valid']}; report {'STALE' if stale else 'current'}")
        return 0 if report["rubric_valid"] and not stale else 1
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    c = report["counts"]
    print(f"wrote {out}: {report['item_count']} items, launch_ready={c['launch_ready']} gated={c['gated']} "
          f"not_ready={c['not_ready']} deferred={c['deferred']}, findings={len(report['findings'])}")
    return 0 if report["rubric_valid"] else 1


if __name__ == "__main__":
    sys.exit(main())
