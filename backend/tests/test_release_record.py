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

# What git itself says points it at a repository (GIT_DIR, GIT_WORK_TREE, GIT_INDEX_FILE ...). The fixtures
# drop these from the environment they run git in, read when each command runs, so a caller's (a git hook
# exports GIT_DIR) can never point a fixture's commits at another repository. Read here, not from the script.
_GIT_LOCAL_VARS = frozenset(subprocess.run(["git", "rev-parse", "--local-env-vars"], capture_output=True,
                                           text=True, check=True).stdout.split())


def _git_env() -> dict:
    env = {k: v for k, v in os.environ.items() if k not in _GIT_LOCAL_VARS}
    env.update({"GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
                "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.invalid",
                "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
    return env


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
    done = subprocess.run(["git", *args], cwd=repo, env=_git_env(), capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _commit(repo: Path, files: dict, message: str, remove=()) -> str:
    for path, body in files.items():
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(body, bytes):
            target.write_bytes(body)
        else:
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


def _evidence(candidate: str, fallback: str) -> dict:
    return {
        "environment": "production",
        "service": "equinesync-api",
        "readiness_url": "https://api.example.invalid/api/health/ready",
        "review": "https://github.com/EquineSync/EquineSync-V5/pull/1",
        "configuration_reference": "Render environment reviewed on the promotion PR; names only",
        "backend": {"deploy_id": "dep-candidate", "release_commit": candidate, "artifact_sha256": "a" * 64},
        "frontend": {"deployment_id": "dpl_candidate", "version_commit": candidate, "ref": "release/production",
                     "artifact_sha256": "sha256:" + "b" * 64},
        "migrations": {"versions": ["lifespan index b.y (create_index)"]},
        "fallback": {"backend_deploy_id": "dep-fallback", "frontend_deployment_id": "dpl_fallback",
                     "backend_release_commit": fallback, "frontend_version_commit": fallback,
                     "test": "https://github.com/EquineSync/EquineSync-V5/actions/runs/1",
                     "compatibility": {k: "pass" for k in rr.COMPATIBILITY}},
        "switches": {"DEMO_FEATURES": {"new_thing": "off", "old_thing": "off", "literal_token": "off"}},
        "switch_lines_reviewed": ["backend/core/user.py"],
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
    record = rr.build_record(facts, _evidence(repo["candidate"], side))
    assert record["verdict"] == rr.HOLD
    assert _held(record) == {"tested_compatible_fallback": ["the fallback commit is not an ancestor of the candidate"]}


def test_a_commit_that_does_not_exist_is_an_error_not_a_record(repo):
    with pytest.raises(rr.RecordError):
        rr.git_facts(repo["git"], "f" * 40, repo["fallback"])


def _other_repo(tmp_path: Path) -> tuple:
    other = tmp_path / "other"
    other.mkdir()
    _git(other, "init", "-q", "-b", "main")
    head = _commit(other, {"kept.txt": "not a fixture file\n"}, "other")
    return other, head


def test_an_inherited_git_dir_does_not_point_the_record_at_another_repository(repo, tmp_path, monkeypatch):
    other, other_head = _other_repo(tmp_path)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    git = rr.repo_git(repo["path"])
    assert git(["rev-parse", "HEAD"]).strip() == repo["candidate"] != other_head
    facts = rr.git_facts(git, repo["candidate"], repo["fallback"])
    assert facts["candidate"]["commit"] == repo["candidate"]
    assert facts["candidate"]["dependencies"]["backend/requirements.txt"] is not None


def test_an_inherited_git_dir_does_not_point_the_fixtures_at_another_repository(tmp_path, monkeypatch):
    """The test's own git helpers drop the variables too: an exported GIT_DIR (a git hook's) must never
    let a fixture commit into, or rewrite the tree of, the repository it names."""
    other, head = _other_repo(tmp_path)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    here = tmp_path / "here"
    here.mkdir()
    _git(here, "init", "-q", "-b", "main")
    _commit(here, {"a.txt": "fixture\n"}, "fixture")
    monkeypatch.delenv("GIT_DIR")
    assert _git(other, "rev-parse", "HEAD") == head
    assert _git(other, "ls-files") == "kept.txt"


@pytest.mark.parametrize("settings, attributes", [
    ({"diff.noprefix": "true", "diff.mnemonicPrefix": "true"}, None),
    ({"diff.srcPrefix": "x/", "diff.dstPrefix": "y/"}, None),
    ({"diff.external": "true"}, None),
    ({"diff.probe.textconv": "true"}, "*.py diff=probe\n"),
], ids=["noprefix", "src_dst_prefix", "external_diff", "textconv"])
def test_the_owner_s_diff_settings_do_not_hide_changed_switch_lines(repo, settings, attributes):
    """Each setting, in the repository's own config so the result never depends on the machine, changes or
    empties the diff the record reads: no prefix, other prefixes, or an external diff that prints nothing.
    The record must still find the changed switch use, and still hold without its state and its read."""
    later = _commit(repo["path"], {
        "backend/core/elsewhere.py": 'from core import demo_features\nON = demo_features.enabled("kept")\n',
    }, "use an existing switch somewhere new")
    for key, value in settings.items():
        _git(repo["path"], "config", key, value)
    if attributes:   # a textconv filter applies through an attribute, here in the repository's own info file
        (repo["path"] / ".git" / "info").mkdir(exist_ok=True)
        (repo["path"] / ".git" / "info" / "attributes").write_text(attributes)
    facts = rr.git_facts(repo["git"], later, repo["candidate"])
    assert facts["switch_lines"] == {"backend/core/elsewhere.py": 1}
    assert facts["switch_uses_changed"] == {"DEMO_FEATURES": ["kept"]}
    record = rr.build_record(facts, _evidence(later, repo["candidate"]))
    assert record["verdict"] == rr.HOLD
    assert "evidence.switches.DEMO_FEATURES.kept (on or off)" in _held(record)[
        "changed_capability_switches_and_authorized_state"]


def test_a_moved_file_s_switch_use_is_still_seen(repo):
    """With rename detection, a file moved unchanged gives the switch diff no lines at all. Without it, the
    use shows as removed under the old path and added under the new one, so it needs a state and a read."""
    body = (repo["path"] / "backend/core/user.py").read_text()
    later = _commit(repo["path"], {"backend/core/moved_user.py": body}, "move a file that uses a switch",
                    remove=("backend/core/user.py",))
    facts = rr.git_facts(repo["git"], later, repo["candidate"])
    assert facts["switch_uses_changed"] == {"DEMO_FEATURES": ["literal_token"]}
    assert facts["switch_lines"] == {"backend/core/moved_user.py": 1, "backend/core/user.py": 1}


def test_a_renamed_startup_file_is_still_listed_and_still_needs_its_versions(repo):
    """Rename detection would list a renamed file under its new name only, and the new name is not a startup
    path. The record lists the old path too, so the migration and index binding is still asked for."""
    body = (repo["path"] / "backend/core/lifespan.py").read_text() + "    await db.c.create_index('z')\n"
    later = _commit(repo["path"], {"backend/core/startup_moved.py": body}, "move the startup file",
                    remove=("backend/core/lifespan.py",))
    facts = rr.git_facts(repo["git"], later, repo["candidate"])
    assert "backend/core/lifespan.py" in facts["startup_effects"]["files"]
    evidence = _evidence(later, repo["candidate"])
    evidence.pop("migrations")
    assert "migration_index_and_startup_effects" in _held(rr.build_record(facts, evidence))


def test_a_lock_file_that_is_there_but_cannot_be_read_is_an_error_not_absent(repo):
    def unreadable(args, raw=False):
        if args[:1] == ["show"] and args[1] == f"{repo['fallback']}:backend/requirements.txt":
            raise rr.GitError("git show: fatal: unable to read", 128)
        return repo["git"](args, raw=raw)
    with pytest.raises(rr.RecordError, match="unable to read"):
        rr.git_facts(unreadable, repo["candidate"], repo["fallback"])
    # A path the tree does not hold is still simply absent.
    facts = rr.git_facts(repo["git"], repo["candidate"], repo["fallback"])
    assert facts["fallback"]["dependencies"]["package-lock.json"] is None


def test_a_lock_file_is_hashed_as_its_stored_bytes(repo):
    import hashlib
    body = "fastapi==1.2\r\n# café\r\n".encode("utf-8")
    later = _commit(repo["path"], {"backend/requirements.txt": body}, "crlf lock file")
    facts = rr.git_facts(repo["git"], later, repo["candidate"])
    assert facts["candidate"]["dependencies"]["backend/requirements.txt"] == hashlib.sha256(body).hexdigest()


def test_a_scan_that_fails_is_an_error_not_an_empty_scan(repo):
    def failing(args, raw=False):
        if args[:1] == ["grep"] and repo["candidate"] in args:
            raise rr.GitError("git grep: fatal", 128)
        return repo["git"](args, raw=raw)
    with pytest.raises(rr.RecordError, match="fatal"):
        rr.git_facts(failing, repo["candidate"], repo["fallback"])


def test_a_single_quoted_setting_and_a_lookup_with_a_default_are_both_found(repo):
    later = _commit(repo["path"], {
        "backend/core/quoted.py": "import os\nQ = os.getenv('QUOTED_SETTING', '')\n",
        "backend/core/defaulted.py": ('import os\n'
                                      'ON = "probe_token" in (os.environ.get("PROBE_FEATURES", "") or "").split(",")\n'),
    }, "two spellings")
    facts = rr.git_facts(repo["git"], later, repo["candidate"])
    # PROBE_FEATURES is read through os.environ.get, so it is a configuration name as well as a switch.
    assert facts["configuration_changes"]["added"] == ["PROBE_FEATURES", "QUOTED_SETTING"]
    assert facts["switch_changes"].get("PROBE_FEATURES") == {"added": ["probe_token"], "removed": []}


def test_a_changed_use_of_an_existing_switch_needs_a_state_and_a_read(repo):
    later = _commit(repo["path"], {
        "backend/core/elsewhere.py": 'from core import demo_features\nON = demo_features.enabled("kept")\n',
    }, "use an existing switch somewhere new")
    facts = rr.git_facts(repo["git"], later, repo["candidate"])
    assert facts["switch_changes"] == {}
    assert facts["switch_uses_changed"] == {"DEMO_FEATURES": ["kept"]}
    evidence = _evidence(later, repo["candidate"])
    record = rr.build_record(facts, evidence)
    assert _held(record) == {"changed_capability_switches_and_authorized_state": [
        "evidence.switches.DEMO_FEATURES.kept (on or off)",
        "evidence.switch_lines_reviewed (backend/core/elsewhere.py: its changed switch lines read)"]}
    evidence["switches"]["DEMO_FEATURES"]["kept"] = "on"
    evidence["switch_lines_reviewed"] = ["backend/core/elsewhere.py"]
    assert rr.build_record(facts, evidence)["verdict"] == rr.COMPLETE


# --- the bindings -----------------------------------------------------------------------------------------

def test_every_binding_present_reads_complete_and_still_authorizes_nothing(repo):
    facts = rr.git_facts(repo["git"], repo["candidate"], repo["fallback"])
    record = rr.build_record(facts, _evidence(repo["candidate"], repo["fallback"]))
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
    (lambda e, c: e["backend"].pop("artifact_sha256"), "backend_artifact",
     "evidence.backend.artifact_sha256 (the deployed image's sha256)"),
    (lambda e, c: e["frontend"].update(artifact_sha256="dpl_not_a_hash"), "frontend_artifact",
     "evidence.frontend.artifact_sha256 is not a sha256"),
    (lambda e, c: e.update(environment="staging") or e["frontend"].pop("ref"), "frontend_artifact",
     "evidence.frontend.ref (the source branch)"),
    (lambda e, c: e.update(environment="Production") or e["frontend"].update(ref="main"), "frontend_artifact",
     "evidence.frontend.ref is not release/production"),
    (lambda e, c: e.update(environment="prod"), "service_environment_and_readiness_url",
     "evidence.environment (production or staging)"),
    (lambda e, c: e["fallback"].update(backend_release_commit="d" * 40), "previous_compatible_build",
     "evidence.fallback.backend_release_commit is dddddddddddd, not the fallback"),
    (lambda e, c: e["fallback"].pop("frontend_version_commit"), "previous_compatible_build",
     "evidence.fallback.frontend_version_commit (the fallback's /version.json)"),
    (lambda e, c: e.pop("migrations"), "migration_index_and_startup_effects",
     "evidence.migrations (the versions these changes bring, or why none applies)"),
    (lambda e, c: e.update(switch_lines_reviewed=[]), "changed_capability_switches_and_authorized_state",
     "evidence.switch_lines_reviewed (backend/core/user.py: its changed switch lines read)"),
    (lambda e, c: e["approval"].update(link="https://["), "exact_action_approval", "evidence.approval.link"),
], ids=["backend_other_commit", "www_other_commit", "www_other_branch", "no_frontend_deployment",
        "no_fallback_backend", "no_configuration_reference", "no_tests", "tests_not_links", "no_unresolved",
        "approval_names_no_commit", "approval_not_https", "compatibility_unknown", "compatibility_missing",
        "no_fallback_test", "switch_state_maybe", "removed_switch_no_state",
        "no_backend_artifact_hash", "frontend_hash_not_sha256", "staging_no_source_branch",
        "production_capitalized_other_branch", "environment_unknown", "fallback_backend_other_commit",
        "no_fallback_frontend_commit", "no_migration_versions", "switch_lines_not_read", "approval_link_unparseable"])
def test_each_missing_or_wrong_binding_holds_on_its_own(repo, change, binding, missing):
    evidence = _evidence(repo["candidate"], repo["fallback"])
    change(evidence, repo["candidate"])
    record = rr.build_record(rr.git_facts(repo["git"], repo["candidate"], repo["fallback"]), evidence)
    assert record["verdict"] == rr.HOLD
    held = _held(record)
    assert list(held) == [binding]
    assert any(m.startswith(missing) for m in held[binding]), held[binding]


def test_a_staging_record_does_not_need_the_production_branch(repo):
    evidence = _evidence(repo["candidate"], repo["fallback"])
    evidence["environment"] = "staging"
    evidence["frontend"]["ref"] = "main"
    record = rr.build_record(rr.git_facts(repo["git"], repo["candidate"], repo["fallback"]), evidence)
    assert record["verdict"] == rr.COMPLETE


def test_an_approval_may_name_the_candidate_by_its_twelve_character_prefix(repo):
    evidence = _evidence(repo["candidate"], repo["fallback"])
    evidence["approval"]["action"] = f"Promote {repo['candidate'][:12]}"
    assert rr.build_record(rr.git_facts(repo["git"], repo["candidate"], repo["fallback"]), evidence)["verdict"] == rr.COMPLETE


_NO_HOST = "https://:443/x"          # a netloc (":443") but no host


@pytest.mark.parametrize("change, held_bindings", [
    (lambda e: e.update(review=_NO_HOST), {
        "reviewed_delta_and_dependency_preimages": ["evidence.review (link to the reviewed delta)"],
        "migration_index_and_startup_effects": [
            "evidence.review (the startup and index changes listed need a reviewed delta)"]}),
    (lambda e: e.update(tests=[_NO_HOST]), {
        "selected_test_evidence": ["evidence.tests (at least one link)"]}),
    (lambda e: e["approval"].update(link=_NO_HOST), {
        "exact_action_approval": ["evidence.approval.link"]}),
    (lambda e: e["fallback"].update(test=_NO_HOST), {
        "tested_compatible_fallback": ["evidence.fallback.test (link to the tested fallback)"]}),
], ids=["review", "tests", "approval", "fallback_test"])
def test_a_link_that_names_no_host_holds_each_binding_that_needs_a_link(repo, change, held_bindings):
    """All five uses of the link check: ``review`` holds both bindings that read it."""
    evidence = _evidence(repo["candidate"], repo["fallback"])
    change(evidence)
    record = rr.build_record(rr.git_facts(repo["git"], repo["candidate"], repo["fallback"]), evidence)
    assert record["verdict"] == rr.HOLD
    assert _held(record) == held_bindings


def test_a_delta_with_no_startup_effects_needs_no_review_for_them(repo):
    later = _commit(repo["path"], {"backend/core/plain.py": "X = 2\n"}, "plain change")
    evidence = _evidence(later, repo["candidate"])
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
    ("https://[", "is not a URL"),
    ("https://api.example.invalid:bad/api/health/ready", "has an invalid port"),
    ("https://api.example.invalid:99999/api/health/ready", "has an invalid port"),
    ("https://api.example.invalid:8443/api/health/ready", None),
], ids=["missing", "http", "credentials", "query", "liveness", "exact", "trailing_slash", "unparseable",
        "port_not_a_number", "port_out_of_range", "port_valid"])
