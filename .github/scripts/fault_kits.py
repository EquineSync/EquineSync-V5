#!/usr/bin/env python3
"""Planted-fault ("mutation") kits on GitHub's standard runners: the engine of .github/workflows/fault-kits.yml.

A kit is a faults.json in the format of the Mac 2 request folders (head, controls, faults, tests, jest_files,
pytest_files), committed as .fault-kit/faults.json in a commit whose only parent is the kit's head. That commit
may add only the kit and the files that run it (KIT_COMMIT_PATHS); every test runs on a clean checkout of the head.
.github/scripts/push_fault_kit.sh builds such a commit and pushes it as refs/heads/req/<name>.

Commands (standard library only):
  plan     check the kit against its head and split its faults into jobs
  clean    the clean run of the named files, then the controls; it stops at the first of these that is wrong
  faults   one job's faults: each named test alone on the clean tree first, then each fault
  summary  merge every job's results into one table and one JSON file

Counting, per fault (the rules the Mac 2 kits are read by). One edit is planted at a time and only the named test
is run, alone; the original bytes are written back after each call.
  caught          the named test failed on an assert of its own (F13). pytest: an AssertionError, pytest.fail or a
                  pytest.raises failure whose innermost frame in the repository is in the named test's own file
                  (fault_kit_probe.py records it). Jest: an expect() or Testing Library query failure whose
                  innermost frame under frontend/src is in the named test's own file.
  needs a ruling  not counted until a reviewer rules on it, and counted apart so "caught x of y" is not read as
                  final; neither kind is FQ3 by default. An error that is not an assert, raised in the named
                  test's own file: the row gives its type and line, and the app frame it came from. An assert
                  that failed in a helper in another test file: the row gives the helper's file and line, and the
                  test line that called it (a helper counts only under a ruling's conditions).
  not counted     the named test failed, but not on an assert of its own: a refusal or another error escaped from
                  the app, or the test timed out (FQ3); or (Jest) the failing expect() or query is not located in
                  the named test's file, or its location is unknown (F13).
  survived        the named test passed with the fault planted.
  invalid         no verdict: the named test did not pass alone on the clean tree, the call ran no test or several,
                  an error in collection, setup or teardown, a skip, an import, syntax or name error (never a
                  catch, even when JUnit records it as a <failure>), a time limit. Every name error (pytest's
                  NameError, Jest's ReferenceError) is never a catch, wherever it is raised: the fault broke a
                  name, not a behaviour, and the row says the fault needs rewriting as a change in behaviour. The
                  clean job's probe self-test (SELFTEST) shows this on every run that has server tests.
Each row also keeps the Mac 2 kit's own verdict (caught, passed, not run, never or other, and for a catch the
first line's kind), read as kit.py reads it, so a run here compares with a run there row by row. A control is
compared with that raw verdict, as the request-folder runner compares it.

The plan checks the counting rules before it reads the kit: count_selfcheck() reads and counts every recorded call
in COUNT_SELFCHECK, and a wrong verdict stops the kit.

The plan records the engine that scores the kit: the sha256 of this run's copies of ENGINE, each marked "same as
main" or "DIFFERENT" against main's copy (a file missing on main is DIFFERENT). A push runs the pusher's own
copies, so the result says which ran, and engine_gate() decides what that means: with all three files on main, a
run whose engine differs is INVALID; with none on main, the headline says "Engine: not on main yet" and the result
counts only by review against the request-folder runner; with only some on main, the run is INVALID.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

KIT = ".fault-kit/faults.json"
# What a kit commit may change on top of its head: the kit, and the workflow and the scripts that run it.
KIT_COMMIT_PATHS = (".fault-kit/", ".github/workflows/fault-kits.yml", ".github/scripts/fault_kits.py",
                    ".github/scripts/fault_kit_probe.py", ".github/scripts/push_fault_kit.sh")
TOOLS = ("fault_kits.py", "fault_kit_probe.py")
# The engine: the files whose copies decide how a kit is run and scored, as paths from the repository root.
ENGINE = (".github/workflows/fault-kits.yml", ".github/scripts/fault_kits.py", ".github/scripts/fault_kit_probe.py")
RULING = "needs a ruling"
ROWS_PER_JOB, MAX_JOBS = 6, 16
LIMIT, CLEAN_LIMIT = 600, 2400   # seconds for a call of one test, and for a clean run of whole files
EXPECT = ("caught", "passed", "not run")
ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
SHA = re.compile(r"^[0-9a-f]{40}$")

ANSI = re.compile(r"\x1b\[[0-9;]*m")
PY_NEVER = re.compile(r"^(ImportError|ModuleNotFoundError|SyntaxError|IndentationError|TabError|NameError|UnboundLocalError)\b")
PY_NAME = ("NameError", "UnboundLocalError")
JS_NEVER_IMPORT = re.compile(r"Cannot find module|SyntaxError")
JS_NEVER_NAME = re.compile(r"ReferenceError|is not defined")
JS_ASSERT = re.compile(r"^(Error: expect\(|TestingLibraryElementError|Error: Unable to find|Error: Found multiple)")
JS_FRAME = re.compile(r"\bat (?:[^\n(]*\()?([^()\s]+):(\d+):\d+\)?")
JS_HELPER = re.compile(r"(\.test\.|\.spec\.|__tests__/|test-?utils|testUtils|setupTests)")


def one(text):
    return " ".join(ANSI.sub("", str(text)).replace("|", "/").split())


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class Stop(Exception):
    pass


def git(tree, *args, check=True):
    done = subprocess.run(["git", "-C", str(tree), *args], capture_output=True, text=True)
    if check and done.returncode:
        raise Stop("git %s failed: %s" % (" ".join(args[:2]), one(done.stderr)[:200]))
    return done.stdout.strip()


def show(tree, rev, path):
    """The bytes of path at rev, or None."""
    done = subprocess.run(["git", "-C", str(tree), "show", "%s:%s" % (rev, path)], capture_output=True)
    return done.stdout if done.returncode == 0 else None


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def safe_path(path):
    return isinstance(path, str) and path and not path.startswith("/") and ".." not in path.split("/")


# ---------------------------------------------------------------------------------------------------------------
# The kit


def check_kit(kit, read):
    """Problems with a kit, read against its head (read(path) gives the bytes at the head, or None)."""
    if not isinstance(kit, dict):
        return ["faults.json is not a JSON object"]
    problems = []
    if not isinstance(kit.get("head"), str) or not SHA.match(kit["head"]):
        problems.append("head is not a full 40-character commit id")
    tests = kit.get("tests") if isinstance(kit.get("tests"), dict) else {}
    if not tests:
        problems.append("tests is missing or empty")
    files = {}
    for key in ("jest_files", "pytest_files"):
        value = kit.get(key, [])
        if not isinstance(value, list) or not all(safe_path(v) for v in value) or len(set(value)) != len(value):
            problems.append("%s is not a list of distinct relative paths" % key)
            value = []
        files[key] = value
    for path in files["jest_files"]:
        if read("frontend/" + path) is None:
            problems.append("jest file %s is not at the head (paths are relative to frontend/)" % path)
    for path in files["pytest_files"]:
        if read(path) is None:
            problems.append("pytest file %s is not at the head" % path)
    for key, test in tests.items():
        if not ID.match(key):
            problems.append("test key %r: use letters, digits, '.', '_' or '-'" % key)
        if not isinstance(test, dict) or test.get("runner") not in ("jest", "pytest") \
                or not safe_path(test.get("file")) or not isinstance(test.get("name"), str) or not test["name"]:
            problems.append("test %s needs runner (jest or pytest), file and name" % key)
            continue
        listed = files["jest_files" if test["runner"] == "jest" else "pytest_files"]
        if test["file"] not in listed:
            problems.append("test %s: %s is not in %s_files, so the clean run would not cover it"
                            % (key, test["file"], test["runner"]))
        if test["runner"] == "pytest":
            klass = class_of(read(test["file"]), test["name"])
            if klass:
                problems.append("test %s: %s is a test inside class %s in %s. A kit cannot name a test inside a class: "
                                "JUnit records its name without the class, so the clean run cannot find it. Name a "
                                "module-level test function." % (key, test["name"], klass, test["file"]))
    rows = []
    for part in ("controls", "faults"):
        value = kit.get(part, [])
        if not isinstance(value, list):
            problems.append("%s is not a list" % part)
            continue
        rows += [(part, item) for item in value]
    if not kit.get("faults"):
        problems.append("the kit has no faults")
    seen = set()
    for part, item in rows:
        if not isinstance(item, dict):
            problems.append("a row of %s is not an object" % part)
            continue
        rid = item.get("id")
        if not isinstance(rid, str) or not ID.match(rid):
            problems.append("row id %r: use letters, digits, '.', '_' or '-', at most 80" % rid)
            continue
        if rid in seen:
            problems.append("row id %s is used twice" % rid)
        seen.add(rid)
        if item.get("test") not in tests:
            problems.append("%s names test %r, which is not in tests" % (rid, item.get("test")))
        if part == "controls" and item.get("expect") not in EXPECT:
            problems.append("control %s: expect must be one of %s" % (rid, ", ".join(EXPECT)))
        old, new = item.get("old"), item.get("new")
        if not isinstance(old, str) or not isinstance(new, str) or not old or old == new:
            problems.append("%s: old must be a non-empty text and new a different one" % rid)
            continue
        if not safe_path(item.get("file")):
            problems.append("%s: file must be a relative path" % rid)
            continue
        data = read(item["file"])
        if data is None:
            problems.append("%s: %s is not at the head" % (rid, item["file"]))
        elif data.count(old.encode()) != 1:
            problems.append("%s: the anchor is in %s %d times, not once" % (rid, item["file"], data.count(old.encode())))
    per_job = kit.get("rows_per_job", ROWS_PER_JOB)
    if not isinstance(per_job, int) or isinstance(per_job, bool) or not 1 <= per_job <= 50:
        problems.append("rows_per_job must be a whole number from 1 to 50")
    return problems


def class_of(source, name):
    """The class a named pytest test is in, when the name is Class::test or the test is defined only inside a class."""
    if "::" in name:
        return name.split("::", 1)[0]
    if source is None:
        return None
    try:
        module = ast.parse(source)
    except (SyntaxError, ValueError):
        return None   # the clean run reports a file that does not parse
    base = name.split("[", 1)[0]
    functions = (ast.FunctionDef, ast.AsyncFunctionDef)
    if any(isinstance(node, functions) and node.name == base for node in module.body):
        return None
    for node in module.body:
        if isinstance(node, ast.ClassDef) and any(isinstance(m, functions) and m.name == base for m in node.body):
            return node.name
    return None


def sha256(path):
    """The sha256 of a file, or None when there is no such file."""
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def engine(root, main):
    """This run's copies of ENGINE (under root), each with its sha256 and "same as main" or "DIFFERENT", and the state."""
    files = []
    for path in ENGINE:
        mine = sha256(root / path)
        theirs = sha256(main / path) if main else None
        files.append({"path": path, "sha256": mine, "main_sha256": theirs,
                      "against_main": "same as main" if mine and mine == theirs else "DIFFERENT"})
    main_commit = git(main, "rev-parse", "HEAD", check=False) if main and (main / ".git").exists() else ""
    info = {"same_as_main": all(f["against_main"] == "same as main" for f in files), "main_commit": main_commit, "files": files}
    info["state"], info["problem"] = engine_gate(info)
    return info


