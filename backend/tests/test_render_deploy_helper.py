"""FF-44-R001 / FF-44-R005: the Deploy workflow's decision helper
(backend/scripts/render_deploy.py) and its wiring in .github/workflows/deploy.yml.

The workflow's shell bodies are exercised end to end by
scripts/tests/test_deploy_production_readiness.py; these tests run in the
backend suite so the decisions are covered in CI.
"""
import importlib.util
import io
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("render_deploy", ROOT / "backend/scripts/render_deploy.py")
rd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rd)

SHA = "a" * 40
STARTED = datetime(2026, 10, 31, 2, 0, 50, tzinfo=timezone.utc)


def _item(deploy_id, sha, created, wrapped=True):
    deploy = {"id": deploy_id, "commit": {"id": sha}, "createdAt": created}
    return {"deploy": deploy, "cursor": "c"} if wrapped else deploy


# ── select-deploy ────────────────────────────────────────────────────────

def test_picks_the_newest_deploy_of_the_commit_after_the_start():
    listing = [
        _item("dep-other-commit", "b" * 40, "2026-10-31T02:00:55Z"),
        _item("dep-before-start", SHA, "2026-10-31T02:00:39Z"),     # the 31 Oct neighbour, 11 s earlier
        _item("dep-ours", SHA, "2026-10-31T02:00:50.372999Z"),
    ]
    assert rd.select_deploy(listing, SHA, STARTED) == "dep-ours"


def test_of_two_deploys_after_the_start_the_newest_wins():
    # Ours is queued last, so it is the newest of that commit after our POST.
    listing = [_item("dep-ours", SHA, "2026-10-31T02:00:58Z"), _item("dep-also", SHA, "2026-10-31T02:00:51Z")]
    assert rd.select_deploy(listing, SHA, STARTED) == "dep-ours"
    assert rd.select_deploy(list(reversed(listing)), SHA, STARTED) == "dep-ours"


def test_allows_a_few_seconds_of_clock_skew_but_no_more():
    assert rd.select_deploy([_item("dep-skew", SHA, "2026-10-31T02:00:46Z")], SHA, STARTED) == "dep-skew"
    assert rd.select_deploy([_item("dep-old", SHA, "2026-10-31T02:00:44Z")], SHA, STARTED) is None


def test_bare_deploys_are_read_too():
    assert rd.select_deploy([_item("dep-bare", SHA, "2026-10-31T02:01:00Z", wrapped=False)], SHA, STARTED) == "dep-bare"


@pytest.mark.parametrize("listing", [None, {}, "x", [], [{}], [{"deploy": {"id": "d", "commit": {"id": SHA}}}],
                                     [{"deploy": {"id": "", "commit": {"id": SHA}, "createdAt": "2026-10-31T02:01:00Z"}}],
                                     [{"deploy": {"id": "d", "commit": "nope", "createdAt": "2026-10-31T02:01:00Z"}}],
                                     [{"deploy": {"id": "d", "commit": {"id": SHA}, "createdAt": "garbage"}}]])
def test_unusable_listings_select_nothing(listing):
    assert rd.select_deploy(listing, SHA, STARTED) is None


def test_select_cli_prints_the_id_or_fails(capsys):
    env = {"GITHUB_SHA": SHA, "DEPLOY_STARTED_AT": "2026-10-31T02:00:50Z"}
    listing = '[{"deploy": {"id": "dep-ours", "commit": {"id": "%s"}, "createdAt": "2026-10-31T02:00:51Z"}}]' % SHA
    assert rd.main(["select-deploy"], env=env, stdin=io.StringIO(listing)) == 0
    assert capsys.readouterr().out.strip() == "dep-ours"
    assert rd.main(["select-deploy"], env=env, stdin=io.StringIO("[]")) == 1
    assert rd.main(["select-deploy"], env=env, stdin=io.StringIO("not json")) == 1


def test_select_cli_refuses_a_bad_start_time_or_sha():
    with pytest.raises(SystemExit):
        rd.main(["select-deploy"], env={"GITHUB_SHA": SHA, "DEPLOY_STARTED_AT": "soon"}, stdin=io.StringIO("[]"))
    with pytest.raises(SystemExit):
        rd.main(["select-deploy"], env={"GITHUB_SHA": "abc", "DEPLOY_STARTED_AT": "2026-10-31T02:00:50Z"},
                stdin=io.StringIO("[]"))


# ── check-commit ─────────────────────────────────────────────────────────

def test_check_commit_passes_only_on_the_shipped_commit():
    assert "matches" in rd.check_commit({"release": {"commit": SHA, "source": "RENDER_GIT_COMMIT"}}, SHA)
    assert "matches" in rd.check_commit({"release": {"commit": SHA}}, SHA.upper())