def test_the_readiness_url_is_exact_and_credential_free(url, problem):
    assert rr.readiness_url_problem(url) == problem


# --- the evidence file ------------------------------------------------------------------------------------

def test_an_unknown_evidence_key_is_refused(repo):
    evidence = _evidence(repo["candidate"], repo["fallback"])
    evidence["backend"]["api_key"] = "x"
    allowed = r"evidence.backend: 1 unknown key\(s\); the keys allowed here are deploy_id, release_commit, artifact_sha256"
    with pytest.raises(rr.RecordError, match=allowed):
        rr.build_record(rr.git_facts(repo["git"], repo["candidate"], repo["fallback"]), evidence)


def test_an_unknown_compatibility_result_is_refused_without_repeating_it(repo):
    evidence = _evidence(repo["candidate"], repo["fallback"])
    evidence["fallback"]["compatibility"]["queue_identity" + "_typo"] = "pass"
    with pytest.raises(rr.RecordError, match=r"evidence.fallback.compatibility: 1 unknown key\(s\)") as refused:
        rr.build_record(rr.git_facts(repo["git"], repo["candidate"], repo["fallback"]), evidence)
    assert "_typo" not in str(refused.value)
    evidence["fallback"]["compatibility"] = {k: "pass" for k in rr.COMPATIBILITY}
    evidence["fallback"]["compatibility"]["capability_flags"] = True
    with pytest.raises(rr.RecordError, match="evidence.fallback.compatibility.capability_flags: expected str"):
        rr.build_record(rr.git_facts(repo["git"], repo["candidate"], repo["fallback"]), evidence)


