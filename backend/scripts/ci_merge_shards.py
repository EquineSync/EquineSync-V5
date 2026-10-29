"""Merge the backend suite's parallel CI shards into the inputs the known-failure gate reads.

CircleCI runs the non-live suite split across N machines. Each shard writes
``<shards>/<index>/junit.xml``, ``pytest-output.txt`` and ``pytest-exit-code.txt``.
This script combines them into exactly what one unsplit run produces, so
``backend/tests/ci_known_failure_gate.py`` judges the whole suite unchanged:

- one JUnit ``<testsuite>`` holding every shard's testcases, with summed
  tests/failures/errors/skipped attributes;
- a pytest output file whose final line is the summed terminal summary
  (``N failed, N passed, ... in Ts``), parsed with the gate's own parser;
- the worst shard exit code.

It refuses, rather than guessing, when a shard is missing, a shard's report
cannot be parsed, or two shards report the same testcase. The gate still checks
the merged inventory against a fresh collection of the whole suite, so a
dropped test file fails the gate, never passes quietly.

    python backend/scripts/ci_merge_shards.py --shards shards --expected 4 --out .
"""
from __future__ import annotations

import argparse
import importlib.util
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_GATE_PATH = ROOT / "backend" / "tests" / "ci_known_failure_gate.py"
_spec = importlib.util.spec_from_file_location("ci_known_failure_gate", _GATE_PATH)
gate = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
# Dataclasses in the gate look their module up in sys.modules.
sys.modules.setdefault("ci_known_failure_gate", gate)
_spec.loader.exec_module(gate)

COUNT_KEYS = ("tests", "failures", "errors", "skipped")
# Terminal order pytest itself uses; labels the gate's parser accepts.
SUMMARY_ORDER = (("failed", "failed"), ("passed", "passed"), ("skipped", "skipped"),
                 ("deselected", "deselected"), ("errors", "errors"),
                 ("passing_subtests", "subtests passed"))


class ShardError(ValueError):
    pass


def _shard_dirs(shards: Path, expected: int) -> list[Path]:
    if expected < 1:
        raise ShardError("expected shard count must be at least 1")
    if not shards.is_dir():
        raise ShardError(f"shard directory {shards} does not exist")
    names = {p.name for p in shards.iterdir() if p.is_dir()}
    wanted = [str(i) for i in range(expected)]
    if names != set(wanted):
        raise ShardError(f"expected shards {wanted}, found {sorted(names)}")
    return [shards / name for name in wanted]


def _no_tests_ran(output: Path) -> bool:
    lines = [line.strip() for line in output.read_text(encoding="utf-8").splitlines() if line.strip()]
    return bool(lines) and "no tests ran" in lines[-1]


def merge(shards: Path, expected: int, out: Path) -> dict:
    dirs = _shard_dirs(shards, expected)
    cases: list[ET.Element] = []
    seen: dict[str, str] = {}
    totals = {key: 0 for key in COUNT_KEYS}
    suite_time = 0.0
    summary = {key: 0 for key, _ in SUMMARY_ORDER}
    longest = 0.0
    exit_codes: list[int] = []
    combined_output: list[str] = []

    for shard in dirs:
        output = shard / "pytest-output.txt"
        junit = shard / "junit.xml"
        exit_file = shard / "pytest-exit-code.txt"
        for required in (output, exit_file):
            if not required.is_file():
                raise ShardError(f"shard {shard.name}: {required.name} missing")
        text = exit_file.read_text(encoding="utf-8").strip()
        if not text.isdigit():
            raise ShardError(f"shard {shard.name}: exit code {text!r} is not a number")
        exit_codes.append(int(text))
        combined_output.append(f"===== shard {shard.name} =====\n" + output.read_text(encoding="utf-8"))

        if _no_tests_ran(output) and not junit.is_file():
            continue
        if not junit.is_file():
            raise ShardError(f"shard {shard.name}: junit.xml missing")
        try:
            suite = gate._suite_for_junit(junit)
            gate.parse_junit(junit)  # same structural checks the gate applies
            parsed = gate.parse_pytest_summary(output)
        except ValueError as exc:
            raise ShardError(f"shard {shard.name}: {exc}") from exc

        for key in COUNT_KEYS:
            totals[key] += int(suite.get(key))
        suite_time += float(suite.get("time") or 0)
        for case in suite.findall("testcase"):
            nodeid = gate._nodeid_for_case(case)
            if nodeid in seen:
                raise ShardError(f"testcase {nodeid} reported by shards {seen[nodeid]} and {shard.name}")
            seen[nodeid] = shard.name
            cases.append(case)
        for key, _ in SUMMARY_ORDER:
            summary[key] += getattr(parsed, key)
        last = [line for line in output.read_text(encoding="utf-8").splitlines() if line.strip()][-1]
        seconds = last.rsplit(" in ", 1)[-1].split("s", 1)[0]
        try:
            longest = max(longest, float(seconds))
        except ValueError:
            pass

    root = ET.Element("testsuites")
    merged = ET.SubElement(root, "testsuite", {
        "name": "pytest", **{key: str(totals[key]) for key in COUNT_KEYS},
        "time": f"{suite_time:.3f}",
    })
    merged.extend(cases)
    out.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(root).write(out / "junit-backend.xml", encoding="utf-8", xml_declaration=True)

    parts = [f"{summary[key]} {label}" for key, label in SUMMARY_ORDER
             if summary[key] or key == "passed"]
    final_line = f"{', '.join(parts)} in {longest:.2f}s"
    (out / "pytest-output.txt").write_text("\n".join(combined_output).rstrip("\n")
                                          + f"\n===== merged {expected} shards =====\n{final_line}\n",
                                          encoding="utf-8")
    worst = max(exit_codes) if exit_codes else 0
    (out / "pytest-exit-code.txt").write_text(f"{worst}\n", encoding="utf-8")
    return {"cases": len(cases), "summary": final_line, "exit_code": worst, **totals}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--shards", type=Path, required=True)
    parser.add_argument("--expected", type=int, required=True)
    parser.add_argument("--out", type=Path, default=Path("."))
    args = parser.parse_args(argv)
    try:
        result = merge(args.shards, args.expected, args.out)
    except ShardError as exc:
        print(f"shard merge refused: {exc}", file=sys.stderr)
        return 2
    print(f"merged {args.expected} shards: {result['cases']} testcases; {result['summary']}; "
          f"worst exit code {result['exit_code']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