@pytest.mark.parametrize("ready", [
    {"release": {"commit": "b" * 40}},                       # another commit
    {"release": {"commit": None, "source": None}},           # no commit known
    {"release": {"commit": None, "source": "RENDER_GIT_COMMIT", "unrecognised": True}},
    {"release": {"commit": "a" * 7}},                        # short id
    {"status": "ok"},                                        # no release field (pre-#669 code)
    {"release": "a" * 40},
    [],
])
def test_check_commit_refuses_anything_else(ready):
    with pytest.raises(SystemExit):
        rd.check_commit(ready, SHA)


def test_check_commit_cli(capsys):
    body = '{"status": "ok", "release": {"commit": "%s"}}' % SHA
    assert rd.main(["check-commit"], env={"GITHUB_SHA": SHA}, stdin=io.StringIO(body)) == 0
    assert "matches" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        rd.main(["check-commit"], env={"GITHUB_SHA": SHA}, stdin=io.StringIO("not json"))


def test_unknown_command_is_refused():
    with pytest.raises(SystemExit):
        rd.main(["deploy"], env={"GITHUB_SHA": SHA}, stdin=io.StringIO(""))


# ── workflow wiring ──────────────────────────────────────────────────────

def _jobs():
    text = (ROOT / ".github/workflows/deploy.yml").read_text(encoding="utf-8")
    gate_d, production = text.split("\n  production:\n", 1)
    return gate_d, production