def test_an_unknown_key_is_never_repeated_in_the_refusal(repo, tmp_path, capsys):
    """A secret pasted as a key must not reach the terminal: the refusal counts unknown keys, never names them."""
    out, ev = tmp_path / "record.json", tmp_path / "evidence.json"
    evidence = _evidence(repo["candidate"], repo["fallback"])
    evidence["sk_live_" + "k" * 24] = "x"
    ev.write_text(json.dumps(evidence))
    code = rr.main(["--candidate", repo["candidate"], "--fallback", repo["fallback"], "--evidence", str(ev),
                    "--out", str(out)], git=repo["git"])
    assert code == 1 and not out.exists()
    err = capsys.readouterr().err
    assert "1 unknown key(s)" in err and "kkkk" not in err and "sk_live" not in err


@pytest.mark.parametrize("value", [
    "sk_live_" + "a" * 24, "rk_test_" + "b" * 24, "whsec_" + "c" * 20, "ghp_" + "d" * 36,
    "Bearer " + "e" * 30, "https://user:secret@db.example.invalid/x",
    "-----BEGIN PRIVATE KEY-----", "eyJ" + "a" * 20 + "." + "b" * 20 + "." + "c" * 20,
    "github_pat_" + "11ABCDEFG0" + "x" * 12 + "_" + "y" * 59,
], ids=["stripe_live", "stripe_restricted", "webhook", "github", "bearer", "url_credentials", "private_key", "jwt",
        "github_fine_grained"])
