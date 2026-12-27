"""Scripted staging walks (route decision D2, 27 Dec 2026): what keeps them safe.

.github/workflows/staging-walks.yml signs in on staging with script-only
accounts whose details are secrets. These tests hold the rules that make that
safe, so a later edit that breaks one fails here first:
- it starts only by hand or on the timer, from main; never from a pull request;
- only the walk step and the sealing step see a secret, and only WALK_* ones;
- a dispatch input never becomes part of a shell command;
- the target is the staging pair, never a production host;
- only result.json and the sealed evidence are uploaded;
- every walk in walks/rows.json has one spec file naming the same row and person.
"""
import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/staging-walks.yml"
WALKS = ROOT / "walks"
STAGING_SITE = "https://equine-sync-v5-git-main-equine-sync.vercel.app"
STAGING_API = "https://equinesync-api-app-development.onrender.com"


def _workflow():
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    # YAML 1.1 reads the bare key `on` as True.
    data["on"] = data.pop(True, data.get("on"))
    return data


def _steps(job):
    return _workflow()["jobs"][job]["steps"]


def test_starts_only_by_hand_or_on_the_timer():
    triggers = _workflow()["on"]
    assert set(triggers) == {"workflow_dispatch", "schedule"}
    raw = WORKFLOW.read_text(encoding="utf-8")
    code = "\n".join(line for line in raw.splitlines() if not line.lstrip().startswith("#"))
    for forbidden in ("pull_request", "pull_request_target", "workflow_run", "workflow_call", "repository_dispatch"):
        assert forbidden not in code, forbidden


def test_runs_from_main_only_and_reads_secrets_through_the_environment():
    jobs = _workflow()["jobs"]
    assert "github.ref == 'refs/heads/main'" in jobs["plan"]["if"]
    assert jobs["walk"]["needs"] == "plan"
    assert jobs["walk"]["environment"] == "staging-walks"
    assert _workflow()["permissions"] == {"contents": "read"}
    for job in jobs.values():
        assert "permissions" not in job
        assert "environment" not in job or job is jobs["walk"]


def test_only_the_walk_and_seal_steps_see_secrets():
    secret_ref = re.compile(r"secrets(\.|\[)")
    for name, job in _workflow()["jobs"].items():
        assert not secret_ref.search(json.dumps(job.get("env", {}))), f"{name} puts a secret in the job environment"
        for step in job["steps"]:
            env = step.get("env", {})
            text = json.dumps({k: v for k, v in step.items() if k != "env"})
            assert not secret_ref.search(text), f"{name}/{step.get('name')} reads a secret outside env"
            uses_secret = {key for key, value in env.items() if secret_ref.search(str(value))}
            if not uses_secret:
                continue
            assert name == "walk" and step["name"] in ("Walk the row", "Seal the screenshots"), step.get("name")
            assert uses_secret <= {"WALK_EMAIL", "WALK_PASSWORD", "WALK_EVIDENCE_KEY"}
            for value in env.values():
                for ref in re.findall(r"secrets\.([A-Z0-9_]+)", str(value)):
                    assert ref.startswith("WALK_")
                for ref in re.findall(r"format\('([^']+)'", str(value)):
                    assert ref.startswith("WALK_{0}_")


def test_no_dispatch_input_is_part_of_a_command():
    for name, job in _workflow()["jobs"].items():
        for step in job["steps"]:
            assert "${{" not in step.get("run", ""), f"{name}/{step.get('name')} expands an expression inside a command"


def test_installing_runs_no_package_scripts_and_holds_no_secret():
    install = next(s for s in _steps("walk") if s.get("name") == "Install Playwright")
    assert "npm ci --ignore-scripts" in install["run"]
    assert "env" not in install


def test_uploads_only_the_result_and_the_sealed_evidence():
    upload = next(s for s in _steps("walk") if s.get("uses", "").startswith("actions/upload-artifact"))
    paths = [p.strip() for p in upload["with"]["path"].splitlines() if p.strip()]
    assert paths == [
        "walks/results/${{ matrix.run }}/result.json",
        "walks/results/${{ matrix.run }}/evidence.sealed",
    ]
    assert upload["with"]["name"] == "walk-row-${{ matrix.run }}"


def test_targets_the_staging_pair_and_never_production():
    source = (WALKS / "lib/staging.js").read_text(encoding="utf-8")
    assert f"const STAGING_SITE = '{STAGING_SITE}';" in source
    assert f"const STAGING_API = '{STAGING_API}';" in source
    assert "process.env" not in source
    config = (WALKS / "playwright.config.js").read_text(encoding="utf-8")
    assert "baseURL: STAGING_SITE" in config
    assert "retries: 0" in config
    for host in re.findall(r"https://([a-z0-9.-]+)", source + config):
        assert not (host == "equine-sync.com" or host.endswith(".equine-sync.com")), host


def test_every_walk_has_one_spec_naming_the_same_row_and_person():
    rows = json.loads((WALKS / "rows.json").read_text(encoding="utf-8"))["rows"]
    specs = {p.name[: -len(".spec.js")]: p for p in (WALKS / "rows").glob("*.spec.js")}
    runs = [f"{r['row']}.{r['person']}" for r in rows]
    assert len(runs) == len(set(runs))
    assert sorted(specs) == sorted(runs)
    for row in rows:
        run = f"{row['row']}.{row['person']}"
        text = specs[run].read_text(encoding="utf-8")
        assert f"walk({{ row: '{row['row']}', person: '{row['person']}' }}" in text, run
        assert "WALK_PASSWORD" not in text and "WALK_EMAIL" not in text, run