def engine_gate(info):
    """(state, problem) for the engine that scored a run. A problem makes the run INVALID and is its first problem.
      same as main       all three files are on main, each the same: the result counts.
      not on main yet    none of the three is on main (every run before the workflow lands): the result counts only
                         by review against the request-folder runner.
      DIFFERENT from main  all three are on main and one or more differs: INVALID.
      partly on main     some are on main but not all: INVALID."""
    files = (info or {}).get("files") or []
    if len(files) != len(ENGINE):
        return "not recorded", "engine: not recorded, so the run cannot say which engine scored it"
    name = lambda f: f["path"].rsplit("/", 1)[-1]
    absent = [name(f) for f in files if f["main_sha256"] is None]
    if len(absent) == len(files):
        return "not on main yet", ""
    if absent:
        return "partly on main", ("engine: only partly on main (not on main: %s), so this run was not scored by the "
                                  "engine on main" % ", ".join(absent))
    differ = [name(f) for f in files if f["against_main"] != "same as main"]
    if differ:
        return "DIFFERENT from main", ("engine: DIFFERENT from main (%s); a result counts only with an engine that is the "
                                       "same as main's" % ", ".join(differ))
    return "same as main", ""


def engine_lines(info):
    """The engine line, then a table of the three files."""
    state, problem = engine_gate(info)
    if state == "not recorded":
        return ["Engine: not recorded; the run is INVALID."]
    at = " (main at `%s`)" % info["main_commit"] if info.get("main_commit") else ""
    name = lambda f: f["path"].rsplit("/", 1)[-1]
    if state == "same as main":
        first = "Engine: same as main%s." % at
    elif state == "not on main yet":
        first = ("Engine: not on main yet%s. None of the three files is on main, so this result counts only by review "
                 "against the request-folder runner." % at)
    elif state == "partly on main":
        first = "Engine: only partly on main (not on main: %s)%s; the run is INVALID, as no engine on main scored it." % (
            ", ".join(name(f) for f in info["files"] if f["main_sha256"] is None), at)
    else:
        first = ("Engine: DIFFERENT from main (%s)%s; the run is INVALID, as a result counts only with an engine that is "
                 "the same as main's." % (", ".join(name(f) for f in info["files"] if f["against_main"] != "same as main"), at))
    lines = [first, "", "| Engine file | sha256 in this run | Against main |", "|---|---|---|"]
    for f in info["files"]:
        against = f["against_main"]
        if against != "same as main":
            against += " (not on main)" if f["main_sha256"] is None else " (main: `%s`)" % f["main_sha256"]
        lines.append("| `%s` | `%s` | %s |" % (f["path"], f["sha256"] or "missing", against))
    return lines


def split(kit):
    """The faults in jobs: one runner a job, in the kit's order, the rows of one named test kept together up to a job's size."""
    tests, per_job = kit["tests"], kit.get("rows_per_job", ROWS_PER_JOB)
    groups = {}
    for item in kit["faults"]:
        groups.setdefault((tests[item["test"]]["runner"], item["test"]), []).append(item["id"])
    while True:
        chunks = []
        for runner in ("pytest", "jest"):
            current = []
            pieces = [ids[i:i + per_job] for (kind, _), ids in groups.items() if kind == runner
                      for i in range(0, len(ids), per_job)]
            for ids in pieces:
                if current and len(current) + len(ids) > per_job:
                    chunks.append((runner, current))
                    current = []
                current = current + ids
            if current:
                chunks.append((runner, current))
        if len(chunks) <= MAX_JOBS:
            return chunks
        per_job += 1