def test_a_value_that_looks_like_a_secret_is_refused(repo, value):
    evidence = _evidence(repo["candidate"], repo["fallback"])
    evidence["unresolved"] = [value]
    with pytest.raises(rr.RecordError, match="looks like a secret"):
        rr.build_record(rr.git_facts(repo["git"], repo["candidate"], repo["fallback"]), evidence)


def test_a_value_of_the_wrong_type_is_refused(repo):
    evidence = _evidence(repo["candidate"], repo["fallback"])
    evidence["tests"] = "https://github.com/x"
    with pytest.raises(rr.RecordError, match="evidence.tests: expected list"):
        rr.build_record(rr.git_facts(repo["git"], repo["candidate"], repo["fallback"]), evidence)


def test_the_evidence_is_kept_as_given(repo):
    evidence = _evidence(repo["candidate"], repo["fallback"])
    record = rr.build_record(rr.git_facts(repo["git"], repo["candidate"], repo["fallback"]), copy.deepcopy(evidence))
    assert record["evidence"] == evidence


# --- the command ------------------------------------------------------------------------------------------

def test_the_command_writes_the_record_and_its_markdown_and_exits_by_verdict(repo, tmp_path, capsys):
    out, md, ev = tmp_path / "record.json", tmp_path / "record.md", tmp_path / "evidence.json"
    ev.write_text(json.dumps(_evidence(repo["candidate"], repo["fallback"])))
    args = ["--candidate", repo["candidate"], "--fallback", repo["fallback"], "--out", str(out), "--markdown", str(md)]
    assert rr.main([*args, "--evidence", str(ev)], git=repo["git"]) == 0
    record = json.loads(out.read_text())
    assert record["schema"] == "release_record.v1" and record["verdict"] == "COMPLETE"
    text = md.read_text()
    assert f"# Release record: {repo['candidate'][:12]} (fallback {repo['fallback'][:12]})" in text
    assert "**Verdict: COMPLETE.** A complete record authorizes nothing" in text
    assert "| exact_action_approval | yes | — |" in text
    assert "- `DEMO_FEATURES`: added literal_token, new_thing; removed old_thing" in text
    assert "Approval cited: https://github.com/EquineSync/EquineSync-V5/issues/1#issuecomment-1" in text
    shown = text.split("## Evidence\n\n```json\n", 1)[1].split("\n```", 1)[0]
    assert json.loads(shown) == _evidence(repo["candidate"], repo["fallback"])

    assert rr.main(args, git=repo["git"]) == 3          # no evidence: HOLD
    assert "HOLD: backend_artifact" in capsys.readouterr().err
    assert json.loads(out.read_text())["verdict"] == "HOLD"
    assert "| backend_artifact | no | evidence.backend.deploy_id;" in md.read_text()


