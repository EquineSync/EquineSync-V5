"""FF-44-R005: one release operations record (backend/scripts/release_record.py).

The record binds an exact candidate and its fallback to the checklist's item 1
(docs/RELEASE_COMPATIBILITY_CHECKLIST.md) and reads HOLD, binding by binding, until each is present.
Most tests build a throwaway git repository with a fallback commit and a candidate commit; a few read
this repository itself. No MongoDB and no network.
"""
import copy
import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("release_record", ROOT / "backend/scripts/release_record.py")
rr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rr)

_GIT_ENV = {**os.environ, "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.invalid",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

FALLBACK_FILES = {
    "backend/requirements.txt": "fastapi==1.0\n",
    "frontend/package-lock.json": '{"lockfileVersion": 3}\n',
    "render.yaml": "services:\n  - type: web\n    envVars:\n      - key: MONGO_URL\n        sync: false\n",
    "backend/core/demo_features.py": 'ENV_VAR = "DEMO_FEATURES"\nOLD_THING = "old_thing"\nKEPT = "kept"\n',
    "backend/core/own_switch.py": 'ENV_VAR = "IDENTITY_FEATURES"\nFEATURE = "own_switch"\nCOLLECTION = "own_switch_rows"\n',
    "backend/core/lifespan.py": "async def on_startup(db):\n    await db.a.create_index('x')\n",
    "backend/core/settings.py": 'import os\nA = os.environ.get("OLD_SETTING")\n',
    "backend/tests/test_demo.py": 'ON = demo_features.enabled("test_only")\n',
}


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, env=_GIT_ENV, capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _commit(repo: Path, files: dict, message: str, remove=()) -> str:
    for path, body in files.items():
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body)
    for path in remove:
        (repo / path).unlink()
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    """A fallback commit, then a candidate that adds and removes a switch, a setting and an index."""
    _git(tmp_path, "init", "-q", "-b", "main")
    fallback = _commit(tmp_path, FALLBACK_FILES, "fallback")
    candidate = _commit(tmp_path, {
        "backend/requirements.txt": "fastapi==1.1\n",
        "backend/core/demo_features.py": 'ENV_VAR = "DEMO_FEATURES"\nNEW_THING = "new_thing"\nKEPT = "kept"\n',
        "backend/core/lifespan.py": "async def on_startup(db):\n    await db.a.create_index('x')\n"
                                    "    await db.b.create_index('y')\n",
        "backend/core/settings.py": 'import os\nB = os.environ.get("NEW_SETTING")\n',
        "backend/core/user.py": 'from core import demo_features\nON = demo_features.enabled("literal_token")\n',
        "backend/tests/test_demo.py": 'ON = demo_features.enabled("test_only_two")\n',
        "render.yaml": "services:\n  - type: web\n    envVars:\n      - key: MONGO_URL\n        sync: false\n"
                       "      - key: NEW_RENDER_KEY\n        sync: false\n",
    }, "candidate")
    return {"path": tmp_path, "git": rr.repo_git(tmp_path), "fallback": fallback, "candidate": candidate}


def _evidence(candidate: str) -> dict:
    return {
        "environment": "production",
        "service": "equinesync-api",
        "readiness_url": "https://api.example.invalid/api/health/ready",
        "review": "https://github.com/EquineSync/EquineSync-V5/pull/1",
        "configuration_reference": "Render environment reviewed on the promotion PR; names only",
        "backend": {"deploy_id": "dep-candidate", "release_commit": candidate},
        "frontend": {"deployment_id": "dpl_candidate", "version_commit": candidate, "ref": "release/production"},
        "fallback": {"backend_deploy_id": "dep-fallback", "frontend_deployment_id": "dpl_fallback",
                     "test": "https://github.com/EquineSync/EquineSync-V5/actions/runs/1",
                     "compatibility": {k: "pass" for k in rr.COMPATIBILITY}},
        "switches": {"DEMO_FEATURES": {"new_thing": "off", "old_thing": "off", "literal_token": "off"}},
        "tests": ["https://github.com/EquineSync/EquineSync-V5/actions/runs/2"],
        "unresolved": [],
        "approval": {"action": f"Promote {candidate} to production",
                     "link": "https://github.com/EquineSync/EquineSync-V5/issues/1#issuecomment-1"},
    }


