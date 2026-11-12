"""Split the backend suite across CI runners and merge the results for the gate.

The non-live backend suite took ~42 minutes on one runner by 31 Oct 2026
(10,989 cases, no hotspot: every test over 5 s adds up to 3.1 min, the largest
file to 1.6 min), so the backend gate took ~47 minutes. It now runs as N shard
jobs on separate runners, each with its own MongoDB replica set, and a final
job merges their reports and runs ``backend/tests/ci_known_failure_gate.py``
unchanged.

Shards are whole files, so each shard's ``pytest <files> -m "not live"``
counts (passed, failed, deselected, subtests ...) add up exactly to a single
run's; the merge only sums them. Files are balanced by their measured time
(``backend/tests/ci_shard_durations.json``; a file not in it weighs the median)
with a deterministic longest-first assignment, and every test file lands in
exactly one shard. The files that grade the frontend production build stay
together, so only one shard builds the bundle.

Commands (standard library only):

  plan      --shards N                     print every shard's files and weight
  split     --shards N --index K [--out F] [--github-output F]
  merge     --shards N --dir D --junit F --output F --exit-code F
  durations --junit F                      per-file seconds from a JUnit report
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, Iterable, List, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[2]
TESTS = "backend/tests"
DURATIONS = ROOT / TESTS / "ci_shard_durations.json"

# Tests that read frontend/build (core/rf16_pwa_native_app_store_readiness.py);
# a test pins that every test file importing that module is listed here.
FRONTEND_BUILD_FILES = (
    "backend/tests/test_frontend_source_boundaries.py",
    "backend/tests/test_native_shell_store_posture.py",
    "backend/tests/test_rf16_pwa_native_app_store_readiness.py",
)

# The shard holding FRONTEND_BUILD_FILES also builds the bundle: 1.5 to 3 minutes more job time than
# the other shards in green main runs 43154842941 and 43150840106 (12 Nov 2026). The split counts
# it, so that shard is given less test time.
FRONTEND_BUILD_SECONDS = 180.0

# Per-shard artifact file names (the workflow uploads these; merge reads them).
SHARD_FILES = "shard-files.txt"
SHARD_JUNIT = "junit-shard.xml"
SHARD_OUTPUT = "pytest-output-shard.txt"
SHARD_EXIT = "pytest-exit-code.txt"

_SUMMARY = re.compile(r"(.+) in (\d+(?:\.\d+)?)s(?: \(\d+:\d{2}:\d{2}\))?")
_LABELS = {"passed": "passed", "failed": "failed", "error": "errors", "errors": "errors",
           "skipped": "skipped", "deselected": "deselected", "warning": "warnings",
           "warnings": "warnings", "subtests passed": "subtests passed",
           "xfailed": "xfailed", "xpassed": "xpassed"}
_ORDER = ("failed", "passed", "skipped", "deselected", "xfailed", "xpassed", "errors",
          "warnings", "subtests passed")


# ── the split ────────────────────────────────────────────────────────────

def test_files(root: Path = ROOT) -> List[str]:
    """Every test module pytest collects under backend/tests, as repo-relative paths."""
    return sorted(str(p.relative_to(root)) for p in (root / TESTS).rglob("test_*.py")
                  if "__pycache__" not in p.parts)


def load_durations(path: Path = DURATIONS) -> Dict[str, float]:
    return {k: float(v) for k, v in json.loads(path.read_text(encoding="utf-8")).items()}


def plan(files: Sequence[str], durations: Dict[str, float], shards: int) -> List[List[str]]:
    """Deterministic longest-first assignment of whole files to ``shards`` bins."""
    if shards < 1:
        raise ValueError("shards must be at least 1")
    known = [durations[f] for f in files if f in durations]
    default = statistics.median(known) if known else 1.0
    weight = {f: durations.get(f, default) for f in files}
    pinned = [f for f in FRONTEND_BUILD_FILES if f in weight]
    items: List[Tuple[float, str, List[str]]] = []
    if pinned:
        items.append((sum(weight[f] for f in pinned) + FRONTEND_BUILD_SECONDS, pinned[0], pinned))
    items += [(weight[f], f, [f]) for f in files if f not in pinned]
    items.sort(key=lambda item: (-item[0], item[1]))   # heaviest first; name breaks ties
    bins: List[List[str]] = [[] for _ in range(shards)]
    loads = [0.0] * shards
    for load, _name, group in items:
        index = loads.index(min(loads))                 # lowest load; lowest index on a tie
        bins[index].extend(group)
        loads[index] += load
    return [sorted(b) for b in bins]


def shard_weight(files: Iterable[str], durations: Dict[str, float]) -> float:
    """A shard's planned seconds: its files' measured time, plus the frontend build if it holds those files."""
    files = list(files)
    known = list(durations.values())
    default = statistics.median(known) if known else 1.0
    build = FRONTEND_BUILD_SECONDS if any(f in FRONTEND_BUILD_FILES for f in files) else 0.0
    return sum(durations.get(f, default) for f in files) + build


# ── the merge ────────────────────────────────────────────────────────────

def parse_summary(text: str) -> Tuple[Dict[str, int], float]:
    """Counts and seconds from pytest's final summary line (the gate's format)."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        raise ValueError("pytest output is empty")
    line = lines[-1]
    banner = re.fullmatch(r"=+ (.+) =+", line)
    if banner:
        line = banner.group(1)
    match = _SUMMARY.fullmatch(line)
    if not match:
        raise ValueError(f"pytest final summary is missing or malformed: {line[:120]!r}")
    counts: Dict[str, int] = {}
    for token in match.group(1).split(", "):
        item = re.fullmatch(r"(\d+) (.+)", token)
        if item is None or item.group(2) not in _LABELS:
            raise ValueError(f"unsupported pytest summary count: {token!r}")
        key = _LABELS[item.group(2)]
        if key in counts:
            raise ValueError(f"duplicate pytest summary count: {key}")
        counts[key] = int(item.group(1))
    return counts, float(match.group(2))