def test_the_command_refuses_secret_evidence_and_writes_nothing(repo, tmp_path, capsys):
    out, ev = tmp_path / "record.json", tmp_path / "evidence.json"
    evidence = _evidence(repo["candidate"], repo["fallback"])
    evidence["service"] = "sk_live_" + "z" * 24
    ev.write_text(json.dumps(evidence))
    code = rr.main(["--candidate", repo["candidate"], "--fallback", repo["fallback"], "--evidence", str(ev),
                    "--out", str(out)], git=repo["git"])
    assert code == 1
    assert not out.exists()
    err = capsys.readouterr().err
    assert "looks like a secret" in err and "zzzz" not in err


def test_a_failed_rerun_leaves_no_earlier_record_at_its_paths(repo, tmp_path, capsys):
    out, md, ev = tmp_path / "record.json", tmp_path / "record.md", tmp_path / "evidence.json"
    ev.write_text(json.dumps(_evidence(repo["candidate"], repo["fallback"])))
    args = ["--candidate", repo["candidate"], "--fallback", repo["fallback"], "--out", str(out), "--markdown", str(md)]
    assert rr.main([*args, "--evidence", str(ev)], git=repo["git"]) == 0
    assert out.exists() and md.exists()
    ev.write_text("{not json")
    assert rr.main([*args, "--evidence", str(ev)], git=repo["git"]) == 1
    assert not out.exists() and not md.exists()
    assert not list(tmp_path.glob("*.partial-*"))
    assert f"removed {out}" in capsys.readouterr().err