def _held(record) -> dict:
    return {b["binding"]: b["missing"] for b in record["bindings"] if not b["bound"]}


# --- what git says ----------------------------------------------------------------------------------------

def test_the_record_names_both_exact_commits_and_trees_and_the_delta_between_them(repo):
    facts = rr.git_facts(repo["git"], repo["candidate"], repo["fallback"])
    assert facts["candidate"]["commit"] == repo["candidate"]
    assert facts["fallback"]["commit"] == repo["fallback"]
    assert facts["candidate"]["tree"] == _git(repo["path"], "rev-parse", f"{repo['candidate']}^{{tree}}")
    assert facts["fallback"]["tree"] == _git(repo["path"], "rev-parse", f"{repo['fallback']}^{{tree}}")
    assert facts["fallback"]["is_ancestor"] is True
    assert facts["delta"] == {"commits": 1, "files_changed": 7}


def test_a_branch_name_resolves_to_its_exact_commit(repo):
    facts = rr.git_facts(repo["git"], "main", repo["fallback"])
    assert facts["candidate"]["commit"] == repo["candidate"]


def test_the_dependency_preimages_are_the_lock_files_hashes_at_each_commit(repo):
    import hashlib
    facts = rr.git_facts(repo["git"], repo["candidate"], repo["fallback"])
    assert facts["candidate"]["dependencies"]["backend/requirements.txt"] == hashlib.sha256(b"fastapi==1.1\n").hexdigest()
    assert facts["fallback"]["dependencies"]["backend/requirements.txt"] == hashlib.sha256(b"fastapi==1.0\n").hexdigest()
    assert facts["candidate"]["dependencies"]["frontend/package-lock.json"] == \
        facts["fallback"]["dependencies"]["frontend/package-lock.json"]
    assert facts["candidate"]["dependencies"]["package-lock.json"] is None   # absent in this repo


def test_the_switch_tokens_the_candidate_adds_and_removes_are_listed(repo):
    facts = rr.git_facts(repo["git"], repo["candidate"], repo["fallback"])
    assert facts["switch_changes"] == {"DEMO_FEATURES": {"added": ["literal_token", "new_thing"], "removed": ["old_thing"]}}
    # A token both commits name is not a change, and tests are not read.
    assert "kept" not in json.dumps(facts["switch_changes"]) and "test_only" not in json.dumps(facts["switch_changes"])
    assert facts["switch_lines"] == {"backend/core/user.py": 1}


def test_a_module_with_its_own_switch_variable_counts_only_its_feature_constant(repo):
    tokens = rr.switch_tokens(repo["git"], repo["fallback"])
    assert tokens["IDENTITY_FEATURES"] == {"own_switch"}     # COLLECTION = "own_switch_rows" is not a token
    assert tokens["DEMO_FEATURES"] == {"old_thing", "kept"}


def test_configuration_changes_are_names_only(repo):
    facts = rr.git_facts(repo["git"], repo["candidate"], repo["fallback"])
    assert facts["configuration_changes"] == {"added": ["NEW_RENDER_KEY", "NEW_SETTING"], "removed": ["OLD_SETTING"]}
    assert "MONGO_URL" not in json.dumps(facts["configuration_changes"])   # unchanged


def test_startup_and_index_changes_are_listed_for_the_reviewer(repo):
    facts = rr.git_facts(repo["git"], repo["candidate"], repo["fallback"])
    assert facts["startup_effects"] == {"files": ["backend/core/lifespan.py"],
                                        "index_lines": {"backend/core/lifespan.py": {"added": 1, "removed": 0}}}


def test_a_deleted_file_s_index_lines_count_as_removed(repo):
    later = _commit(repo["path"], {}, "drop the startup file", remove=("backend/core/lifespan.py",))
    facts = rr.git_facts(repo["git"], later, repo["candidate"])
    assert facts["startup_effects"]["index_lines"] == {"backend/core/lifespan.py": {"added": 0, "removed": 2}}


def test_a_fallback_that_is_not_an_ancestor_is_said_so_and_holds(repo):
    _git(repo["path"], "checkout", "-q", "-b", "side", repo["fallback"])
    side = _commit(repo["path"], {"backend/core/side.py": "X = 1\n"}, "side")
    facts = rr.git_facts(repo["git"], repo["candidate"], side)
    assert facts["fallback"]["is_ancestor"] is False
    record = rr.build_record(facts, _evidence(repo["candidate"]))
    assert record["verdict"] == rr.HOLD
    assert _held(record) == {"tested_compatible_fallback": ["the fallback commit is not an ancestor of the candidate"]}


