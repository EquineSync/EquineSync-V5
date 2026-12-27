"""One release operations record (FF-44-R005): an exact candidate, its fallback, and what binds them.

``docs/RELEASE_COMPATIBILITY_CHECKLIST.md`` item 1 lists what a release owner must bind to an exact
candidate and rollback build, and says that missing bindings mean HOLD. Until now each promotion's
bindings were written by hand into its PR and issue comments, so nothing checked that every one was
present. This script builds the record for one release and says HOLD, binding by binding, until each is
there.

Run by hand, read-only. It reads the git repository and one evidence file the release owner fills in; it
makes no network call, writes nothing but the record it is asked to write, and nothing in
``.github/workflows/deploy.yml`` or ``render.yaml`` runs it. A complete record authorizes nothing: the
approval it cites does.

From git, for the candidate and the fallback commits:

* each commit and tree id, how many commits and files lie between them, and whether the fallback is an
  ancestor of the candidate;
* the sha256 of each dependency lock file at both commits (the dependency preimages);
* every capability switch token declared in ``backend/`` (``ENV_VAR = "<FAMILY>_FEATURES"`` modules) that
  the candidate adds or removes, which the evidence must give an authorized state;
* configuration names (never values) the code reads or ``render.yaml`` declares that the candidate adds
  or removes;
* startup, index, migration and backfill effects: changed files of that kind and the ``create_index`` /
  ``drop_index`` lines added or removed, for the reviewer to read.

From the evidence file (``--evidence``, JSON; the shape is ``EVIDENCE_KEYS`` below): the hosted backend
deploy and frontend deployment ids and the commit each answered with, the service, environment and
readiness URL, the fallback's own deploy ids and its compatibility results, the selected test runs, the
unresolved outcomes, and the exact action approval. Unknown keys are refused, and so is any value that
looks like a secret: the record holds identifiers and links only.

Usage::

    python backend/scripts/release_record.py --candidate <sha> --fallback <sha> \\
        --evidence release-evidence.json --out record.json --markdown record.md

Exit 0: every binding is present (``verdict: COMPLETE``). Exit 3: one or more is missing (``HOLD``), each
named. Exit 1: the commits could not be read or the evidence is malformed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = "release_record.v1"
COMPLETE = "COMPLETE"
HOLD = "HOLD"

DEPENDENCY_FILES = ("backend/requirements.txt", "frontend/package-lock.json", "package-lock.json")
REQUIRED_DEPENDENCY_FILES = ("backend/requirements.txt", "frontend/package-lock.json")   # the two deployed builds
STARTUP_FILES = ("backend/core/lifespan.py", "backend/core/background_jobs.py", "backend/core/launch_migrations.py")
_STARTUP_SCRIPT = re.compile(r"^backend/scripts/[^/]*(migrat|backfill)[^/]*\.py$")
_INDEX_LINE = re.compile(r"\b(create_index|create_indexes|drop_index|drop_indexes)\(")
_TOKEN_CONST = re.compile(r'^([A-Z][A-Z0-9_]*)\s*=\s*"([a-z][a-z0-9_]*)"\s*(?:#.*)?$', re.M)
_CONFIG_READ = re.compile(r'(?:os\.environ\.get|os\.getenv|environ\.get)\(\s*"([A-Z][A-Z0-9_]*)"|environ\[\s*"([A-Z][A-Z0-9_]*)"\s*\]')
_RENDER_KEY = re.compile(r"^\s*-\s*key:\s*([A-Z][A-Z0-9_]*)\s*$", re.M)
_SHA = re.compile(r"^[0-9a-f]{40}$")

# The checklist's item 5: each must have passed for the fallback before cutback.
COMPATIBILITY = ("ui_api_shapes", "stored_fields_and_statuses", "indexes_migrations_backfills",
                 "queue_and_receipt_identities", "current_authority", "provider_effect_ledger", "capability_flags")
SWITCH_STATES = ("on", "off")

EVIDENCE_KEYS: Mapping[str, Any] = {
    "environment": str,                 # "production" or "staging"
    "service": str,                     # the hosting service's name or id (not a credential)
    "readiness_url": str,               # https://<host>/api/health/ready, no credentials or query
    "review": str,                      # link to the reviewed delta (the promotion PR)
    "configuration_reference": str,     # where the reviewed configuration is recorded; names, never values
    "backend": {"deploy_id": str, "release_commit": str},           # release.commit from /api/health/ready
    "frontend": {"deployment_id": str, "version_commit": str, "ref": str},   # from www's /version.json
    "fallback": {"backend_deploy_id": str, "frontend_deployment_id": str, "test": str, "compatibility": dict},
    "switches": dict,                   # {"<FAMILY>_FEATURES": {"<token>": "on" | "off"}}
    "tests": list,                      # links to the selected test runs
    "unresolved": list,                 # outcomes still unknown; [] says there are none
    "approval": {"action": str, "link": str},   # the exact action approved, naming the candidate commit
}

# Shapes a secret value takes. The record holds ids and links, so any of these is refused outright.
_SECRET_SHAPES = (
    re.compile(r"\b(sk|rk|pk)_(live|test)_[A-Za-z0-9]{8,}"),
    re.compile(r"\bwhsec_[A-Za-z0-9]{8,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bxox[abp]-[A-Za-z0-9-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{12,}", re.I),
    re.compile(r"://[^/\s:@]+:[^/\s@]+@"),          # credentials inside a URL
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),   # a JWT
)


class RecordError(Exception):
    """The commits could not be read, or the evidence is malformed."""


Git = Callable[[Sequence[str]], str]


def repo_git(root: Path = ROOT) -> Git:
    def run(args: Sequence[str]) -> str:
        done = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
        if done.returncode != 0:
            raise RecordError(f"git {' '.join(args)}: {done.stderr.strip() or done.returncode}")
        return done.stdout
    return run


def _try(git: Git, args: Sequence[str]) -> Optional[str]:
    try:
        return git(args)
    except RecordError:
        return None


# --- from git ---------------------------------------------------------------------------------------------

def commit_identity(git: Git, ref: str) -> Dict[str, str]:
    sha = git(["rev-parse", "--verify", f"{ref}^{{commit}}"]).strip()
    tree = git(["rev-parse", f"{sha}^{{tree}}"]).strip()
    when = git(["show", "-s", "--format=%cI", sha]).strip()
    return {"commit": sha, "tree": tree, "committed_at": when}


def dependency_preimages(git: Git, sha: str) -> Dict[str, Optional[str]]:
    out: Dict[str, Optional[str]] = {}
    for path in DEPENDENCY_FILES:
        body = _try(git, ["show", f"{sha}:{path}"])
        out[path] = hashlib.sha256(body.encode("utf-8")).hexdigest() if body is not None else None
    return out


def _grep(git: Git, sha: str, pattern: str, *paths: str) -> List[Tuple[str, str]]:
    """(path, line) for each line at ``sha`` matching ``pattern`` (extended regex) in ``paths``."""
    found = _try(git, ["grep", "-I", "-E", pattern, sha, "--", *paths]) or ""
    out = []
    for raw in found.splitlines():
        rest = raw[len(sha) + 1:] if raw.startswith(f"{sha}:") else raw
        path, _, line = rest.partition(":")
        out.append((path, line))
    return out


def switch_tokens(git: Git, sha: str) -> Dict[str, Set[str]]:
    """Every switch token the code at ``sha`` names: {"<FAMILY>_FEATURES": {tokens}}.

    The repo names a token in five ways, and each is read: a family module's constants
    (``backend/core/<family>_features.py``); a ``FEATURE`` / ``FEATURE_*`` / ``*_FEATURE`` constant in a module
    that declares its own ``*_FEATURES`` variable (Identity's convention); a literal passed to
    ``<family>_features.enabled("...")``; a literal tested against ``os.environ.get("<FAMILY>_FEATURES")``; and
    the ``<FAMILY>_FEATURES=<token>`` notes the code carries beside its switches. Tests are not read. A
    token named some other way is not found, which is why the record also lists every changed line that
    touches a switch (``switch_lines``) for the reviewer.
    """
    families: Dict[str, Set[str]] = {}
    code = ("backend", "frontend/src", ":!backend/tests", ":!*.test.js", ":!*.test.jsx")
    declaring = {path for path, _ in _grep(git, sha, r'^[A-Z][A-Z0-9_]*\s*=\s*"[A-Z][A-Z0-9_]*_FEATURES"', *code)}
    for path in sorted(declaring):
        body = git(["show", f"{sha}:{path}"])
        declared = re.search(r'^(?:ENV_VAR|[A-Z][A-Z0-9_]*_ENV(?:_VAR)?)\s*=\s*"([A-Z][A-Z0-9_]*_FEATURES)"', body, re.M)
        if not declared:
            continue
        family_module = re.fullmatch(r"backend/core/[a-z_]+_features\.py", path) is not None
        tokens = families.setdefault(declared.group(1), set())
        for name, value in _TOKEN_CONST.findall(body):
            if name == "ENV_VAR":
                continue
            if family_module or name == "FEATURE" or name.startswith("FEATURE_") or name.endswith("_FEATURE"):
                tokens.add(value)
    for _, line in _grep(git, sha, r'[a-z]+_features\.enabled\(\s*"[a-z][a-z0-9_]*"', *code):
        for family, token in re.findall(r'\b([a-z]+)_features\.enabled\(\s*"([a-z][a-z0-9_]*)"', line):
            families.setdefault(f"{family.upper()}_FEATURES", set()).add(token)
    for _, line in _grep(git, sha, r'_FEATURES"\)', *code):
        for token, family in re.findall(
                r'"([a-z][a-z0-9_]*)"\s+(?:not\s+)?in\s+\(?\s*os\.environ\.get\(\s*"([A-Z][A-Z0-9_]*_FEATURES)"', line):
            families.setdefault(family, set()).add(token)
    for _, line in _grep(git, sha, r'[A-Z][A-Z0-9_]*_FEATURES=[a-z]', *code):
        for family, token in re.findall(r'\b([A-Z][A-Z0-9_]*_FEATURES)=([a-z][a-z0-9_]*)', line):
            families.setdefault(family, set()).add(token)
    return families


def _changed_lines(diff: str) -> Iterable[Tuple[str, str]]:
    """(path, line) for each added or removed line of a unified diff; a deleted file keeps its old path."""
    old = current = None
    for line in diff.splitlines():
        if line.startswith("--- "):
            old = line[6:] if line.startswith("--- a/") else None
            continue
        if line.startswith("+++ "):
            current = line[6:] if line.startswith("+++ b/") else old
            continue
        if current is not None and line[:1] in "+-":
            yield current, line


def switch_lines(diff: str) -> Dict[str, int]:
    """Per file, the changed lines (added or removed) that touch a switch, for the reviewer to read."""
    counts: Dict[str, int] = {}
    for path, line in _changed_lines(diff):
        if re.search(r"_FEATURES\b|_features\.enabled\(", line):
            counts[path] = counts.get(path, 0) + 1
    return {k: counts[k] for k in sorted(counts)}


def config_names(git: Git, sha: str) -> Set[str]:
    """Configuration names the backend reads at ``sha`` and ``render.yaml`` declares. Names only."""
    names: Set[str] = set()
    found = _try(git, ["grep", "-h", "-E", r'environ|getenv', sha, "--", "backend", ":!backend/tests"]) or ""
    for a, b in _CONFIG_READ.findall(found):
        names.add(a or b)
    render = _try(git, ["show", f"{sha}:render.yaml"]) or ""
    names.update(_RENDER_KEY.findall(render))
    return names


def startup_effects(diff: str, changed: Iterable[str]) -> Dict[str, Any]:
    files = sorted(p for p in changed if p in STARTUP_FILES or _STARTUP_SCRIPT.match(p))
    index_lines: Dict[str, Dict[str, int]] = {}
    for path, line in _changed_lines(diff):
        if path.startswith("backend/") and _INDEX_LINE.search(line):
            entry = index_lines.setdefault(path, {"added": 0, "removed": 0})
            entry["added" if line[0] == "+" else "removed"] += 1
    return {"files": files, "index_lines": {k: index_lines[k] for k in sorted(index_lines)}}


def git_facts(git: Git, candidate_ref: str, fallback_ref: str) -> Dict[str, Any]:
    candidate = commit_identity(git, candidate_ref)
    fallback = commit_identity(git, fallback_ref)
    c, f = candidate["commit"], fallback["commit"]
    changed = [p for p in git(["diff", "--name-only", f, c]).splitlines() if p]
    ancestor = _try(git, ["merge-base", "--is-ancestor", f, c]) is not None
    commits = int(git(["rev-list", "--count", f"{f}..{c}"]).strip() or 0)
    before, after = switch_tokens(git, f), switch_tokens(git, c)
    switches = {}
    for family in sorted(set(before) | set(after)):
        added = sorted(after.get(family, set()) - before.get(family, set()))
        removed = sorted(before.get(family, set()) - after.get(family, set()))
        if added or removed:
            switches[family] = {"added": added, "removed": removed}
    conf_before, conf_after = config_names(git, f), config_names(git, c)
    diff = git(["diff", "--unified=0", "--no-color", f, c, "--", "backend", "frontend/src",
                ":!backend/tests", ":!*.test.js", ":!*.test.jsx"])
    return {
        "candidate": {**candidate, "dependencies": dependency_preimages(git, c)},
        "fallback": {**fallback, "dependencies": dependency_preimages(git, f), "is_ancestor": ancestor},
        "delta": {"commits": commits, "files_changed": len(changed)},
        "switch_changes": switches,
        "switch_lines": switch_lines(diff),
        "configuration_changes": {"added": sorted(conf_after - conf_before), "removed": sorted(conf_before - conf_after)},
        "startup_effects": startup_effects(diff, changed),
    }


# --- the evidence -----------------------------------------------------------------------------------------

def _check_shape(value: Any, shape: Any, where: str) -> None:
    if isinstance(shape, dict):
        if not isinstance(value, dict):
            raise RecordError(f"{where}: expected an object")
        unknown = sorted(set(value) - set(shape))
        if unknown:
            raise RecordError(f"{where}: unknown keys {', '.join(unknown)}")
        for key, sub in shape.items():
            if key in value and value[key] is not None:
                _check_shape(value[key], sub, f"{where}.{key}")
        return
    if not isinstance(value, shape):
        raise RecordError(f"{where}: expected {shape.__name__}")


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield str(k)
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def check_evidence(evidence: Any) -> Dict[str, Any]:
    """The evidence as given, shape-checked, with no value that looks like a secret."""
    if evidence is None:
        return {}
    _check_shape(evidence, EVIDENCE_KEYS, "evidence")
    for text in _strings(evidence):
        for shape in _SECRET_SHAPES:
            if shape.search(text):
                raise RecordError("evidence: a value looks like a secret; the record holds ids and links only")
    for item in evidence.get("tests") or []:
        if not isinstance(item, str):
            raise RecordError("evidence.tests: each entry is a link")
    for item in evidence.get("unresolved") or []:
        if not isinstance(item, str):
            raise RecordError("evidence.unresolved: each entry is a sentence")
    return evidence


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _link(value: Any) -> bool:
    parts = urlsplit(_text(value))
    return parts.scheme == "https" and bool(parts.netloc) and "@" not in parts.netloc


def readiness_url_problem(url: str) -> Optional[str]:
    """Checklist item 2: the exact readiness URL, https, with no credentials, query or fragment."""
    if not url:
        return "missing"
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        return "not an https URL"
    if parts.username or parts.password or "@" in parts.netloc:
        return "carries credentials"
    if parts.query or parts.fragment:
        return "carries a query or fragment"
    if parts.path.rstrip("/") != "/api/health/ready":
        return "is not /api/health/ready"
    return None


# --- the record -------------------------------------------------------------------------------------------

def bindings(facts: Mapping[str, Any], evidence: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """Checklist item 1, one entry per binding: ``bound`` true, or false with what is missing."""
    candidate = facts["candidate"]["commit"]
    out: List[Dict[str, Any]] = []

    def bind(name: str, missing: List[str]) -> None:
        out.append({"binding": name, "bound": not missing, "missing": missing})

    bind("candidate_commit_and_tree", [] if _SHA.match(candidate) else ["candidate commit"])

    missing = [] if _link(evidence.get("review")) else ["evidence.review (link to the reviewed delta)"]
    missing += [f"dependency file {p} at the candidate" for p in REQUIRED_DEPENDENCY_FILES
                if facts["candidate"]["dependencies"].get(p) is None]
    bind("reviewed_delta_and_dependency_preimages", missing)

    backend = evidence.get("backend") or {}
    missing = [] if _text(backend.get("deploy_id")) else ["evidence.backend.deploy_id"]
    answered = _text(backend.get("release_commit")).lower()
    if not answered:
        missing.append("evidence.backend.release_commit (release.commit from /api/health/ready)")
    elif answered != candidate:
        missing.append(f"backend answered {answered[:12]}, not the candidate {candidate[:12]}")
    bind("backend_artifact", missing)

    frontend = evidence.get("frontend") or {}
    missing = [] if _text(frontend.get("deployment_id")) else ["evidence.frontend.deployment_id"]
    served = _text(frontend.get("version_commit")).lower()
    if not served:
        missing.append("evidence.frontend.version_commit (commit from www's /version.json)")
    elif served != candidate:
        missing.append(f"www served {served[:12]}, not the candidate {candidate[:12]}")
    if _text(evidence.get("environment")) == "production" and _text(frontend.get("ref")) != "release/production":
        missing.append("evidence.frontend.ref is not release/production")
    bind("frontend_artifact", missing)

    missing = [f"evidence.{k}" for k in ("service", "environment") if not _text(evidence.get(k))]
    problem = readiness_url_problem(_text(evidence.get("readiness_url")))
    if problem:
        missing.append(f"evidence.readiness_url {problem}")
    bind("service_environment_and_readiness_url", missing)

    fallback = evidence.get("fallback") or {}
    missing = [f"evidence.fallback.{k}" for k in ("backend_deploy_id", "frontend_deployment_id")
               if not _text(fallback.get(k))]
    bind("previous_compatible_build", missing)

    startup = facts["startup_effects"]
    has_effects = bool(startup["files"] or startup["index_lines"])
    bind("migration_index_and_startup_effects",
         [] if not has_effects or _link(evidence.get("review"))
         else ["evidence.review (the startup and index changes listed need a reviewed delta)"])

    bind("configuration_reference",
         [] if _text(evidence.get("configuration_reference")) else ["evidence.configuration_reference"])

    states = evidence.get("switches") or {}
    missing = []
    for family, change in facts["switch_changes"].items():
        for token in change["added"] + change["removed"]:
            state = (states.get(family) or {}).get(token) if isinstance(states.get(family), dict) else None
            if state not in SWITCH_STATES:
                missing.append(f"evidence.switches.{family}.{token} (on or off)")
    bind("changed_capability_switches_and_authorized_state", missing)

    tests = [t for t in evidence.get("tests") or [] if _link(t)]
    bind("selected_test_evidence", [] if tests else ["evidence.tests (at least one link)"])

    bind("unresolved_outcomes", [] if isinstance(evidence.get("unresolved"), list)
         else ["evidence.unresolved ([] when there are none)"])

    approval = evidence.get("approval") or {}
    missing = [] if _link(approval.get("link")) else ["evidence.approval.link"]
    action = _text(approval.get("action"))
    if not action:
        missing.append("evidence.approval.action")
    elif candidate not in action.lower() and candidate[:12] not in action.lower():
        missing.append("evidence.approval.action does not name the candidate commit")
    bind("exact_action_approval", missing)

    results = fallback.get("compatibility") if isinstance(fallback.get("compatibility"), dict) else {}
    missing = [f"evidence.fallback.compatibility.{k} (pass)" for k in COMPATIBILITY if results.get(k) != "pass"]
    if not facts["fallback"]["is_ancestor"]:
        missing.append("the fallback commit is not an ancestor of the candidate")
    if not _link(fallback.get("test")):
        missing.append("evidence.fallback.test (link to the tested fallback)")
    bind("tested_compatible_fallback", missing)
    return out


def build_record(facts: Mapping[str, Any], evidence: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    given = check_evidence(evidence)
    bound = bindings(facts, given)
    held = [b["binding"] for b in bound if not b["bound"]]
    return {
        "schema": SCHEMA,
        "verdict": HOLD if held else COMPLETE,
        "held_bindings": held,
        "authorizes": "nothing: the approval cited authorizes the action, and only that action",
        **facts,
        "evidence": given,
        "bindings": bound,
    }


def render_markdown(record: Mapping[str, Any]) -> str:
    c, f = record["candidate"], record["fallback"]
    lines = [
        f"# Release record: {c['commit'][:12]} (fallback {f['commit'][:12]})",
        "",
        f"**Verdict: {record['verdict']}.** A complete record authorizes nothing; the approval it cites does.",
        "",
        "| | Candidate | Fallback |",
        "| --- | --- | --- |",
        f"| Commit | `{c['commit']}` | `{f['commit']}` |",
        f"| Tree | `{c['tree']}` | `{f['tree']}` |",
        f"| Committed | {c['committed_at']} | {f['committed_at']} |",
    ]
    for path in DEPENDENCY_FILES:
        lines.append(f"| `{path}` sha256 | `{c['dependencies'][path] or 'absent'}` | `{f['dependencies'][path] or 'absent'}` |")
    delta = record["delta"]
    lines += ["", f"Between them: {delta['commits']} commits, {delta['files_changed']} files. "
              f"The fallback is {'an' if f['is_ancestor'] else 'not an'} ancestor of the candidate.", "",
              "## Bindings", "", "| Binding | Bound | Missing |", "| --- | --- | --- |"]
    for b in record["bindings"]:
        lines.append(f"| {b['binding']} | {'yes' if b['bound'] else 'no'} | {'; '.join(b['missing']) or '—'} |")
    lines += ["", "## Capability switch changes", ""]
    if record["switch_changes"]:
        for family, change in record["switch_changes"].items():
            lines.append(f"- `{family}`: added {', '.join(change['added']) or 'none'}; "
                         f"removed {', '.join(change['removed']) or 'none'}")
    else:
        lines.append("- None found. Read the lines below: a token named another way is not found.")
    for path, n in record["switch_lines"].items():
        lines.append(f"- `{path}`: {n} changed lines touch a switch")
    conf = record["configuration_changes"]
    lines += ["", "## Configuration names (no values)", "",
              f"- Added: {', '.join(conf['added']) or 'none'}", f"- Removed: {', '.join(conf['removed']) or 'none'}",
              "", "## Startup, index, migration and backfill effects", ""]
    startup = record["startup_effects"]
    lines.append(f"- Files: {', '.join(startup['files']) or 'none'}")
    for path, n in startup["index_lines"].items():
        lines.append(f"- `{path}`: {n['added']} index lines added, {n['removed']} removed")
    return "\n".join(lines) + "\n"


def main(argv: Optional[Sequence[str]] = None, git: Optional[Git] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--candidate", required=True, help="the candidate commit (or a ref to it)")
    parser.add_argument("--fallback", required=True, help="the previous compatible build's commit")
    parser.add_argument("--evidence", help="the release owner's evidence file (JSON)")
    parser.add_argument("--out", help="write the record's JSON here (default: stdout)")
    parser.add_argument("--markdown", help="also write the record as Markdown here")
    args = parser.parse_args(argv)
    try:
        evidence = json.loads(Path(args.evidence).read_text(encoding="utf-8")) if args.evidence else None
        record = build_record(git_facts(git or repo_git(), args.candidate, args.fallback), evidence)
    except (RecordError, OSError, json.JSONDecodeError) as exc:
        print(f"release_record: {exc}", file=sys.stderr)
        return 1
    text = json.dumps(record, indent=2, sort_keys=True) + "\n"
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    if args.markdown:
        Path(args.markdown).write_text(render_markdown(record), encoding="utf-8")
    for name in record["held_bindings"]:
        print(f"HOLD: {name}", file=sys.stderr)
    return 0 if record["verdict"] == COMPLETE else 3


if __name__ == "__main__":
    sys.exit(main())