def summary_line(counts: Dict[str, int], seconds: float) -> str:
    parts = [f"{counts[k]} {k}" for k in _ORDER if counts.get(k)]
    if not any(counts.get(k) for k in ("passed", "failed", "errors", "skipped")):
        parts.insert(0, "0 passed")
    whole = int(seconds)
    clock = f"{whole // 3600}:{whole % 3600 // 60:02d}:{whole % 60:02d}"
    return f"{'=' * 20} {', '.join(parts)} in {seconds:.2f}s ({clock}) {'=' * 20}"


def merge_junit(paths: Sequence[Path]) -> ET.Element:
    """One <testsuites><testsuite>, as the gate requires, with the shards' cases and summed counts."""
    totals = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    seconds = 0.0
    merged = ET.Element("testsuite", {"name": "pytest"})
    for path in paths:
        root = ET.parse(path).getroot()
        suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
        if len(suites) != 1:
            raise ValueError(f"{path}: expected exactly one testsuite")
        suite = suites[0]
        for key in totals:
            value = suite.get(key, "0")
            if not re.fullmatch(r"\d+", value):
                raise ValueError(f"{path}: testsuite {key} is not a count")
            totals[key] += int(value)
        seconds += float(suite.get("time") or 0)
        for child in suite:
            if child.tag == "testcase":
                merged.append(child)
    for key, value in totals.items():
        merged.set(key, str(value))
    merged.set("time", f"{seconds:.3f}")
    wrapper = ET.Element("testsuites")
    wrapper.append(merged)
    return wrapper


def merge(shards: int, directory: Path, expected_files: Sequence[str]) -> Tuple[ET.Element, str, str]:
    """(merged JUnit, merged pytest output, combined exit code) from ``directory/shard-K/``.

    Refuses a missing shard, a test file in two shards, or a test file in none.
    """
    seen: Dict[str, int] = {}
    junits, outputs, exits = [], [], []
    counts: Dict[str, int] = {}
    seconds = 0.0
    for index in range(1, shards + 1):
        folder = directory / f"shard-{index}"
        for name in (SHARD_FILES, SHARD_JUNIT, SHARD_OUTPUT, SHARD_EXIT):
            if not (folder / name).is_file():
                raise ValueError(f"shard {index} is missing {name} (did the shard job finish?)")
        for line in (folder / SHARD_FILES).read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            if line in seen:
                raise ValueError(f"{line} ran in shard {seen[line]} and shard {index}")
            seen[line] = index
        text = (folder / SHARD_OUTPUT).read_text(encoding="utf-8")
        shard_counts, shard_seconds = parse_summary(text)
        for key, value in shard_counts.items():
            counts[key] = counts.get(key, 0) + value
        seconds += shard_seconds
        exits.append((folder / SHARD_EXIT).read_text(encoding="utf-8").strip() or "empty")
        junits.append(folder / SHARD_JUNIT)
        outputs.append(f"{'#' * 20} shard {index} of {shards} (exit {exits[-1]}) {'#' * 20}\n{text.rstrip()}\n")
    missing = sorted(set(expected_files) - set(seen))
    extra = sorted(set(seen) - set(expected_files))
    if missing or extra:
        raise ValueError(f"shard files do not cover the suite exactly: missing={missing[:5]} "
                         f"({len(missing)}) unexpected={extra[:5]} ({len(extra)})")
    # One code when every shard agrees; otherwise every shard's, so an interrupted
    # shard (exit 2) is not hidden behind another shard's ordinary failures (exit 1).
    exit_code = exits[0] if len(set(exits)) == 1 else " ".join(
        f"shard{index}={code}" for index, code in enumerate(exits, 1))
    output = "\n".join(outputs) + "\n" + summary_line(counts, seconds) + "\n"
    return merge_junit(junits), output, exit_code