def test_a_commit_that_does_not_exist_is_an_error_not_a_record(repo):
    with pytest.raises(rr.RecordError):
        rr.git_facts(repo["git"], "f" * 40, repo["fallback"])


# --- the bindings -----------------------------------------------------------------------------------------

def test_every_binding_present_reads_complete_and_still_authorizes_nothing(repo):
    record = rr.build_record(rr.git_facts(repo["git"], repo["candidate"], repo["fallback"]), _evidence(repo["candidate"]))
    assert record["verdict"] == rr.COMPLETE
    assert record["held_bindings"] == []
    assert [b["binding"] for b in record["bindings"]] == [
        "candidate_commit_and_tree", "reviewed_delta_and_dependency_preimages", "backend_artifact",
        "frontend_artifact", "service_environment_and_readiness_url", "previous_compatible_build",
        "migration_index_and_startup_effects", "configuration_reference",
        "changed_capability_switches_and_authorized_state", "selected_test_evidence", "unresolved_outcomes",
        "exact_action_approval", "tested_compatible_fallback"]
    assert record["authorizes"].startswith("nothing")


def test_with_no_evidence_every_evidence_binding_holds_and_says_what_is_missing(repo):
    record = rr.build_record(rr.git_facts(repo["git"], repo["candidate"], repo["fallback"]), None)
    assert record["verdict"] == rr.HOLD
    held = _held(record)
    assert "candidate_commit_and_tree" not in held
    assert set(held) == {b["binding"] for b in record["bindings"]} - {"candidate_commit_and_tree"}
    assert "evidence.backend.deploy_id" in held["backend_artifact"]
    assert "evidence.switches.DEMO_FEATURES.new_thing (on or off)" in held["changed_capability_switches_and_authorized_state"]


@pytest.mark.parametrize("change, binding, missing", [
    (lambda e, c: e["backend"].update(release_commit="b" * 40), "backend_artifact",
     "backend answered bbbbbbbbbbbb, not the candidate"),
    (lambda e, c: e["frontend"].update(version_commit="c" * 40), "frontend_artifact",
     "www served cccccccccccc, not the candidate"),
    (lambda e, c: e["frontend"].update(ref="main"), "frontend_artifact", "evidence.frontend.ref is not release/production"),
    (lambda e, c: e["frontend"].pop("deployment_id"), "frontend_artifact", "evidence.frontend.deployment_id"),
    (lambda e, c: e["fallback"].pop("backend_deploy_id"), "previous_compatible_build", "evidence.fallback.backend_deploy_id"),
    (lambda e, c: e.pop("configuration_reference"), "configuration_reference", "evidence.configuration_reference"),
    (lambda e, c: e.update(tests=[]), "selected_test_evidence", "evidence.tests (at least one link)"),
    (lambda e, c: e.update(tests=["not a link"]), "selected_test_evidence", "evidence.tests (at least one link)"),
    (lambda e, c: e.pop("unresolved"), "unresolved_outcomes", "evidence.unresolved ([] when there are none)"),
    (lambda e, c: e["approval"].update(action="Promote the candidate"), "exact_action_approval",
     "evidence.approval.action does not name the candidate commit"),
    (lambda e, c: e["approval"].update(link="http://example.invalid/x"), "exact_action_approval", "evidence.approval.link"),
    (lambda e, c: e["fallback"]["compatibility"].update(capability_flags="unknown"), "tested_compatible_fallback",
     "evidence.fallback.compatibility.capability_flags (pass)"),
    (lambda e, c: e["fallback"]["compatibility"].pop("provider_effect_ledger"), "tested_compatible_fallback",
     "evidence.fallback.compatibility.provider_effect_ledger (pass)"),
    (lambda e, c: e["fallback"].pop("test"), "tested_compatible_fallback",
     "evidence.fallback.test (link to the tested fallback)"),
    (lambda e, c: e["switches"]["DEMO_FEATURES"].update(new_thing="maybe"), "changed_capability_switches_and_authorized_state",
     "evidence.switches.DEMO_FEATURES.new_thing (on or off)"),
    (lambda e, c: e["switches"]["DEMO_FEATURES"].pop("old_thing"), "changed_capability_switches_and_authorized_state",
     "evidence.switches.DEMO_FEATURES.old_thing (on or off)"),
], ids=["backend_other_commit", "www_other_commit", "www_other_branch", "no_frontend_deployment",
        "no_fallback_backend", "no_configuration_reference", "no_tests", "tests_not_links", "no_unresolved",
        "approval_names_no_commit", "approval_not_https", "compatibility_unknown", "compatibility_missing",
        "no_fallback_test", "switch_state_maybe", "removed_switch_no_state"])