def plan(args):
    tree, out = Path(args.tree).resolve(), Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    outputs = {"has_kit": "false", "valid": "false", "head": "", "matrix": json.dumps({"include": []}),
               "chunks": "0", "clean_python": "false", "clean_node": "false"}
    lines = []
    kit_file = tree / KIT
    commit = git(tree, "rev-parse", "HEAD")
    # This run's own copies of the engine: the checkout this script runs from (the commit the workflow file came from).
    info = engine(Path(__file__).resolve().parents[2], Path(args.main).resolve() if args.main else None)
    result = {"kit_commit": commit, "ref": args.ref, "planned": now(), "valid": False, "problems": [], "engine": info}
    if not kit_file.is_file():
        lines.append("No fault kit in %s (no `%s`); nothing to run." % (commit[:12], KIT))
    else:
        outputs["has_kit"] = "true"
        problems = []
        try:
            kit = json.loads(kit_file.read_text(encoding="utf-8"))
        except ValueError as exc:
            kit, problems = {}, ["faults.json does not parse: %s" % exc]
        parents = git(tree, "rev-list", "--parents", "-n", "1", "HEAD").split()[1:]
        head = kit.get("head") if isinstance(kit, dict) else None
        if len(parents) != 1:
            problems.append("the kit commit must have exactly one parent, the kit's head (it has %d)" % len(parents))
        elif head != parents[0]:
            problems.append("the kit's head %s is not the kit commit's parent %s" % (head, parents[0]))
        else:
            changed = git(tree, "diff", "--name-only", "--no-renames", parents[0], "HEAD").splitlines()
            other = [p for p in changed if not any(p == k or (k.endswith("/") and p.startswith(k)) for k in KIT_COMMIT_PATHS)]
            if other:
                problems.append("the kit commit changes files a kit may not: %s" % ", ".join(other[:5]))
        if not problems:
            problems = check_kit(kit, lambda path: show(tree, head, path))
        # The counting rules first: a kit is scored only by a count() that gives every recorded read its verdict.
        checked, cases = count_selfcheck()
        result["count_selfcheck"] = {"status": "passed" if checked else "failed", "cases": cases}
        problems = ["count() self-check: %s gave %s, not %s: %s" % (c["case"], c["got"], c["want"], c["why"])
                    for c in cases if not c["passed"]] + problems
        result["problems"] = problems
        if problems:
            lines.append("**The kit is not valid**; nothing was run:")
            lines += ["- %s" % p for p in problems]
        else:
            chunks = split(kit)
            tests = kit["tests"]
            runners = {tests[i["test"]]["runner"] for i in kit.get("controls", [])}
            result.update(valid=True, head=head, controls=[i["id"] for i in kit.get("controls", [])],
                          faults=[{"id": i["id"], "test": i["test"], "runner": tests[i["test"]]["runner"]} for i in kit["faults"]],
                          chunks=[{"chunk": n, "runner": r, "ids": ids} for n, (r, ids) in enumerate(chunks, 1)])
            outputs.update(valid="true", head=head, chunks=str(len(chunks)),
                           clean_python=str(bool(kit.get("pytest_files")) or "pytest" in runners).lower(),
                           clean_node=str(bool(kit.get("jest_files")) or "jest" in runners).lower(),
                           matrix=json.dumps({"include": [{"chunk": n, "runner": r, "ids": ",".join(ids), "rows": len(ids)}
                                                          for n, (r, ids) in enumerate(chunks, 1)]}))
            lines.append("Kit at head `%s`: %d controls and %d faults in %d jobs (%s)." % (
                head, len(kit.get("controls", [])), len(kit["faults"]), len(chunks),
                ", ".join("%d %s" % (len(ids), r) for r, ids in chunks)))
            lines += ["", selfcheck_line(result["count_selfcheck"])]
            shutil.copy(kit_file, out / "faults.json")
        tools = Path(__file__).resolve().parent
        for name in TOOLS:
            shutil.copy(tools / name, out / name)
        lines += [""] + engine_lines(info)
    write_json(out / "plan.json", result)
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as handle:
            for key, value in outputs.items():
                handle.write("%s=%s\n" % (key, value))
    if args.summary:
        with open(args.summary, "a", encoding="utf-8") as handle:
            handle.write("## Fault kit: plan\n\n" + "\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0


# ---------------------------------------------------------------------------------------------------------------
# Reading one call (as the Mac 2 kit's kit.py reads it), then counting it by the rules


def js_kind(messages):
    text = ANSI.sub("", "\n".join(messages)).strip()
    lines = text.splitlines() or [""]
    if JS_NEVER_IMPORT.search("\n".join(lines[:6])):
        return "import or syntax", lines[0]
    if JS_NEVER_NAME.search("\n".join(lines[:6])):
        return "name", lines[0]
    if JS_ASSERT.search(lines[0]) or "expect(" in lines[0]:
        return "assertion", lines[0]
    if "Exceeded timeout" in lines[0] or "Timed out" in lines[0]:
        return "timeout", lines[0]
    return "thrown " + (lines[0].split(":", 1)[0] or "error"), lines[0]


def js_frames(messages):
    """The frames under frontend/src (not node_modules) in a failure's stack, innermost first, as src/...:line."""
    frames = []
    for match in JS_FRAME.finditer(ANSI.sub("", "\n".join(messages))):
        path = match.group(1)
        if "node_modules" in path:
            continue
        cut = path.rfind("/frontend/")
        path = path[cut + len("/frontend/"):] if cut >= 0 else path
        if path.startswith("src/"):
            frames.append("%s:%s" % (path, match.group(2)))
    return frames


def read_jest(code, data, test):
    """kit.py's verdict for one Jest call that should have run the named test and no other."""
    name = test["name"]
    if code is None:
        return {"raw": "not run", "words": "the call passed its time limit"}
    if data is None:
        return {"raw": "not run", "words": "jest wrote no json"}
    suites = data.get("testResults") or []
    broken = [s for s in suites if s.get("status") == "failed" and not s.get("assertionResults")]
    if broken or data.get("numRuntimeErrorTestSuites"):
        lines = ANSI.sub("", (broken[0].get("message") or "") if broken else "").strip().splitlines()
        return {"raw": "not run", "words": "suite failed to run: " + next((l.strip() for l in lines if l.strip() and "●" not in l), "")}
    ran = [a for s in suites for a in s.get("assertionResults") or [] if a.get("status") in ("passed", "failed")]
    mine = [a for a in ran if a.get("fullName") == name]
    if len(ran) != 1 or len(mine) != 1:
        return {"raw": "not run", "words": "the selector ran %d tests, %d of them the named one" % (len(ran), len(mine))}
    if code == 0 and mine[0]["status"] == "passed":
        return {"raw": "passed", "words": ""}
    if code == 1 and mine[0]["status"] == "failed":
        messages = mine[0].get("failureMessages") or []
        kind, first = js_kind(messages)
        if kind in ("import or syntax", "name"):
            return {"raw": "never", "never": kind, "words": first}
        frames = js_frames(messages)
        return {"raw": "caught", "kind": kind, "words": first, "where": frames[0] if frames else "", "frames": frames}
    return {"raw": "other", "words": "exit %s with the named test %s" % (code, mine[0]["status"])}


def read_pytest(code, junit, test, probe):
    """kit.py's verdict for one pytest call of the named test, with the probe's record of how it failed."""
    name = test["name"]
    if code is None:
        return {"raw": "not run", "words": "the call passed its time limit"}
    try:
        cases = list(ET.parse(junit).getroot().iter("testcase"))
    except Exception as exc:  # noqa: BLE001 - any unreadable report is no verdict
        return {"raw": "not run", "words": "no readable JUnit file (%s)" % exc.__class__.__name__}
    errors = [c for c in cases if c.find("error") is not None]
    if errors:
        return {"raw": "not run", "words": "an error: " + (errors[0].find("error").get("message") or "")}
    if len(cases) != 1 or cases[0].get("name") != name:
        return {"raw": "not run", "words": "the call ran %d tests: %s" % (len(cases), ", ".join(str(c.get("name")) for c in cases[:3]))}
    if cases[0].find("skipped") is not None:
        return {"raw": "not run", "words": "the named test was skipped"}
    failure = cases[0].find("failure")
    if code == 0 and failure is None:
        return {"raw": "passed", "words": ""}
    if code == 1 and failure is not None:
        first = ((failure.get("message") or "").strip().splitlines() or [""])[0]
        never = PY_NEVER.match(first)
        if never:
            return {"raw": "never", "never": "name" if never.group(1) in PY_NAME else "import or syntax", "words": first}
        kind = "assertion" if first.startswith(("assert", "AssertionError", "Failed:")) else "thrown " + re.split(r"[:(]", first)[0]
        try:
            records = json.loads(Path(probe).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            records = []
        mine = [r for r in records if r.get("when") == "call" and str(r.get("nodeid", "")).endswith("::" + name)]
        return {"raw": "caught", "kind": kind, "words": first, "probe": mine[-1] if mine else None}
    return {"raw": "other", "words": "exit %s, failure %s" % (code, failure is not None)}


def never_why(kind, words):
    """Why an import, syntax or name error is never a catch. A name error (pytest's NameError, Jest's ReferenceError),
    wherever it is raised, means the fault broke a name, not a behaviour: the fault itself needs rewriting."""
    if kind == "name":
        return ("never a catch: the fault ends in a name error, so it broke a name, not a behaviour; the fault needs "
                "rewriting as a change in behaviour: %s" % words)
    return "never a catch: an import or syntax error: %s" % words


def count(read, test):
    """(verdict, rule, why) by the rules, from one call's reading."""
    raw, words = read["raw"], one(read.get("words", ""))[:240]
    if raw == "passed":
        return "survived", "", "the named test passed with the fault planted"
    if raw == "never":
        return "invalid", "", never_why(read.get("never", ""), words)
    if raw != "caught":
        return "invalid", "", {"not run": "not run: ", "other": "no verdict: "}[raw] + words
    if test["runner"] == "jest":
        # where: the innermost frame under frontend/src, as src/...:line, or "" when the stack has none.
        where, frames = read.get("where", ""), read.get("frames") or []
        mine = test["file"] + ":"
        own = where.startswith(mine)
        at = ("at %s" % where) if where else "at a place the stack does not show (no frame under frontend/src)"
        if read["kind"] == "assertion":
            if own:
                return "caught", "F13", "at %s: %s" % (where, words)
            if JS_HELPER.search(where):
                called = next((f for f in frames if f.startswith(mine)), "")
                return RULING, "helper", "the failing assert is in a helper at %s, called at the test's line %s: %s" % (
                    where, called or "(none of the named test's file in the stack)", words)
            return "not counted", "F13", "the failing expect or query is %s, not in the named test's file: %s" % (at, words)
        if own and read["kind"] != "timeout":
            app = next((f for f in frames if not f.startswith(mine) and not JS_HELPER.search(f)), "")
            return RULING, "own-file error", "%s raised in the named test's own file at %s, not by an assert failing; app frame %s: %s" % (
                read["kind"].replace("thrown ", "", 1), where, app or "none in the stack", words)
        return "not counted", "FQ3", "the test failed on a %s %s, not on an assert of its own: %s" % (read["kind"], at, words)
    rec = read.get("probe")
    if not rec or rec.get("probe_error"):
        return "invalid", "", "no record of how the named test failed (%s)" % ((rec or {}).get("probe_error") or "probe wrote nothing")
    if rec["never"]:
        return "invalid", "", never_why("name" if rec.get("never_kind") == "NameError" else "", "%s at %s: %s" % (
            rec["type"], rec["raised_at"], one(rec.get("message", ""))[:160]))
    if rec["own_assert"]:
        return "caught", "F13", "%s at %s: %s" % (rec["type"].rsplit(".", 1)[-1], rec["repo_frame"], one(rec["message"])[:200])
    if rec["assertion"] and rec["in_test_code"]:
        return RULING, "helper", "the failing assert is in a helper at %s, called at the test's line %s: %s" % (
            rec["repo_frame"], rec.get("test_line") or "(none of the named test's file in the traceback)", one(rec["message"])[:160])
    if rec["in_own_file"]:
        raised = rec.get("raised_at", "")
        return RULING, "own-file error", "%s raised in the named test's own file at %s%s, not by an assert failing; app frame %s: %s" % (
            rec["type"], rec["repo_frame"], (" (from %s)" % raised) if raised and raised != rec["repo_frame"] else "",
            rec.get("app_frame") or "none in the traceback", one(rec["message"])[:160])
    what = "a refusal (%s)" % rec["type"] if rec["refusal"] else rec["type"]
    return "not counted", "FQ3", "%s escaped from %s, called at %s; no assert of the test's own failed: %s" % (
        what, rec["repo_frame"] or rec["raised_at"], rec.get("test_line") or "a line outside the test's file",
        one(rec["message"])[:160])


# ---------------------------------------------------------------------------------------------------------------
# The count() self-check: recorded reads, in the shapes a Jest call's JSON and a pytest call's JUnit file and probe
# record take, each read by read_jest or read_pytest and counted. The plan stops the kit if one gets the wrong verdict,
# so the rules hold when the code changes, including the paths no real kit has produced yet.

_SRC = "/home/runner/work/repo/repo/frontend/"
_JEST_TEST = {"runner": "jest", "file": "src/pages/Kit.test.jsx", "name": "a kit row"}
_PY_TEST = {"runner": "pytest", "file": "backend/tests/test_kit.py", "name": "test_kit_row"}


def _probe(**fields):
    """A probe record as fault_kit_probe.py writes it for the call phase of _PY_TEST."""
    record = {"nodeid": "backend/tests/test_kit.py::test_kit_row", "when": "call", "assertion": False, "never": False,
              "never_kind": "", "refusal": False, "skip": False, "app_frame": "", "in_test_code": True,
              "own_assert": False, "message": ""}
    record.update(fields)
    return record


# (case, runner, recorded call, (verdict, rule), text the row must give). A Jest call is its failureMessages; a
# pytest call is the JUnit failure message and the probe's record.
COUNT_SELFCHECK = [
    ("Jest: an assertion in the test's own file", "jest",
     ["Error: expect(received).toBeNull()\n\nReceived: <button>Return Unit</button>\n    at " + _SRC +
      "src/pages/Kit.test.jsx:213:60\n    at runNextTicks (node:internal/process/task_queues:65:5)"],
     ("caught", "F13"), "src/pages/Kit.test.jsx:213"),
    ("Jest: a helper's assertion", "jest",
     ["Error: expect(element).toHaveTextContent()\n\nExpected element to have text content:\n  2\n    at expectRow (" + _SRC +
      "src/test-utils/rows.js:12:3)\n    at Object.<anonymous> (" + _SRC + "src/pages/Kit.test.jsx:40:5)"],
     (RULING, "helper"), "called at the test's line src/pages/Kit.test.jsx:40"),
    ("Jest: a TypeError in the test's own file", "jest",
     ["TypeError: Cannot read properties of undefined (reading 'rate')\n    at Object.<anonymous> (" + _SRC +
      "src/pages/Kit.test.jsx:55:30)\n    at Promise.then.completed (" + _SRC + "node_modules/jest-circus/build/utils.js:298:28)"],
     (RULING, "own-file error"), "TypeError raised in the named test's own file at src/pages/Kit.test.jsx:55"),
    ("pytest: a TypeError in the test's own file", "pytest",
     ("TypeError: 'NoneType' object is not subscriptable",
      _probe(type="builtins.TypeError", raised_at="backend/tests/test_kit.py:10", repo_frame="backend/tests/test_kit.py:10",
             in_own_file=True, test_line="backend/tests/test_kit.py:10", message="'NoneType' object is not subscriptable")),
     (RULING, "own-file error"), "raised in the named test's own file at backend/tests/test_kit.py:10"),
    ("pytest: a helper's assertion", "pytest",
     ("AssertionError",
      _probe(type="builtins.AssertionError", assertion=True, raised_at="backend/tests/kit_rows.py:2",
             repo_frame="backend/tests/kit_rows.py:2", in_own_file=False, test_line="backend/tests/test_kit.py:14")),
     (RULING, "helper"), "called at the test's line backend/tests/test_kit.py:14"),
    ("Jest: an assertion outside a test file (a mock)", "jest",
     ["Error: expect(received).toEqual(expected) // deep equality\n    at Object.post (" + _SRC +
      "src/__mocks__/api.js:9:7)\n    at submit (" + _SRC + "src/components/Form.jsx:30:11)\n    at Object.<anonymous> (" +
      _SRC + "src/pages/Kit.test.jsx:70:5)"],
     ("not counted", "F13"), "src/__mocks__/api.js:9, not in the named test's file"),
    ("Jest: an assertion outside a test file (an app component)", "jest",
     ["Error: expect(received).toBe(expected) // Object.is equality\n    at check (" + _SRC +
      "src/components/Form.jsx:31:9)\n    at Object.<anonymous> (" + _SRC + "src/pages/Kit.test.jsx:71:5)"],
     ("not counted", "F13"), "src/components/Form.jsx:31, not in the named test's file"),
    ("Jest: an assertion with no frame at all", "jest",
     ["Error: expect(received).toBe(expected) // Object.is equality\n\nExpected: 1\nReceived: 2\n    at " + _SRC +
      "node_modules/@testing-library/dom/dist/wait-for.js:166:27"],
     ("not counted", "F13"), "a place the stack does not show"),
    ("Jest: a timeout", "jest",
     ["thrown: \"Exceeded timeout of 5000 ms for a test.\nAdd a timeout value to this test to increase the timeout, if this "
      "is a long-running test.\"\n    at test (" + _SRC + "src/pages/Kit.test.jsx:80:3)"],
     ("not counted", "FQ3"), "timeout"),
    ("pytest: a NameError", "pytest",
     ("NameError: name 'rate_missing' is not defined",
      _probe(type="builtins.NameError", never=True, never_kind="NameError", raised_at="backend/tests/test_kit.py:18",
             repo_frame="backend/tests/test_kit.py:18", in_own_file=True, test_line="backend/tests/test_kit.py:18",
             message="name 'rate_missing' is not defined")),
     ("invalid", ""), "the fault needs rewriting as a change in behaviour"),
    ("Jest: a ReferenceError", "jest",
     ["ReferenceError: rateMissing is not defined\n    at Object.<anonymous> (" + _SRC + "src/pages/Kit.test.jsx:90:5)"],
     ("invalid", ""), "the fault needs rewriting as a change in behaviour"),
    ("pytest: an assertion in the test's own file", "pytest",
     ("assert True is False",
      _probe(type="builtins.AssertionError", assertion=True, own_assert=True, raised_at="backend/tests/test_kit.py:261",
             repo_frame="backend/tests/test_kit.py:261", in_own_file=True, test_line="backend/tests/test_kit.py:261",
             message="assert True is False")),
     ("caught", "F13"), "backend/tests/test_kit.py:261"),
    ("pytest: a refusal escaped from the app", "pytest",
     ("fastapi.exceptions.HTTPException: 422: invalid",
      _probe(type="fastapi.exceptions.HTTPException", refusal=True, raised_at="backend/core/input_recovery.py:225",
             repo_frame="backend/core/input_recovery.py:225", in_own_file=False, in_test_code=False,
             test_line="backend/tests/test_kit.py:34", app_frame="backend/core/input_recovery.py:225", message="422: invalid")),
     ("not counted", "FQ3"), "called at backend/tests/test_kit.py:34"),
]


def count_selfcheck():
    """Each COUNT_SELFCHECK case read and counted: (passed, cases)."""
    from xml.sax.saxutils import quoteattr
    cases = []
    with tempfile.TemporaryDirectory(prefix="fault-kit-count-") as work:
        for n, (case, runner, call, want, text) in enumerate(COUNT_SELFCHECK):
            if runner == "jest":
                data = {"numRuntimeErrorTestSuites": 0, "testResults": [{"status": "failed", "assertionResults": [
                    {"fullName": _JEST_TEST["name"], "status": "failed", "failureMessages": call}]}]}
                test, read = _JEST_TEST, read_jest(1, data, _JEST_TEST)
            else:
                message, record = call
                junit, probe = Path(work) / ("%d.xml" % n), Path(work) / ("%d.probe.json" % n)
                junit.write_text('<testsuites><testsuite name="pytest" tests="1"><testcase classname="backend.tests.test_kit" '
                                 'name="test_kit_row"><failure message=%s>trace</failure></testcase></testsuite></testsuites>'
                                 % quoteattr(message), encoding="utf-8")
                probe.write_text(json.dumps([record]), encoding="utf-8")
                test, read = _PY_TEST, read_pytest(1, junit, _PY_TEST, probe)
            verdict, rule, why = count(read, test)
            ok = (verdict, rule) == want and text in why
            cases.append({"case": case, "want": "%s%s" % (want[0], " (%s)" % want[1] if want[1] else ""),
                          "got": "%s%s" % (verdict, " (%s)" % rule if rule else ""), "passed": ok, "why": one(why)[:240]})
    return all(c["passed"] for c in cases), cases


def selfcheck_line(record):
    """One line on the count() self-check."""
    if not record:
        return "count() self-check: not recorded."
    if record.get("status") == "passed":
        return "count() self-check passed: %d recorded reads, Jest and pytest, each gave its expected verdict." % len(record["cases"])
    return "count() self-check FAILED: %s." % "; ".join("%s gave %s, not %s" % (c["case"], c["got"], c["want"])
                                                       for c in record["cases"] if not c["passed"])


# ---------------------------------------------------------------------------------------------------------------
# Running calls


def pattern(name):
    """An exact -t pattern for a title, with nothing in it a regular expression reads: any other sign is a dot."""
    return "^" + re.sub(r"[^A-Za-z0-9 ,-]", ".", name) + "$"


def ci_test_urls(tree):
    """The *_TEST_MONGO_URL names the head's ci.yml sets for its backend jobs; each is pointed at this job's MongoDB."""
    try:
        text = (tree / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    except OSError:
        return []
    return sorted(set(re.findall(r"^ {6}([A-Z][A-Z0-9_]*_TEST_MONGO_URL):", text, re.M)))


class Runner:
    def __init__(self, args):
        self.kit = json.loads(Path(args.kit).read_text(encoding="utf-8"))
        self.tree = Path(args.tree).resolve()
        self.out = Path(args.out).resolve()
        self.logs = self.out.parent / "logs"
        self.logs.mkdir(parents=True, exist_ok=True)
        self.tools = Path(__file__).resolve().parent
        self.kept, self.child, self.alone = {}, None, {}
        mongo = os.environ.get("MONGO_URL", "")
        self.test_urls = ci_test_urls(self.tree) if mongo else []
        self.env = {**os.environ, "CI": "true", "PYTHONDONTWRITEBYTECODE": "1", "TZ": "UTC",
                    "npm_config_update_notifier": "false", **{key: mongo for key in self.test_urls}}
        self.result = {"started": now(), "head": self.kit["head"], "status": "running", "stop": "",
                       "env": {"python": sys.version.split()[0], "node": self.version("node"),
                               "test_urls_from_ci_yml": self.test_urls}, "alone": {}, "rows": []}

    def version(self, program):
        try:
            return subprocess.run([program, "--version"], capture_output=True, text=True, timeout=30).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return ""

    def save(self):
        write_json(self.out, self.result)

    # -- processes
    def call(self, args, cwd, log, limit, env=None):
        with open(log, "w", encoding="utf-8") as handle:
            self.child = subprocess.Popen(args, cwd=cwd, env=env or self.env, stdout=handle, stderr=subprocess.STDOUT,
                                          stdin=subprocess.DEVNULL, start_new_session=True)
            try:
                return self.child.wait(timeout=limit)
            except subprocess.TimeoutExpired:
                return None
            finally:
                self.end_child()

    def end_child(self):   # only the process group this runner started
        if self.child is not None and self.child.poll() is None:
            os.killpg(self.child.pid, signal.SIGKILL)
            self.child.wait()
        self.child = None

    def jest(self, call, files, name=None):
        path = self.logs / (call + ".json")
        if path.exists():
            raise Stop("the call id %s was used twice" % call)
        craco = self.tree / "frontend" / "node_modules" / ".bin" / "craco"
        if not os.access(craco, os.X_OK):
            raise Stop("frontend/node_modules has no craco")
        args = [str(craco), "test", "--watchAll=false", "--ci", "--runTestsByPath", *files]
        args += ["-t", pattern(name)] if name else []
        code = self.call(args + ["--json", "--outputFile=%s" % path], self.tree / "frontend", self.logs / (call + ".log"),
                         LIMIT if name else CLEAN_LIMIT)
        try:
            return code, json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return code, None

    def pytest(self, call, targets, probe=False):
        junit = self.logs / (call + ".xml")
        if junit.exists():
            raise Stop("the call id %s was used twice" % call)
        args = [sys.executable, "-m", "pytest", *targets, "-q", "-rfE", "-p", "no:cacheprovider", "--tb=short",
                "--junitxml=%s" % junit]
        env = self.env
        if probe:
            args += ["-p", "fault_kit_probe"]
            env = {**self.env, "FAULT_KIT_PROBE_OUT": str(self.logs / (call + ".probe.json")),
                   "PYTHONPATH": os.pathsep.join(p for p in (str(self.tools), self.env.get("PYTHONPATH", "")) if p)}
        code = self.call(args, self.tree, self.logs / (call + ".log"), LIMIT if probe else CLEAN_LIMIT, env)
        return code, junit

    def run_named(self, call, test):
        if test["runner"] == "jest":
            code, data = self.jest(call, [test["file"]], test["name"])
            read = read_jest(code, data, test)
        else:
            code, junit = self.pytest(call, ["%s::%s" % (test["file"], test["name"])], probe=True)
            read = read_pytest(code, junit, test, self.logs / (call + ".probe.json"))
        read["exit"] = code
        return read

    # -- the tree
    def check_tree(self):
        head = git(self.tree, "rev-parse", "HEAD")
        if head != self.kit["head"] or not self.clean():
            raise Stop("the tree is not a clean checkout of %s" % self.kit["head"])
        for item in self.kit.get("controls", []) + self.kit["faults"]:
            if (self.tree / item["file"]).read_bytes().count(item["old"].encode()) != 1:
                raise Stop("the anchor of %s is not there exactly once" % item["id"])

    def clean(self):
        return subprocess.run(["git", "-C", str(self.tree), "diff", "--quiet", "HEAD"]).returncode == 0

    def edit(self, item):
        path = self.tree / item["file"]
        data = path.read_bytes()
        old, new = item["old"].encode(), item["new"].encode()
        if data.count(old) != 1:
            raise Stop("the anchor of %s is not there exactly once" % item["id"])
        self.kept[path] = data
        path.write_bytes(data.replace(old, new))

    def restore(self):
        for path, data in list(self.kept.items()):
            path.write_bytes(data)
            del self.kept[path]

    # -- rows
    def alone_run(self, key):
        if key not in self.alone:
            test = self.kit["tests"][key]
            started = time.time()
            read = self.run_named("alone-" + key, test)
            self.alone[key] = {"raw": read["raw"], "exit": read["exit"], "words": one(read.get("words", ""))[:240],
                               "seconds": round(time.time() - started, 1)}
            self.result["alone"] = self.alone
            self.save()
        return self.alone[key]

    def row(self, item, part):
        test = self.kit["tests"][item["test"]]
        row = {"id": item["id"], "part": part, "what": item.get("what", ""), "file": item["file"], "test": item["test"],
               "runner": test["runner"], "test_file": test["file"], "test_name": test["name"]}
        if part == "control":
            row["expect"] = item["expect"]
        alone = self.alone_run(item["test"])
        if alone["raw"] != "passed":
            row.update(raw="", verdict="invalid", rule="",
                       why="the named test did not pass alone on the clean tree: %s %s" % (alone["raw"], alone["words"]))
            return row
        started = time.time()
        try:
            self.edit(item)
            read = self.run_named(item["id"], test)
        finally:
            self.restore()
        if not self.clean():
            raise Stop("the tree is not clean after %s" % item["id"])
        verdict, rule, why = count(read, test)
        row.update(raw=read["raw"], kind=read.get("kind", ""), exit=read["exit"], kit_words=one(read.get("words", ""))[:300],
                   verdict=verdict, rule=rule, why=why, seconds=round(time.time() - started, 1))
        return row


# The probe self-test: a test file outside the repository, run through the probe and the counting rules. An import,
# syntax or name error is never a catch, even though JUnit records each as a <failure>; the test's own assert is.
SELFTEST = {
    "test_fault_kit_selftest.py": (
        "def test_a_missing_module():\n"
        "    import fault_kit_selftest_no_such_module  # noqa: F401\n\n\n"
        "def test_a_module_with_a_syntax_error():\n"
        "    import fault_kit_selftest_broken  # noqa: F401\n\n\n"
        "def test_a_name_error():\n"
        "    assert fault_kit_selftest_undefined  # noqa: F821\n\n\n"
        "def test_its_own_assert():\n"
        "    assert 1 == 2\n"),
    "fault_kit_selftest_broken.py": "def broken(:\n",
    "pytest.ini": "[pytest]\n",
}
SELFTEST_WANT = {"test_a_missing_module": "invalid", "test_a_module_with_a_syntax_error": "invalid",
                 "test_a_name_error": "invalid", "test_its_own_assert": "caught"}


def probe_selftest(runner):
    """Run SELFTEST; stop the kit unless every case gets the verdict SELFTEST_WANT gives it."""
    work = Path(tempfile.mkdtemp(prefix="fault-kit-selftest-"))
    cases = []
    try:
        for name, text in SELFTEST.items():
            (work / name).write_text(text, encoding="utf-8")
        for name, want in SELFTEST_WANT.items():
            call = "selftest-" + name
            junit, probe = runner.logs / (call + ".xml"), runner.logs / (call + ".probe.json")
            args = [sys.executable, "-m", "pytest", "test_fault_kit_selftest.py::" + name, "-q", "-p", "no:cacheprovider",
                    "-c", str(work / "pytest.ini"), "--rootdir", str(work), "--junitxml=%s" % junit, "-p", "fault_kit_probe"]
            env = {**runner.env, "FAULT_KIT_PROBE_OUT": str(probe), "PYTHONPATH": str(runner.tools)}
            code = runner.call(args, work, runner.logs / (call + ".log"), LIMIT, env)
            test = {"runner": "pytest", "file": "test_fault_kit_selftest.py", "name": name}
            read = read_pytest(code, junit, test, probe)
            verdict, rule, why = count(read, test)
            try:
                junit_failure = any(c.find("failure") is not None for c in ET.parse(junit).getroot().iter("testcase"))
            except Exception:  # noqa: BLE001 - no report is a failed self-test
                junit_failure = False
            # The probe's own record, read past the JUnit message check, must hold the rule too.
            try:
                records = json.loads(probe.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                records = []
            rec = next((r for r in reversed(records) if r.get("when") == "call"), None)
            probe_says = "caught" if rec and rec.get("own_assert") and not rec.get("never") else \
                "invalid" if rec and rec.get("never") else "no record" if not rec else "other"
            case = {"test": name, "want": want, "verdict": verdict, "rule": rule, "raw": read.get("raw"),
                    "junit_failure": junit_failure, "probe_says": probe_says, "why": one(why)[:200]}
            cases.append(case)
            if verdict != want or probe_says != want or not junit_failure:
                raise Stop("probe self-test: %s gave %s (the probe's record: %s; a JUnit failure: %s), not %s: %s" % (
                    name, verdict, probe_says, junit_failure, want, one(why)[:160]))
    finally:
        shutil.rmtree(work, ignore_errors=True)
        runner.result["probe_selftest"] = {"status": "passed" if len(cases) == len(SELFTEST_WANT) and all(
            c["verdict"] == c["want"] for c in cases) else "failed", "cases": cases}
        runner.save()


def clean_files(runner):
    kit, facts = runner.kit, {}
    jest_tests = {t["name"]: t["file"] for t in kit["tests"].values() if t["runner"] == "jest"}
    if kit.get("jest_files"):
        code, data = runner.jest("clean-jest", kit["jest_files"])
        shown = {}
        for suite in (data or {}).get("testResults") or []:
            file = os.path.relpath(suite.get("name", ""), runner.tree / "frontend")
            for a in suite.get("assertionResults") or []:
                shown.setdefault((a["fullName"], file), []).append(a["status"])
        facts["jest"] = {k: (data or {}).get(k) for k in ("numPassedTests", "numFailedTests", "numPendingTests", "numTotalTestSuites")}
        facts["jest"]["exit"] = code
        wrong = [n for n, f in jest_tests.items() if shown.get((n, f)) != ["passed"]]
        if code != 0 or not data or data.get("numFailedTests") \
                or data.get("numTotalTestSuites") != len(kit["jest_files"]) or wrong:
            raise Stop("the clean Jest run is not green, or a named test is not in it once: %s" % wrong[:3])
    elif jest_tests:
        raise Stop("a Jest test is named but no Jest file is run clean")
    if kit.get("pytest_files"):
        code, junit = runner.pytest("clean-pytest", kit["pytest_files"])
        try:
            cases = list(ET.parse(junit).getroot().iter("testcase"))
        except Exception:  # noqa: BLE001 - no report is a failed clean run
            cases = []
        bad = [c.get("name") for c in cases if any(c.find(t) is not None for t in ("failure", "error", "skipped"))]
        pairs = [(c.get("classname"), c.get("name")) for c in cases]
        wrong = [t["file"] + "::" + t["name"] for t in kit["tests"].values()
                 if t["runner"] == "pytest" and pairs.count((t["file"][:-3].replace("/", "."), t["name"])) != 1]
        facts["pytest"] = {"exit": code, "cases": len(cases), "failed_errored_or_skipped": len(bad)}
        if code != 0 or not cases or bad or wrong:
            raise Stop("the clean server run is not green, or a named test is not in it once: %s" % (bad + wrong)[:3])
    elif any(t["runner"] == "pytest" for t in kit["tests"].values()):
        raise Stop("a pytest test is named but no pytest file is run clean")
    return facts


def run_clean(args):
    runner = Runner(args)
    code = 1
    try:
        runner.check_tree()
        kit = runner.kit
        if kit.get("pytest_files") or any(t["runner"] == "pytest" for t in kit["tests"].values()):
            probe_selftest(runner)
        else:
            runner.result["probe_selftest"] = {"status": "not run: the kit runs no pytest", "cases": []}
        runner.result["clean"] = clean_files(runner)
        runner.save()
        for item in runner.kit.get("controls", []):
            row = runner.row(item, "control")
            runner.result["rows"].append(row)
            runner.save()
            if row["verdict"] == "invalid" and not row.get("raw"):
                raise Stop("control %s: %s" % (item["id"], row["why"]))
            if row["raw"] != item["expect"]:
                raise Stop("control %s: %s, expected %s" % (item["id"], row["raw"], item["expect"]))
        runner.result["status"] = "passed"
        code = 0
    except Stop as why:
        runner.result.update(status="stopped", stop=one(why))
    finally:
        runner.end_child()
        runner.restore()
        runner.result["finished"] = now()
        runner.save()
    print(json.dumps({k: runner.result.get(k) for k in ("status", "stop", "clean")}, indent=1))
    return code


def run_faults(args):
    runner = Runner(args)
    runner.result["chunk"] = args.chunk
    ids = [i for i in args.ids.split(",") if i]
    items = {item["id"]: item for item in runner.kit["faults"]}
    try:
        missing = [i for i in ids if i not in items]
        if missing:
            raise Stop("not faults of this kit: %s" % ", ".join(missing))
        runner.check_tree()
        for rid in ids:
            runner.result["rows"].append(runner.row(items[rid], "fault"))
            runner.save()
        runner.result["status"] = "finished"
    except Stop as why:
        runner.result.update(status="stopped", stop=one(why))
    finally:
        runner.end_child()
        runner.restore()
        runner.result["finished"] = now()
        runner.save()
    for row in runner.result["rows"]:
        print("%s | %s | %s | %s" % (row["id"], row["verdict"], row.get("rule", ""), row.get("why", "")))
    return 0 if runner.result["status"] == "finished" else 1


# ---------------------------------------------------------------------------------------------------------------
# The summary

ORDER = ("caught", RULING, "not counted", "survived", "invalid")


def summary(args):
    bundle, results = Path(args.bundle), Path(args.results)
    plan_ = json.loads((bundle / "plan.json").read_text(encoding="utf-8"))
    parts = {}
    for path in sorted(results.glob("*/result-*.json")):
        try:
            parts[path.stem] = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            pass
    run = "%s/%s/actions/runs/%s" % (os.environ.get("GITHUB_SERVER_URL", ""), os.environ.get("GITHUB_REPOSITORY", ""),
                                     os.environ.get("GITHUB_RUN_ID", ""))
    out = {"ref": plan_.get("ref"), "kit_commit": plan_.get("kit_commit"), "head": plan_.get("head"), "run": run,
           "planned": plan_.get("planned"), "summarised": now(), "valid": False, "engine": plan_.get("engine"),
           "count_selfcheck": plan_.get("count_selfcheck")}
    # The engine's problem, when it has one, is the run's first: its rows stay shown, but the run is INVALID.
    state, engine_problem = engine_gate(plan_.get("engine"))
    out["engine_state"] = state
    out["problems"] = ([engine_problem] if engine_problem else []) + list(plan_.get("problems", []))
    lines, engine_table = [], engine_lines(plan_.get("engine"))
    clean = parts.get("result-clean")
    if not plan_.get("valid"):
        lines.append("**INVALID: the kit did not pass its checks; nothing was run. Engine: %s.**" % state)
        lines += ["- %s" % p for p in out["problems"]]
        lines += [""] + engine_table
    else:
        faults, by_id, jobs = plan_["faults"], {}, {}
        for chunk in plan_["chunks"]:
            part = parts.get("result-chunk-%d" % chunk["chunk"])
            jobs[chunk["chunk"]] = part
            for row in (part or {}).get("rows", []):
                by_id[row["id"]] = dict(row, job=chunk["chunk"])
        rows = []
        for fault in faults:
            row = by_id.get(fault["id"])
            if row is None:
                if not clean or clean.get("status") != "passed":
                    why = "not run: the clean run or a control stopped the kit"
                else:
                    chunk = next(c for c in plan_["chunks"] if fault["id"] in c["ids"])
                    part = jobs.get(chunk["chunk"])
                    why = "not run: job %d %s" % (chunk["chunk"], ("stopped: " + part["stop"]) if part and part.get("stop")
                                                  else "gave no result (cancelled, past its time limit, or failed to start)")
                row = {"id": fault["id"], "test": fault["test"], "runner": fault["runner"], "verdict": "invalid", "rule": "", "why": why}
            rows.append(row)
        counts = {k: sum(r["verdict"] == k for r in rows) for k in ORDER}
        clean_ok = bool(clean and clean.get("status") == "passed")
        out.update(valid=clean_ok and counts["invalid"] == 0 and not engine_problem, counts=counts, total=len(rows),
                   needs_ruling=[{"id": r["id"], "rule": r.get("rule"), "why": r.get("why")} for r in rows if r["verdict"] == RULING],
                   not_counted=[{"id": r["id"], "rule": r.get("rule"), "why": r.get("why")} for r in rows if r["verdict"] == "not counted"],
                   clean=(clean or {}).get("clean"), clean_status=(clean or {}).get("status", "no result"),
                   clean_stop=(clean or {}).get("stop", ""), controls=(clean or {}).get("rows", []), faults=rows,
                   env=(clean or {}).get("env"), probe_selftest=(clean or {}).get("probe_selftest"))
        if not clean_ok:
            out["problems"].append("clean run: %s" % ((clean or {}).get("stop") or "no result"))
        head = plan_["head"]
        verdict = "VALID" if out["valid"] else "INVALID"
        ruling = counts[RULING]
        lines.append("**%s run. Caught %d of %d faults; %d %s a ruling%s. Engine: %s.** (F13: the named test's own assert failed.)" % (
            verdict, counts["caught"], len(rows), ruling, "needs" if ruling == 1 else "need",
            ", so this count is not final" if ruling else "", state))
        lines.append("Not counted %d, survived %d, invalid %d. Head `%s`, kit commit `%s`." % (
            counts["not counted"], counts["survived"], counts["invalid"], head, plan_.get("kit_commit", "")))
        lines.append(engine_table[0])
        if not out["valid"]:
            lines += ["", "**Why it is INVALID:**"] + ["- %s" % p for p in out["problems"]]
            if counts["invalid"]:
                lines.append("- %d %s no verdict (invalid); the table says why." % (
                    counts["invalid"], "fault has" if counts["invalid"] == 1 else "faults have"))
        lines += ["", selfcheck_line(plan_.get("count_selfcheck"))]
        if not clean_ok:
            lines.append("")
            lines.append("**The clean run or a control stopped the kit:** %s" % ((clean or {}).get("stop") or "no result from the clean job"))
        facts = (clean or {}).get("clean") or {}
        if facts:
            bits = []
            if "jest" in facts:
                bits.append("Jest %s passed, %s failed in %s files" % (facts["jest"].get("numPassedTests"), facts["jest"].get("numFailedTests"),
                                                                     facts["jest"].get("numTotalTestSuites")))
            if "pytest" in facts:
                bits.append("pytest %s cases, %s failed, errored or skipped" % (facts["pytest"]["cases"], facts["pytest"]["failed_errored_or_skipped"]))
            lines.append("")
            lines.append("Clean run: " + "; ".join(bits) + ".")
        selftest = (clean or {}).get("probe_selftest") or {}
        if selftest:
            lines.append("")
            if selftest.get("status") == "passed":
                lines.append("Probe self-test passed: %s, each a JUnit <failure>, gave invalid, never a catch; "
                             "the test's own assert was caught." % ", ".join(
                                 c["test"][len("test_"):].replace("_", " ") for c in selftest["cases"] if c["want"] == "invalid"))
            else:
                lines.append("Probe self-test: %s." % selftest.get("status"))
        controls = (clean or {}).get("rows", [])
        if controls:
            lines += ["", "| Control | Expected | Kit verdict | Test |", "|---|---|---|---|"]
            lines += ["| %s | %s | %s | %s |" % (c["id"], c.get("expect", ""), c.get("raw") or c["verdict"], one(c["test_name"])[:90]) for c in controls]
        lines += ["", "| Fault | Verdict | Rule | Kit verdict | Test | How |", "|---|---|---|---|---|---|"]
        for r in rows:
            kit_verdict = r.get("raw", "") + (" (%s)" % r["kind"] if r.get("kind") else "")
            lines.append("| %s | %s | %s | %s | %s | %s |" % (r["id"], r["verdict"], r.get("rule", ""), kit_verdict,
                                                              one(r.get("test_name", r.get("test", "")))[:90], one(r.get("why", ""))[:220]))
        lines += [""] + engine_table[2:]
    write_json(args.out, out)
    with open(args.markdown, "a", encoding="utf-8") as handle:
        handle.write("## Fault kit: result\n\n" + "\n".join(lines) + "\n")
    print("\n".join(lines))
    if out.get("counts"):
        c = out["counts"]
        print("::notice title=Fault kit::%s: caught %d of %d; needs a ruling %d; not counted %d; survived %d; invalid %d; engine %s" % (
            "valid" if out["valid"] else "INVALID", c["caught"], out["total"], c[RULING], c["not counted"], c["survived"],
            c["invalid"], state))
    return 0 if out["valid"] else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--tree", required=True, help="a checkout of the kit commit, with its parent fetched")
    p.add_argument("--out", required=True, help="folder for the bundle: plan.json, faults.json and the scripts")
    p.add_argument("--ref", default="")
    p.add_argument("--main", help="a checkout of main's .github, to compare the engine with")
    p.add_argument("--github-output")
    p.add_argument("--summary")
    for name in ("clean", "faults"):
        p = sub.add_parser(name)
        p.add_argument("--kit", required=True)
        p.add_argument("--tree", required=True, help="a clean checkout of the kit's head")
        p.add_argument("--out", required=True, help="the result file; call logs go beside it in logs/")
        if name == "faults":
            p.add_argument("--chunk", type=int, required=True)
            p.add_argument("--ids", required=True)
    p = sub.add_parser("summary")
    p.add_argument("--bundle", required=True)
    p.add_argument("--results", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--markdown", required=True)
    args = parser.parse_args(argv)

    def stopped(number, _frame):
        raise SystemExit(128 + number)
    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(number, stopped)
    return {"plan": plan, "clean": run_clean, "faults": run_faults, "summary": summary}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