def _deploy_workflow():
    import yaml

    return yaml.load((ROOT / ".github/workflows/deploy.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def test_gate_d_requires_protected_main_before_requesting_its_environment():
    job = _deploy_workflow()["jobs"]["gate-d-app-development"]
    assert job["environment"]["name"] == "gate-d-app-development"
    assert job["needs"] == ["classify-deploy-request"]
    assert " ".join(job["if"].split()) == (
        "needs.classify-deploy-request.outputs.job == 'gate-d-app-development' && "
        "github.ref_protected && github.ref == 'refs/heads/main' && "
        "(github.event_name == 'push' || "
        "(github.event_name == 'workflow_dispatch' && inputs.target == 'gate-d-app-development'))"
    )


def test_production_requires_a_protected_release_dispatch_for_an_explicit_deploy_target():
    workflow = _deploy_workflow()
    options = workflow["on"]["workflow_dispatch"]["inputs"]["target"]["options"]
    # The protected release also offers a named rollback and a credential-free verification.
    targets = ["production"] + [name for name in options if re.fullmatch(r"production-rollback-[a-f0-9]{8,40}", name)]
    allowed = " || ".join(f"inputs.target == '{name}'" for name in targets)
    if len(targets) > 1:
        allowed = f"({allowed})"
    job = workflow["jobs"]["production"]
    assert job["environment"]["name"].lower() == "production"
    expected_needs = {"classify-deploy-request"}
    if len(targets) > 1:
        expected_needs.add("resolve-production-build")
    assert set(job["needs"]) == expected_needs
    assert " ".join(job["if"].split()) == (
        "needs.classify-deploy-request.outputs.job == 'production' && "
        "github.ref_protected && github.event_name == 'workflow_dispatch' && "
        f"github.ref == 'refs/heads/release/production' && {allowed}"
    )


def test_deploy_classifier_has_only_a_local_step_and_no_permissions():
    job = _deploy_workflow()["jobs"]["classify-deploy-request"]
    assert "environment" not in job
    assert "env" not in job
    assert job["permissions"] == {}
    assert job["outputs"] == {"job": "${{ steps.route.outputs.job }}"}
    step, = job["steps"]
    assert "uses" not in step
    assert step["id"] == "route"
    assert step["shell"] == "bash"
    assert step["env"] == {"TARGET": "${{ inputs.target }}"}
    assert "${{" not in step["run"]


@pytest.mark.parametrize("event,ref,target,expected", [
    ("push", "refs/heads/main", "", "gate-d-app-development"),
    ("workflow_dispatch", "refs/heads/main", "gate-d-app-development", "gate-d-app-development"),
    ("workflow_dispatch", "refs/heads/release/production", "production", "production"),
    ("push", "refs/heads/Main", "", ""),
    ("workflow_dispatch", "refs/heads/maIN", "gate-d-app-development", ""),
    ("workflow_dispatch", "refs/heads/release/Production", "production", ""),
    ("workflow_dispatch", "refs/heads/RELEASE/production", "production", ""),
    ("workflow_dispatch", "refs/heads/main", "Gate-D-App-Development", ""),
    ("workflow_dispatch", "refs/heads/release/production", "Production", ""),
    ("workflow_dispatch", "refs/tags/main", "gate-d-app-development", ""),
    ("workflow_dispatch", "refs/tags/release/production", "production", ""),
    ("workflow_dispatch", "refs/heads/main", "production", ""),
    ("push", "refs/heads/release/production", "", ""),
])
def test_deploy_classifier_is_case_sensitive(tmp_path, event, ref, target, expected):
    step, = _deploy_workflow()["jobs"]["classify-deploy-request"]["steps"]
    output = tmp_path / "output"
    subprocess.run(["/bin/bash", "--noprofile", "--norc", "-c", step["run"]], check=True,
                   env={"GITHUB_REF": ref, "GITHUB_EVENT_NAME": event, "TARGET": target,
                        "GITHUB_OUTPUT": str(output), "PATH": ""})
    assert output.read_text().splitlines() == [f"job={expected}"]


def _block(job, start, end):
    return job[job.index(start):job.index(end, job.index(start))]


def test_both_jobs_look_up_a_queued_deploy_the_same_way_and_never_post_twice():
    gate_d, production = _jobs()
    start, end = 'deploy_id="$(jq -r', 'echo "deploy_id=${deploy_id}"'
    assert _block(gate_d, start, end) == _block(production, start, end)
    lookup = _block(production, start, end)
    assert "python3 backend/scripts/render_deploy.py select-deploy" in lookup
    assert "--request POST" not in lookup                     # the lookup never re-sends the deploy
    assert '--url "https://api.render.com/v1/services/${RENDER_SERVICE_ID}/deploys?limit=20"' in lookup
    for job in (gate_d, production):
        assert job.count("--request POST") == 1
        assert job.index('deploy_started_at="$(date -u') < job.index("--request POST")


def test_both_health_gates_check_the_release_commit_before_passing():
    for job in _jobs():
        ok = job[job.index('if [ "${last_code}" = "200" ]; then'):]
        ok = ok[:ok.index("\n              fi\n")]                 # the 200 block's own closing line
        gate = 'if python3 backend/scripts/render_deploy.py check-commit <<<"${last_body}"; then'
        assert gate in ok and ok.index(gate) < ok.index("exit 0")
        # A post-trigger 200 on another commit is "not ours yet": keep polling, never pass or fail here.
        mismatch = ok[ok.index("exit 0"):]
        assert "continue" in mismatch and "exit" not in mismatch.replace("exit 0", "", 1)


def test_a_failed_lookup_request_does_not_abort_the_step():
    for job in _jobs():
        lookup = job[job.index('listed="$('):job.index("select-deploy")]
        assert ')" || { echo "Deploy lookup ${attempt} failed; retrying." >&2; listed=""; }' in lookup


def test_the_helper_makes_no_network_calls():
    source = (ROOT / "backend/scripts/render_deploy.py").read_text(encoding="utf-8")
    assert not re.search(r"\b(urllib|http\.client|requests|socket|subprocess)\b", source.split('"""', 2)[2])


# ── check-frontend (FF-44-R001, 31 Oct 2026) ─────────────────────────────

@pytest.mark.parametrize("version,code", [
    ({"commit": SHA, "ref": "release/production", "vercel_env": "production"}, 0),
    ({"commit": SHA.upper(), "ref": "release/production"}, 0),
    ({"commit": SHA, "ref": None}, 0),                                 # ref not published: the commit decides
    ({"commit": "b" * 40, "ref": "release/production"}, rd.NOT_YET),     # Vercel still building
    ({"commit": None, "ref": None}, rd.NOT_YET),
    (None, rd.NOT_YET),                                                  # index.html for a missing file
    ([], rd.NOT_YET),
    ({"commit": SHA, "ref": "main"}, rd.WRONG_BRANCH),                   # the 30-31 Oct shape
    ({"commit": "b" * 40, "ref": "claude/some-branch"}, rd.WRONG_BRANCH),
])
def test_check_frontend(version, code):
    assert rd.check_frontend(version, SHA)[0] == code


def test_check_frontend_cli_exit_codes(capsys):
    env = {"GITHUB_SHA": SHA}
    assert rd.main(["check-frontend"], env=env, stdin=io.StringIO('{"commit": "%s", "ref": "release/production"}' % SHA)) == 0
    assert rd.main(["check-frontend"], env=env, stdin=io.StringIO("<!doctype html>")) == rd.NOT_YET
    assert rd.main(["check-frontend"], env=env, stdin=io.StringIO('{"commit": "%s", "ref": "main"}' % SHA)) == rd.WRONG_BRANCH
    assert "came from main" in capsys.readouterr().err


def test_production_waits_for_www_and_staging_does_not():
    gate_d, production = _jobs()
    step = production[production.index("- name: Verify www serves this release"):]
    assert "python3 backend/scripts/render_deploy.py check-frontend" in step
    assert '0) exit 0 ;;' in step                                    # a match passes
    assert '3) wrong_branch=$((wrong_branch + 1)) ;;' in step and '-ge 8 ]' in step   # wrong branch: 8 in a row fails
    assert rd.WRONG_BRANCH == 3                                      # never Python's own exit 2
    assert "--max-time 10" in step
    assert production.index("- name: Verify production health") < production.index("- name: Verify www serves this release")
    assert "FRONTEND_URL: ${{ vars.PRODUCTION_FRONTEND_URL || 'https://www.equine-sync.com' }}" in production
    assert "check-frontend" not in gate_d
    assert "timeout-minutes: 35" in production
