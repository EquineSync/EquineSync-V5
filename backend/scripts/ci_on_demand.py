"""Plan the draft and on-demand checks (.github/workflows/on-demand-checks.yml).

A draft pull request skips the backend shards, the gate and the component tests
(.github/workflows/ci.yml), so until it is marked ready its tests run only where
its author runs them. That workflow runs chosen tests on GitHub's runners:

  on every push to a draft   the source scans (below), with nothing to ask for
  when started by hand       named backend test files, the source scans or the
                             whole non-live suite; named component test files
                             or all of them

A source scan is a backend test file that reads files it does not own: it walks
the repository tree, it is named in ``ALSO``, or (left out only when every changed
file is under ``backend/``) it reads frontend source. Such a test can fail on a file
its author never opened, so a run of the tests near a change does not reach it,
and on a draft nothing else does either.

The choice is made per file, not per test: a file with one walking test runs
whole. A named list and the scans are split across up to ``MAX_PARTS`` runners
by measured time, with the planner the CI shards use; ``full`` is exactly CI's
split (backend/scripts/ci_shards.py), with the shard count read from ci.yml.

Commands (standard library only):

  plan   [--changed-files F] [--github-output F]
         reads ON_DEMAND_EVENT, ON_DEMAND_BACKEND, ON_DEMAND_BACKEND_FILES,
         ON_DEMAND_FRONTEND and ON_DEMAND_FRONTEND_FILES from the environment
  files  --kind files|scans|full --part K --parts N [--out F] [--github-output F]
         reads ON_DEMAND_BACKEND_FILES and ON_DEMAND_FRONTEND_CHANGED
  scans  [--no-frontend]            print the scan files, why, and their seconds

Every value that names a file comes from the environment, never from a command
line built by the workflow, and is checked against a fixed pattern and against
the files at the commit under test before anything runs.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import os
import re
import sys
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence

ROOT = Path(__file__).resolve().parents[2]


def _sibling(name: str):
    """The script beside this one, loaded once (tests load both by path)."""
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(f"{name}.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


ci_shards = _sibling("ci_shards")

BACKEND_KINDS = ("none", "files", "scans", "full")
FRONTEND_KINDS = ("none", "files", "all")

# A named list or the scans: planned seconds of tests per runner, and the most runners.
TARGET_SECONDS = 480.0
MAX_PARTS = 4
MAX_FILES = 400

_BACKEND_FILE = re.compile(r"backend/tests/(?:[A-Za-z0-9_-]+/)*test_[A-Za-z0-9_]+\.py")
_FRONTEND_FILE = re.compile(
    r"frontend/src/(?:[A-Za-z0-9_][A-Za-z0-9_.-]*/)*[A-Za-z0-9_][A-Za-z0-9_.-]*\.test\.jsx?")

_WALKS = re.compile(r"\.rglob\(|\.glob\(|os\.walk\(|\.iterdir\(|os\.listdir\(|os\.scandir\(")
_READS = re.compile(r"read_text\(|\bopen\(")

# Scans that walk nothing: each reads one registry, list or module that other changes must keep in step.
ALSO = {
    "backend/tests/test_ci_on_demand.py": "holds the on-demand workflow to ci.yml's settings",
    "backend/tests/test_dunning_test_environment.py": "loads core/lifespan.py with a closed import map",
    "backend/tests/test_permission_matrix_records.py": "reads the platform permission matrix",
    "backend/tests/test_platform_authority_h1.py": "every platform route needs a permission matrix row",
    "backend/tests/test_platform_authority_records.py": "reads the platform permission matrix",
}


class Refused(ValueError):
    """A request this script will not plan; the message says what to change."""


# ── what counts as a scan ────────────────────────────────────────────────

def scan_files(root: Path = ROOT, frontend_changed: bool = True) -> Dict[str, str]:
    """Each scan file at ``root`` and why it is one."""
    found: Dict[str, str] = {}
    for name in ci_shards.test_files(root):
        text = (root / name).read_text(encoding="utf-8", errors="replace")
        if _WALKS.search(text):
            found[name] = "walks the tree"
        elif name in ALSO:
            found[name] = ALSO[name]
        elif frontend_changed and "frontend" in text and _READS.search(text):
            found[name] = "reads frontend source"
    return found


# ── checking what was asked for ──────────────────────────────────────────

def _shown(name: str) -> str:
    return repr(name[:120])


def backend_files(text: str, root: Path = ROOT) -> List[str]:
    """The named backend test files, checked; sorted, each once."""
    names = sorted(set(text.split()))
    if not names:
        raise Refused("backend=files needs at least one file in backend_files")
    if len(names) > MAX_FILES:
        raise Refused(f"backend_files names {len(names)} files; over {MAX_FILES}, ask for backend=full")
    known = set(ci_shards.test_files(root))
    for name in names:
        if not _BACKEND_FILE.fullmatch(name):
            raise Refused(f"not a backend test file path: {_shown(name)} (expected backend/tests/test_<name>.py)")
        if name not in known:
            raise Refused(f"no such backend test file at this commit: {name}")
    return names


def frontend_files(text: str, root: Path = ROOT) -> List[str]:
    """The named component test files, checked; as paths under frontend/, sorted, each once."""
    names = sorted(set(text.split()))
    if not names:
        raise Refused("frontend=files needs at least one file in frontend_files")
    if len(names) > MAX_FILES:
        raise Refused(f"frontend_files names {len(names)} files; over {MAX_FILES}, ask for frontend=all")
    for name in names:
        if not _FRONTEND_FILE.fullmatch(name):
            raise Refused(f"not a component test file path: {_shown(name)} "
                          "(expected frontend/src/<path>.test.js or .test.jsx)")
        if not (root / name).is_file():
            raise Refused(f"no such component test file at this commit: {name}")
    return [name[len("frontend/"):] for name in names]


# ── the split ────────────────────────────────────────────────────────────

def full_shards(root: Path = ROOT) -> int:
    """The shard count CI runs at this commit, read from ci.yml's own commands."""
    text = (root / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    counts = set(re.findall(r"--shards (\d+)", text))
    if len(counts) != 1:
        raise Refused(f"ci.yml names {len(counts)} shard counts; expected one")
    return int(counts.pop())


def split(kind: str, names: Sequence[str] = (), frontend_changed: bool = True, root: Path = ROOT,
          durations: Optional[Mapping[str, float]] = None) -> List[List[str]]:
    """Every runner's files for one kind of backend run. No runner is empty and each file is in exactly one."""
    if durations is None:
        durations = ci_shards.load_durations(root / ci_shards.TESTS / "ci_shard_durations.json")
    durations = dict(durations)
    if kind == "full":
        return [part for part in ci_shards.plan(ci_shards.test_files(root), durations, full_shards(root)) if part]
    if kind == "scans":
        files = list(scan_files(root, frontend_changed))
        if not files:
            raise Refused("no scan files at this commit")
    elif kind == "files":
        files = list(names)
        if not files:
            raise Refused("no files named")
    else:
        raise Refused(f"unknown kind: {_shown(kind)}")
    wanted = math.ceil(ci_shards.shard_weight(files, durations) / TARGET_SECONDS)
    parts = max(1, min(MAX_PARTS, wanted, len(files)))
    return [part for part in ci_shards.plan(files, durations, parts) if part]


_LABEL = {"files": "named files", "scans": "source scans", "full": "shard"}


def matrix(kind: str, parts: int) -> Dict[str, List[Dict[str, object]]]:
    rows = []
    for part in range(1, parts + 1):
        alone = parts == 1 and kind != "full"
        rows.append({"kind": kind, "part": part, "parts": parts,
                     "name": _LABEL[kind] if alone else f"{_LABEL[kind]} {part} of {parts}"})
    return {"include": rows}


# ── the plan ─────────────────────────────────────────────────────────────

def make_plan(event: str, backend: str = "", backend_text: str = "", frontend: str = "",
              frontend_text: str = "", changed: Optional[Sequence[str]] = None, root: Path = ROOT,
              durations: Optional[Mapping[str, float]] = None) -> Dict[str, object]:
    """What one run does. ``changed`` is the pull request's changed paths, or None when they are not known.

    The ``frontend_changed`` output says whether the scans that read frontend source run: "false" only for a
    change wholly under backend/."""
    if event == "pull_request":
        # A push to a draft asks for nothing: it gets the scans, whatever the inputs say.
        backend, frontend, backend_text, frontend_text = "scans", "none", "", ""
        # The files that read frontend source are left out only when every changed path is under backend/.
        # Many of them read docs, scripts or workflows too, so "nothing under frontend/ changed" is not enough.
        frontend_changed = changed is None or any(not path.startswith("backend/") for path in changed)
    else:
        backend, frontend = backend or "none", frontend or "none"
        frontend_changed = True
        if backend not in BACKEND_KINDS:
            raise Refused(f"backend must be one of {', '.join(BACKEND_KINDS)}")
        if frontend not in FRONTEND_KINDS:
            raise Refused(f"frontend must be one of {', '.join(FRONTEND_KINDS)}")
        if backend == "none" and frontend == "none":
            raise Refused("nothing asked for: set backend or frontend")
    named = backend_files(backend_text, root) if backend == "files" else []
    components = frontend_files(frontend_text, root) if frontend == "files" else []
    parts = [] if backend == "none" else split(backend, named, frontend_changed, root, durations)
    lines = []
    if backend != "none":
        count = sum(len(part) for part in parts)
        lines.append(f"Backend: {_LABEL[backend] if backend != 'full' else 'the whole non-live suite'}, "
                     f"{count} files on {len(parts)} runner{'' if len(parts) == 1 else 's'}.")
        if backend == "scans" and not frontend_changed:
            lines.append("Every changed file is under backend/, so the scans that read frontend source are left out.")
    if frontend != "none":
        lines.append("Frontend: every component test." if frontend == "all"
                     else f"Frontend: {len(components)} named component test file{'' if len(components) == 1 else 's'}.")
    return {
        "backend": backend,
        "backend_matrix": matrix(backend, len(parts)) if parts else {"include": []},
        "backend_files": " ".join(named),
        "frontend": frontend,
        "frontend_files": " ".join(components),
        "frontend_changed": "true" if frontend_changed else "false",
        "summary": lines,
    }


def _write_outputs(path: Path, values: Mapping[str, object]) -> None:
    with path.open("a", encoding="utf-8") as stream:
        for key, value in values.items():
            text = value if isinstance(value, str) else json.dumps(value, separators=(",", ":"))
            if "\n" in text or "\r" in text:
                raise Refused(f"output {key} holds a line break")
            stream.write(f"{key}={text}\n")


def _changed(path: Optional[Path]) -> Optional[List[str]]:
    """The changed paths, or None when the list is missing: then nothing is left out."""
    if path is None or not path.is_file():
        return None
    return [line for line in path.read_text(encoding="utf-8", errors="replace").splitlines() if line]


def main(argv: Optional[Sequence[str]] = None, env: Optional[Mapping[str, str]] = None, root: Path = ROOT) -> int:
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p_plan = sub.add_parser("plan")
    p_plan.add_argument("--changed-files", type=Path)
    p_plan.add_argument("--github-output", type=Path)
    p_files = sub.add_parser("files")
    p_files.add_argument("--kind", choices=BACKEND_KINDS[1:], required=True)
    p_files.add_argument("--part", type=int, required=True)
    p_files.add_argument("--parts", type=int, required=True)
    p_files.add_argument("--out", type=Path)
    p_files.add_argument("--github-output", type=Path)
    p_scans = sub.add_parser("scans")
    p_scans.add_argument("--no-frontend", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "plan":
            planned = make_plan(env.get("ON_DEMAND_EVENT", ""), env.get("ON_DEMAND_BACKEND", ""),
                                env.get("ON_DEMAND_BACKEND_FILES", ""), env.get("ON_DEMAND_FRONTEND", ""),
                                env.get("ON_DEMAND_FRONTEND_FILES", ""), _changed(args.changed_files), root)
            summary = planned.pop("summary")
            if args.github_output:
                _write_outputs(args.github_output, planned)
            print("\n".join(summary))
            return 0
        if args.command == "scans":
            durations = ci_shards.load_durations(root / ci_shards.TESTS / "ci_shard_durations.json")
            found = scan_files(root, not args.no_frontend)
            for name, why in found.items():
                seconds = f"{durations[name]:6.1f}s" if name in durations else "     ? "
                print(f"{seconds}  {name}  ({why})")
            print(f"{len(found)} files, {ci_shards.shard_weight(found, durations) / 60:.1f} min estimated",
                  file=sys.stderr)
            return 0
        named = backend_files(env.get("ON_DEMAND_BACKEND_FILES", ""), root) if args.kind == "files" else []
        parts = split(args.kind, named, env.get("ON_DEMAND_FRONTEND_CHANGED", "true") != "false", root)
        if args.parts != len(parts) or not 1 <= args.part <= len(parts):
            raise Refused(f"part {args.part} of {args.parts} asked for, but this commit plans {len(parts)}")
        mine = parts[args.part - 1]
        text = "\n".join(mine) + "\n"
        if args.out:
            args.out.write_text(text, encoding="utf-8")
        else:
            sys.stdout.write(text)
        if args.github_output:
            build = any(name in ci_shards.FRONTEND_BUILD_FILES for name in mine)
            _write_outputs(args.github_output, {"needs_frontend_build": "true" if build else "false",
                                                "file_count": str(len(mine))})
        durations = ci_shards.load_durations(root / ci_shards.TESTS / "ci_shard_durations.json")
        print(f"{args.kind} {args.part} of {args.parts}: {len(mine)} files, "
              f"{ci_shards.shard_weight(mine, durations) / 60:.1f} min estimated", file=sys.stderr)
        return 0
    except Refused as error:
        print(f"refused: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