def test_a_rerun_with_evidence_that_is_not_utf8_leaves_no_earlier_record(repo, tmp_path, capsys):
    out, md, ev = tmp_path / "record.json", tmp_path / "record.md", tmp_path / "evidence.json"
    ev.write_text(json.dumps(_evidence(repo["candidate"], repo["fallback"])))
    args = ["--candidate", repo["candidate"], "--fallback", repo["fallback"], "--evidence", str(ev),
            "--out", str(out), "--markdown", str(md)]
    assert rr.main(args, git=repo["git"]) == 0
    ev.write_bytes(bytes.fromhex("fffe7b007d00"))               # "{}" saved as UTF-16: not UTF-8
    try:
        code = rr.main(args, git=repo["git"])
    except Exception as exc:                                   # a traceback, not a refusal
        code = repr(exc)
    assert code == 1
    assert not out.exists() and not md.exists()
    assert not list(tmp_path.glob("*.partial-*"))


def test_a_failure_between_the_two_writes_leaves_no_mixed_pair(repo, tmp_path, monkeypatch, capsys):
    out, md, ev = tmp_path / "record.json", tmp_path / "record.md", tmp_path / "evidence.json"
    ev.write_text(json.dumps(_evidence(repo["candidate"], repo["fallback"])))
    args = ["--candidate", repo["candidate"], "--fallback", repo["fallback"], "--evidence", str(ev),
            "--out", str(out), "--markdown", str(md)]
    assert rr.main(args, git=repo["git"]) == 0                 # an earlier run's pair is in place
    real, calls = os.replace, []

    def second_fails(src, dst):
        calls.append(dst)
        if len(calls) == 2:
            raise OSError("disk full")
        return real(src, dst)
    monkeypatch.setattr(rr.os, "replace", second_fails)
    assert rr.main(args, git=repo["git"]) == 1
    assert len(calls) == 2                                     # the JSON was moved in, then the Markdown failed
    assert not out.exists() and not md.exists()                # no pair from two runs is left
    assert not list(tmp_path.glob("*.partial-*"))