def test_each_missing_or_wrong_binding_holds_on_its_own(repo, change, binding, missing):
    evidence = _evidence(repo["candidate"])
    change(evidence, repo["candidate"])
    record = rr.build_record(rr.git_facts(repo["git"], repo["candidate"], repo["fallback"]), evidence)
    assert record["verdict"] == rr.HOLD
    held = _held(record)
    assert list(held) == [binding]
    assert any(m.startswith(missing) for m in held[binding]), held[binding]


def test_a_staging_record_does_not_need_the_production_branch(repo):
    evidence = _evidence(repo["candidate"])
    evidence["environment"] = "staging"
    evidence["frontend"]["ref"] = "main"
    record = rr.build_record(rr.git_facts(repo["git"], repo["candidate"], repo["fallback"]), evidence)
    assert record["verdict"] == rr.COMPLETE


def test_an_approval_may_name_the_candidate_by_its_twelve_character_prefix(repo):
    evidence = _evidence(repo["candidate"])
    evidence["approval"]["action"] = f"Promote {repo['candidate'][:12]}"
    assert rr.build_record(rr.git_facts(repo["git"], repo["candidate"], repo["fallback"]), evidence)["verdict"] == rr.COMPLETE


def test_a_delta_with_no_startup_effects_needs_no_review_for_them(repo):
    later = _commit(repo["path"], {"backend/core/plain.py": "X = 2\n"}, "plain change")
    evidence = _evidence(later)
    evidence.pop("review")
    record = rr.build_record(rr.git_facts(repo["git"], later, repo["candidate"]), evidence)
    held = _held(record)
    assert "migration_index_and_startup_effects" not in held
    assert held["reviewed_delta_and_dependency_preimages"] == ["evidence.review (link to the reviewed delta)"]


@pytest.mark.parametrize("url, problem", [
    ("", "missing"),
    ("http://api.example.invalid/api/health/ready", "not an https URL"),
    ("https://user:pw@api.example.invalid/api/health/ready", "carries credentials"),
    ("https://api.example.invalid/api/health/ready?token=x", "carries a query or fragment"),
    ("https://api.example.invalid/api/health/live", "is not /api/health/ready"),
    ("https://api.example.invalid/api/health/ready", None),
    ("https://api.example.invalid/api/health/ready/", None),
], ids=["missing", "http", "credentials", "query", "liveness", "exact", "trailing_slash"])
def test_the_readiness_url_is_exact_and_credential_free(url, problem):
    assert rr.readiness_url_problem(url) == problem


# --- the evidence file ------------------------------------------------------------------------------------

def test_an_unknown_evidence_key_is_refused(repo):
    evidence = _evidence(repo["candidate"])
    evidence["backend"]["api_key"] = "x"
    with pytest.raises(rr.RecordError, match="unknown keys api_key"):
        rr.build_record(rr.git_facts(repo["git"], repo["candidate"], repo["fallback"]), evidence)


@pytest.mark.parametrize("value", [
    "sk_live_" + "a" * 24, "rk_test_" + "b" * 24, "whsec_" + "c" * 20, "ghp_" + "d" * 36,
    "Bearer " + "e" * 30, "https://user:secret@db.example.invalid/x",
    "-----BEGIN PRIVATE KEY-----", "eyJ" + "a" * 20 + "." + "b" * 20 + "." + "c" * 20,
], ids=["stripe_live", "stripe_restricted", "webhook", "github", "bearer", "url_credentials", "private_key", "jwt"])
def test_a_value_that_looks_like_a_secret_is_refused(repo, value):
    evidence = _evidence(repo["candidate"])
    evidence["unresolved"] = [value]
    with pytest.raises(rr.RecordError, match="looks like a secret"):
        rr.build_record(rr.git_facts(repo["git"], repo["candidate"], repo["fallback"]), evidence)