# ── durations ────────────────────────────────────────────────────────────

def durations_from_junit(path: Path) -> Dict[str, float]:
    root = ET.parse(path).getroot()
    per: Dict[str, float] = {}
    for case in root.iter("testcase"):
        parts = (case.get("classname") or "").split(".")
        module = next((i for i, part in enumerate(parts) if part.startswith("test_")), None)
        if module is None:
            continue
        name = "/".join(parts[: module + 1]) + ".py"
        per[name] = per.get(name, 0.0) + float(case.get("time") or 0)
    return {k: round(v, 1) for k, v in sorted(per.items())}


# ── command line ─────────────────────────────────────────────────────────

def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p_plan = sub.add_parser("plan")
    p_plan.add_argument("--shards", type=int, required=True)
    p_split = sub.add_parser("split")
    p_split.add_argument("--shards", type=int, required=True)
    p_split.add_argument("--index", type=int, required=True)
    p_split.add_argument("--out", type=Path)
    p_split.add_argument("--github-output", type=Path)
    p_merge = sub.add_parser("merge")
    p_merge.add_argument("--shards", type=int, required=True)
    p_merge.add_argument("--dir", type=Path, required=True)
    p_merge.add_argument("--junit", type=Path, required=True)
    p_merge.add_argument("--output", type=Path, required=True)
    p_merge.add_argument("--exit-code", type=Path, required=True)
    p_dur = sub.add_parser("durations")
    p_dur.add_argument("--junit", type=Path, required=True)
    args = parser.parse_args(argv)

    if args.command == "durations":
        print(json.dumps(durations_from_junit(args.junit), indent=1, sort_keys=True))
        return 0
    durations = load_durations()
    files = test_files()
    bins = plan(files, durations, args.shards)
    if args.command == "plan":
        for index, shard in enumerate(bins, 1):
            print(f"shard {index}: {len(shard)} files, {shard_weight(shard, durations) / 60:.1f} min")
        return 0
    if args.command == "split":
        if not 1 <= args.index <= args.shards:
            raise SystemExit("--index must be between 1 and --shards")
        mine = bins[args.index - 1]
        if not mine:
            # pytest with no paths would collect from the repository root instead.
            raise SystemExit(f"shard {args.index} of {args.shards} has no test files")
        text = "\n".join(mine) + "\n"
        if args.out:
            args.out.write_text(text, encoding="utf-8")
        else:
            sys.stdout.write(text)
        if args.github_output:
            build = any(f in FRONTEND_BUILD_FILES for f in mine)
            with args.github_output.open("a", encoding="utf-8") as stream:
                stream.write(f"needs_frontend_build={'true' if build else 'false'}\n")
                stream.write(f"file_count={len(mine)}\n")
        print(f"shard {args.index} of {args.shards}: {len(mine)} files, "
              f"{shard_weight(mine, durations) / 60:.1f} min estimated", file=sys.stderr)
        return 0
    try:
        junit, output, exit_code = merge(args.shards, args.dir, files)
    except ValueError as error:
        print(f"merge refused: {error}", file=sys.stderr)
        return 1
    ET.ElementTree(junit).write(args.junit, encoding="utf-8", xml_declaration=True)
    args.output.write_text(output, encoding="utf-8")
    args.exit_code.write_text(exit_code + "\n", encoding="utf-8")
    print(f"merged {args.shards} shards: {summary_line(*parse_summary(output))}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