def test_a_path_that_cannot_be_removed_does_not_stop_the_clean_up(repo, tmp_path, capsys):
    out, md, ev = tmp_path / "record.json", tmp_path / "record.md", tmp_path / "evidence.json"
    ev.write_text(json.dumps(_evidence(repo["candidate"], repo["fallback"])))
    assert rr.main(["--candidate", repo["candidate"], "--fallback", repo["fallback"], "--evidence", str(ev),
                    "--out", str(out), "--markdown", str(md)], git=repo["git"]) == 0
    folder = tmp_path / "a-folder"
    folder.mkdir()                                             # --out names a folder: it cannot be unlinked
    try:
        code = rr.main(["--candidate", "f" * 40, "--fallback", repo["fallback"], "--evidence", str(ev),
                        "--out", str(folder), "--markdown", str(md)], git=repo["git"])
    except Exception as exc:                                   # a traceback, not a refusal
        code = repr(exc)
    assert code == 1
    assert not md.exists()                                     # the earlier Markdown record is still removed
    assert folder.is_dir()
    assert f"could not remove {folder}" in capsys.readouterr().err


def test_a_usage_error_exits_2_and_leaves_earlier_files_where_they_were(repo, tmp_path):
    out, md, ev = tmp_path / "record.json", tmp_path / "record.md", tmp_path / "evidence.json"
    ev.write_text(json.dumps(_evidence(repo["candidate"], repo["fallback"])))
    assert rr.main(["--candidate", repo["candidate"], "--fallback", repo["fallback"], "--evidence", str(ev),
                    "--out", str(out), "--markdown", str(md)], git=repo["git"]) == 0
    before = (out.read_bytes(), md.read_bytes())
    with pytest.raises(SystemExit) as exc:                     # no --candidate: argparse stops before any read
        rr.main(["--fallback", repo["fallback"], "--out", str(out), "--markdown", str(md)], git=repo["git"])
    assert exc.value.code == 2
    assert (out.read_bytes(), md.read_bytes()) == before       # as the checklist says: left where they were


def test_the_markdown_names_the_json_record_it_was_written_with(repo, tmp_path):
    import hashlib
    out, md, ev = tmp_path / "record.json", tmp_path / "record.md", tmp_path / "evidence.json"
    ev.write_text(json.dumps(_evidence(repo["candidate"], repo["fallback"])))
    assert rr.main(["--candidate", repo["candidate"], "--fallback", repo["fallback"], "--evidence", str(ev),
                    "--out", str(out), "--markdown", str(md)], git=repo["git"]) == 0
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    assert f"JSON record sha256: `{digest}`" in md.read_text()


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


def test_the_checklist_says_what_the_record_checks_and_no_more():
    text = (ROOT / "docs/RELEASE_COMPATIBILITY_CHECKLIST.md").read_text()
    para = text.split("**The per-release record (FF-44-R005).**", 1)[1].split("```bash", 1)[0]
    assert "every changed line" not in para and "checks each item-1 binding" not in para
    assert "a count of the changed lines that touch a switch, not the lines themselves" in para
    assert "`switch_lines_reviewed`" in para
    assert "each artifact's deploy id, served commit and sha256" in para
    assert "the migration and index versions" in para
    assert "matches a fixed list of shapes, so remove secrets before writing the evidence" in para
    assert "So the owner reads the whole diff for switch changes" in para
    assert "So the owner reads the whole diff for startup, migration and backfill effects" in para
    assert "It cannot tell whether the link is an approval, so the owner confirms that it is." in para
    assert "A run that fails removes" not in para               # not every failed run: see the next two
    assert "A run that fails after its arguments are read removes the files it was asked to write" in para
    assert "and names in its error output any it could not remove" in para
    assert "no earlier record is left" not in para              # not true of a file it could not remove
    assert "A usage error, such as a missing `--candidate`, exits 2 before anything is read or written" in para


def test_nothing_runs_the_record_on_a_deploy():
    """It is a hand-run tool: neither workflow nor the hosting blueprint calls it."""
    for path in (".github/workflows/deploy.yml", ".github/workflows/ci.yml", "render.yaml"):
        assert "release_record" not in (ROOT / path).read_text(), path