def test_a_value_of_the_wrong_type_is_refused(repo):
    evidence = _evidence(repo["candidate"])
    evidence["tests"] = "https://github.com/x"
    with pytest.raises(rr.RecordError, match="evidence.tests: expected list"):
        rr.build_record(rr.git_facts(repo["git"], repo["candidate"], repo["fallback"]), evidence)


def test_the_evidence_is_kept_as_given(repo):
    evidence = _evidence(repo["candidate"])
    record = rr.build_record(rr.git_facts(repo["git"], repo["candidate"], repo["fallback"]), copy.deepcopy(evidence))
    assert record["evidence"] == evidence


# --- the command ------------------------------------------------------------------------------------------

def test_the_command_writes_the_record_and_its_markdown_and_exits_by_verdict(repo, tmp_path, capsys):
    out, md, ev = tmp_path / "record.json", tmp_path / "record.md", tmp_path / "evidence.json"
    ev.write_text(json.dumps(_evidence(repo["candidate"])))
    args = ["--candidate", repo["candidate"], "--fallback", repo["fallback"], "--out", str(out), "--markdown", str(md)]
    assert rr.main([*args, "--evidence", str(ev)], git=repo["git"]) == 0
    record = json.loads(out.read_text())
    assert record["schema"] == "release_record.v1" and record["verdict"] == "COMPLETE"
    text = md.read_text()
    assert f"# Release record: {repo['candidate'][:12]} (fallback {repo['fallback'][:12]})" in text
    assert "**Verdict: COMPLETE.** A complete record authorizes nothing" in text
    assert "| exact_action_approval | yes | — |" in text
    assert "- `DEMO_FEATURES`: added literal_token, new_thing; removed old_thing" in text

    assert rr.main(args, git=repo["git"]) == 3          # no evidence: HOLD
    assert "HOLD: backend_artifact" in capsys.readouterr().err
    assert json.loads(out.read_text())["verdict"] == "HOLD"
    assert "| backend_artifact | no | evidence.backend.deploy_id;" in md.read_text()


def test_the_command_refuses_secret_evidence_and_writes_nothing(repo, tmp_path, capsys):
    out, ev = tmp_path / "record.json", tmp_path / "evidence.json"
    evidence = _evidence(repo["candidate"])
    evidence["service"] = "sk_live_" + "z" * 24
    ev.write_text(json.dumps(evidence))
    code = rr.main(["--candidate", repo["candidate"], "--fallback", repo["fallback"], "--evidence", str(ev),
                    "--out", str(out)], git=repo["git"])
    assert code == 1
    assert not out.exists()
    err = capsys.readouterr().err
    assert "looks like a secret" in err and "zzzz" not in err


def test_the_command_reports_an_unknown_commit_as_an_error(repo, tmp_path):
    assert rr.main(["--candidate", "f" * 40, "--fallback", repo["fallback"], "--out", str(tmp_path / "r.json")],
                   git=repo["git"]) == 1


# --- this repository --------------------------------------------------------------------------------------

def test_this_repository_s_switch_tokens_are_found_in_each_way_they_are_named():
    tokens = rr.switch_tokens(rr.repo_git(ROOT), "HEAD")
    assert "phone_notifications" in tokens["COMMS_FEATURES"]          # a family module's constant
    assert "break_glass" in tokens["IDENTITY_FEATURES"]               # a module's own FEATURE
    assert "break_glass_grants" not in tokens["IDENTITY_FEATURES"]    # its COLLECTION is not a token
    assert "dispatch_ledger" in tokens["COMMS_FEATURES"]              # comms_features.enabled("dispatch_ledger")
    assert "under_13_guardian_profiles" in tokens["IDENTITY_FEATURES"]   # tested against os.environ.get(...)
    assert "attachment_read_recheck" in tokens["COMMS_FEATURES"]      # a COMMS_FEATURES=... note


def test_nothing_runs_the_record_on_a_deploy():
    """It is a hand-run tool: neither workflow nor the hosting blueprint calls it."""
    for path in (".github/workflows/deploy.yml", ".github/workflows/ci.yml", "render.yaml"):
        assert "release_record" not in (ROOT / path).read_text(), path
