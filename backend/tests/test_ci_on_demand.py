"""Draft and on-demand checks (backend/scripts/ci_on_demand.py and .github/workflows/on-demand-checks.yml).

The planner decides what a run does from the event and the inputs, refuses a
file name it cannot hold to the commit under test, and splits the files across
runners with the CI shard planner. The workflow runs those files as a CI shard
runs its own, uses no secrets, and puts no input into a command. The last
tests keep its settings in step with ci.yml's.
"""
import importlib.util
import io
import json
import re
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/on-demand-checks.yml"
CI = ROOT / ".github/workflows/ci.yml"


def _load(name, path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cs = _load("ci_shards", "backend/scripts/ci_shards.py")
od = _load("ci_on_demand", "backend/scripts/ci_on_demand.py")


def _tree(tmp_path, files):
    """A small repository: {path: text}."""
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path


SMALL = {
    "backend/tests/test_walker.py": "def test_a():\n    list(ROOT.rglob('*.py'))\n",
    "backend/tests/test_reader.py": "def test_a():\n    (ROOT / 'frontend/src/App.js').read_text()\n",
    "backend/tests/test_plain.py": "def test_a():\n    assert 1\n",
    "backend/tests/test_permission_matrix_records.py": "def test_a():\n    assert 1\n",
    "frontend/src/pages/Today.test.jsx": "test('a', () => {})\n",
    ".github/workflows/ci.yml": "run: split --shards 3 --index 1\nrun: merge --shards 3\n",
}


# ── what a run does ──────────────────────────────────────────────────────

def test_a_push_to_a_draft_gets_the_scans_whatever_the_inputs_say(tmp_path):
    root = _tree(tmp_path, SMALL)
    plan = od.make_plan("pull_request", backend="full", backend_text="backend/tests/test_plain.py",
                        frontend="all", changed=["backend/core/a.py"], root=root, durations={})
    assert (plan["backend"], plan["frontend"]) == ("scans", "none")
    assert plan["backend_files"] == "" and plan["frontend_files"] == ""
    assert plan["frontend_changed"] == "false"
    assert [row["kind"] for row in plan["backend_matrix"]["include"]] == ["scans"]


def test_frontend_readers_are_left_out_only_when_every_changed_file_is_under_backend(tmp_path):
    root = _tree(tmp_path, SMALL)
    walker, also, reader = ("backend/tests/test_walker.py", "backend/tests/test_permission_matrix_records.py",
                            "backend/tests/test_reader.py")
    assert set(od.scan_files(root, frontend_changed=False)) == {walker, also}
    assert set(od.scan_files(root, frontend_changed=True)) == {walker, also, reader}

    def planned(changed):
        return od.make_plan("pull_request", changed=changed, root=root, durations={})

    def scanned(changed):
        return {name for part in od.split("scans", (), planned(changed)["frontend_changed"] == "true", root, {})
                for name in part}

    for inside in (["backend/core/a.py"], ["backend/core/a.py", "backend/tests/test_plain.py"]):
        assert planned(inside)["frontend_changed"] == "false", inside
        assert scanned(inside) == {walker, also}, inside
        assert any("under backend/" in line for line in planned(inside)["summary"]), inside
    # The same files also read docs, scripts and workflows, so one path outside backend/ brings them all in.
    for outside in (["frontend/src/App.js"], ["docs/guide.md"], ["backend/core/a.py", "docs/guide.md"],
                    [".github/workflows/ci.yml"], ["scripts/tool.py"], ["CLAUDE.md"], ["backend"],
                    ["backend-notes/a.md"], ["docs/backend/a.md"]):
        assert planned(outside)["frontend_changed"] == "true", outside
        assert scanned(outside) == {walker, also, reader}, outside
        assert len(planned(outside)["summary"]) == 1, outside
    # Without the list of changed files nothing is left out.
    assert planned(None)["frontend_changed"] == "true"
    # An empty list is a merge commit that changes nothing, so there is nothing outside backend/.
    assert planned([])["frontend_changed"] == "false"


def test_a_request_must_ask_for_something_it_knows(tmp_path):
    root = _tree(tmp_path, SMALL)
    for backend, frontend in (("", ""), ("none", "none"), ("everything", "none"), ("none", "some")):
        with pytest.raises(od.Refused):
            od.make_plan("workflow_dispatch", backend=backend, frontend=frontend, root=root, durations={})


def test_named_backend_files_are_held_to_the_commit(tmp_path):
    root = _tree(tmp_path, SMALL)
    good = "backend/tests/test_plain.py  backend/tests/test_walker.py backend/tests/test_plain.py"
    assert od.backend_files(good, root) == ["backend/tests/test_plain.py", "backend/tests/test_walker.py"]
    for bad in ("", "backend/tests/test_missing.py", "backend/tests/../tests/test_plain.py",
                "backend/core/db.py", "/etc/passwd", "backend/tests/test_plain.py;id",
                "backend/tests/test_plain.py::test_a", "-k", "backend/tests/$(id).py",
                "backend/tests/conftest.py", "tests/test_plain.py"):
        with pytest.raises(od.Refused):
            od.backend_files(bad, root)
    with pytest.raises(od.Refused):
        od.backend_files(" ".join(f"backend/tests/test_{n}.py" for n in range(od.MAX_FILES + 1)), root)


def test_named_component_files_are_held_to_the_commit(tmp_path):
    root = _tree(tmp_path, SMALL)
    assert od.frontend_files("frontend/src/pages/Today.test.jsx", root) == ["src/pages/Today.test.jsx"]
    for bad in ("", "frontend/src/pages/Missing.test.jsx", "frontend/src/../src/pages/Today.test.jsx",
                "frontend/src/pages/Today.jsx", "frontend/package.json", "frontend/src/-x.test.js",
                "frontend/src/pages/Today.test.jsx;id", "src/pages/Today.test.jsx", "--coverage"):
        with pytest.raises(od.Refused):
            od.frontend_files(bad, root)


def test_a_backend_name_is_a_test_file_under_backend_tests_and_nothing_else():
    for name in ("backend/tests/test_a.py", "backend/tests/test_ci_on_demand.py",
                 "backend/tests/some-folder/deeper_1/test_a_2.py"):
        assert od._BACKEND_FILE.fullmatch(name), name
    for name in ("backend/tests/conftest.py", "backend/tests/helpers.py", "backend/tests/sub/notatest.py",
                 "backend/tests/../scripts/test_a.py", "backend/tests/./test_a.py", "backend/tests//test_a.py",
                 "backend/tests/test_a.py::test_one", "backend/tests/test_a.pyc", "backend/tests/test-a.py",
                 "backend/tests/test_a.py;", "backend/tests/test_$(id).py", "backend/tests/-k/test_a.py/",
                 "/backend/tests/test_a.py", "x/backend/tests/test_a.py", "backend/scripts/test_a.py",
                 "backend/tests/test_.py", "backend/tests/test_a.py\n", "--collect-only"):
        assert not od._BACKEND_FILE.fullmatch(name), name


def test_a_component_name_is_a_test_file_under_frontend_src_and_nothing_else():
    for name in ("frontend/src/App.test.js", "frontend/src/pages/Today.test.jsx",
                 "frontend/src/components/today/TaskCard.corrections.test.jsx"):
        assert od._FRONTEND_FILE.fullmatch(name), name
    for name in ("frontend/src/pages/Today.jsx", "frontend/src/../package.test.js", "frontend/src/.hidden/a.test.js",
                 "frontend/src/pages/-u.test.js", "frontend/src/pages/a.test.ts", "frontend/src/a.test.js;",
                 "frontend/src/pages/a b.test.js", "frontend/a.test.js", "/frontend/src/a.test.js",
                 "frontend/src//a.test.js", "frontend/src/a.test.jsx.snap", "--watchAll"):
        assert not od._FRONTEND_FILE.fullmatch(name), name


def test_an_output_value_with_a_line_break_is_refused(tmp_path):
    # GITHUB_OUTPUT is one `key=value` a line: a value holding a line break would write a second output.
    out = tmp_path / "out.txt"
    od._write_outputs(out, {"backend": "scans", "backend_matrix": {"include": [{"part": 1}]}})
    assert out.read_text(encoding="utf-8") == 'backend=scans\nbackend_matrix={"include":[{"part":1}]}\n'
    for bad in ("a\nfrontend=all", "a\rfrontend=all", "a\r\nfrontend=all"):
        target = tmp_path / "refused.txt"
        with pytest.raises(od.Refused):
            od._write_outputs(target, {"backend_files": bad})
        assert "frontend=all" not in (target.read_text(encoding="utf-8") if target.exists() else "")


def test_every_test_file_in_the_repository_can_be_named():
    backend = cs.test_files(ROOT)
    assert backend and all(od._BACKEND_FILE.fullmatch(name) for name in backend)
    components = [str(p.relative_to(ROOT)) for p in (ROOT / "frontend/src").rglob("*")
                  if p.name.endswith((".test.js", ".test.jsx"))]
    assert components and [name for name in components if not od._FRONTEND_FILE.fullmatch(name)] == []


def test_a_hand_started_run_plans_what_was_asked(tmp_path):
    root = _tree(tmp_path, SMALL)
    plan = od.make_plan("workflow_dispatch", backend="files", backend_text="backend/tests/test_plain.py",
                        frontend="files", frontend_text="frontend/src/pages/Today.test.jsx", root=root, durations={})
    assert plan["backend_files"] == "backend/tests/test_plain.py"
    assert plan["frontend_files"] == "src/pages/Today.test.jsx"
    assert plan["backend_matrix"] == {"include": [{"kind": "files", "part": 1, "parts": 1, "name": "named files"}]}
    only_frontend = od.make_plan("workflow_dispatch", frontend="all", root=root, durations={})
    assert only_frontend["backend"] == "none" and only_frontend["backend_matrix"] == {"include": []}


# ── the split ────────────────────────────────────────────────────────────

def test_the_scans_that_first_failed_in_a_ready_run_are_scans():
    scans = od.scan_files(ROOT, frontend_changed=False)
    for name in ("test_care_staff_notes.py", "test_care_instruction_reviews.py", "test_horse_photo.py",
                 "test_c81_merge_registry.py", "test_ci_marker_classification.py",
                 "test_app_client_mongo_gate_guard.py", "test_platform_authority_h1.py", "test_ci_shards.py",
                 "test_ci_on_demand.py"):
        assert f"backend/tests/{name}" in scans, name
    assert set(od.ALSO) <= set(cs.test_files(ROOT))          # a renamed file must not drop out unseen
    assert len(scans) < len(od.scan_files(ROOT, frontend_changed=True)) < len(cs.test_files(ROOT)) / 2


def test_every_file_lands_on_exactly_one_runner_and_the_split_is_stable():
    for frontend_changed in (False, True):
        parts = od.split("scans", frontend_changed=frontend_changed)
        assert 1 <= len(parts) <= od.MAX_PARTS and all(parts)
        assert sorted(name for part in parts for name in part) == sorted(od.scan_files(ROOT, frontend_changed))
        assert parts == od.split("scans", frontend_changed=frontend_changed)
    durations = cs.load_durations()
    for part in od.split("scans", frontend_changed=True):
        assert cs.shard_weight(part, durations) < 20 * 60     # far inside the job's 40 minutes


def test_runners_follow_the_measured_time(tmp_path):
    names = [f"backend/tests/test_{n}.py" for n in "abcdefgh"]
    root = _tree(tmp_path, {**SMALL, **{name: "" for name in names}})
    quick = od.split("files", names, root=root, durations={name: 1.0 for name in names})
    slow = od.split("files", names, root=root, durations={name: od.TARGET_SECONDS for name in names})
    assert len(quick) == 1 and len(slow) == od.MAX_PARTS
    assert len(od.split("files", names[:2], root=root, durations={name: 9e9 for name in names})) == 2


def test_full_is_the_ci_split():
    assert od.full_shards(ROOT) == len(yaml.safe_load(CI.read_text(encoding="utf-8"))
                                       ["jobs"]["backend-shards"]["strategy"]["matrix"]["shard"])
    assert od.split("full") == cs.plan(cs.test_files(ROOT), cs.load_durations(), od.full_shards(ROOT))
    rows = od.matrix("full", 8)["include"]
    assert [row["name"] for row in rows][:2] == ["shard 1 of 8", "shard 2 of 8"] and len(rows) == 8


def test_the_files_command_gives_a_runner_its_list(tmp_path):
    root = _tree(tmp_path, {**SMALL, "backend/tests/ci_shard_durations.json": "{}"})
    out, github = tmp_path / "run-files.txt", tmp_path / "github-output.txt"
    env = {"ON_DEMAND_BACKEND_FILES": "backend/tests/test_plain.py backend/tests/test_walker.py"}
    with redirect_stderr(io.StringIO()):
        assert od.main(["files", "--kind", "files", "--part", "1", "--parts", "1", "--out", str(out),
                        "--github-output", str(github)], env=env, root=root) == 0
        assert out.read_text() == "backend/tests/test_plain.py\nbackend/tests/test_walker.py\n"
        assert github.read_text() == "needs_frontend_build=false\nfile_count=2\n"
        # A runner asked for a part the commit does not plan stops; it does not run another part's files.
        assert od.main(["files", "--kind", "files", "--part", "2", "--parts", "2"], env=env, root=root) == 2
        assert od.main(["files", "--kind", "files", "--part", "1", "--parts", "1"],
                       env={"ON_DEMAND_BACKEND_FILES": "backend/tests/test_plain.py;id"}, root=root) == 2


def test_the_plan_command_writes_one_line_outputs(tmp_path):
    root = _tree(tmp_path, {**SMALL, "backend/tests/ci_shard_durations.json": "{}"})
    github, changed = tmp_path / "github-output.txt", tmp_path / "changed.txt"
    changed.write_text("backend/core/a.py\n")
    shown = io.StringIO()
    with redirect_stdout(shown), redirect_stderr(io.StringIO()):
        assert od.main(["plan", "--changed-files", str(changed), "--github-output", str(github)],
                       env={"ON_DEMAND_EVENT": "pull_request"}, root=root) == 0
        assert od.main(["plan"], env={"ON_DEMAND_EVENT": "workflow_dispatch"}, root=root) == 2
    outputs = dict(line.split("=", 1) for line in github.read_text().splitlines())
    assert set(outputs) == {"backend", "backend_matrix", "backend_files", "frontend", "frontend_files",
                            "frontend_changed"}
    assert outputs["backend"] == "scans" and outputs["frontend_changed"] == "false"
    assert json.loads(outputs["backend_matrix"])["include"][0]["name"] == "source scans"
    assert "2 files on 1 runner" in shown.getvalue()


# ── the workflow ─────────────────────────────────────────────────────────

def _workflow():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _triggers(workflow):
    return workflow.get("on", workflow.get(True))            # YAML 1.1 reads the key `on` as true


def _steps(workflow):
    return [(name, step) for name, job in workflow["jobs"].items() for step in job["steps"]]


def test_it_starts_on_a_draft_push_or_by_hand_and_only_drafts_get_scans():
    workflow = _workflow()
    triggers = _triggers(workflow)
    assert set(triggers) == {"pull_request", "workflow_dispatch"}
    # ready_for_review: that run's jobs are all skipped, and it cancels the scans of the same pull request.
    assert set(triggers["pull_request"]["types"]) == {"opened", "synchronize", "reopened", "ready_for_review"}
    assert workflow["concurrency"]["cancel-in-progress"] is True
    group = workflow["concurrency"]["group"]
    assert "${{ github.event_name }}-${{ github.ref }}" in group and "pull_request.draft" not in group
    assert set(triggers["workflow_dispatch"]["inputs"]) == {"backend", "backend_files", "frontend", "frontend_files"}
    assert tuple(triggers["workflow_dispatch"]["inputs"]["backend"]["options"]) == od.BACKEND_KINDS
    assert tuple(triggers["workflow_dispatch"]["inputs"]["frontend"]["options"]) == od.FRONTEND_KINDS
    jobs = workflow["jobs"]
    assert jobs["plan"]["if"] == "github.event_name != 'pull_request' || github.event.pull_request.draft == true"
    assert jobs["backend"]["needs"] == "plan" and jobs["frontend"]["needs"] == "plan"
    assert jobs["backend"]["strategy"]["matrix"] == "${{ fromJSON(needs.plan.outputs.backend_matrix) }}"
    assert jobs["backend"]["strategy"]["fail-fast"] is False


def test_it_reads_the_repository_only_and_no_input_reaches_a_command():
    workflow, text = _workflow(), WORKFLOW.read_text(encoding="utf-8")
    assert workflow["permissions"] == {"contents": "read"}
    assert all("permissions" not in job for job in workflow["jobs"].values())
    assert not re.search(r"secrets\.\w|secrets\[", text) and "pull_request_target" not in text
    for job, step in _steps(workflow):
        # Inputs and plan outputs reach a script through `env`, never by being written into it.
        assert "${{" not in step.get("run", ""), (job, step.get("name"))
        if step.get("uses", "").startswith("actions/checkout"):
            assert step["with"]["persist-credentials"] is False
    uses = {step["uses"] for _job, step in _steps(workflow) if "uses" in step}
    assert uses == {"actions/checkout@v7", "actions/setup-python@v7", "actions/setup-node@v7",
                    "actions/upload-artifact@v7"}


def test_the_changed_files_list_names_both_ends_of_a_move():
    # With rename detection `git diff --name-only` prints only where a moved file went, so a file moved from
    # frontend/ into backend/ would read as a change wholly under backend/.
    plan = next(step for _job, step in _steps(_workflow()) if step.get("id") == "plan")
    diffs = [line.strip() for line in plan["run"].splitlines() if "git diff" in line]
    assert len(diffs) == 1 and diffs[0].startswith("git diff --name-only --no-renames HEAD^1 HEAD >")


def test_a_run_tests_only_the_ref_it_is_started_on():
    # A run started on main that checked out a named ref would execute that ref's code in main's scope, where
    # it could write a cache entry a later run on main restores. So no checkout names a ref, and no input can.
    workflow, text = _workflow(), WORKFLOW.read_text(encoding="utf-8")
    checkouts = [step for _job, step in _steps(workflow) if step.get("uses", "").startswith("actions/checkout")]
    assert len(checkouts) == 3 and all("ref" not in step["with"] for step in checkouts)
    assert "inputs.ref" not in text and "github.head_ref" not in text and "pull_request.head" not in text


def test_its_job_names_are_not_the_required_checks():
    ci_names = {job["name"] for job in yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"].values()}
    names = {job["name"] for job in _workflow()["jobs"].values()}
    assert names == {"What runs", "Backend ${{ matrix.name }}", "Component tests on request"}
    required = {"Backend known-failure non-regression gate", "Backend suite is collectable", "Frontend build"}
    assert required <= ci_names and not names & required
    assert not names & ci_names                              # nor any other row CI shows on a pull request


def test_the_backend_job_is_a_ci_shard_for_other_files():
    workflow, ci = _workflow(), yaml.safe_load(CI.read_text(encoding="utf-8"))
    assert workflow["env"] == ci["env"]
    job, shard = workflow["jobs"]["backend"], ci["jobs"]["backend-shards"]
    assert job["env"] == shard["env"] and job["timeout-minutes"] == shard["timeout-minutes"]
    assert job["runs-on"] == shard["runs-on"]

    def run(steps, name):
        return next(step["run"] for step in steps if step.get("name") == name)

    for name in ("Start isolated MongoDB replica set", "Install backend dependencies",
                 "Build the frontend for the RF16 build rows", "Verify MongoDB primary and a committed transaction"):
        assert run(job["steps"], name) == run(shard["steps"], name), name
    tests = run(job["steps"], "Run these test files")
    assert 'python -m pytest "${files[@]}"' in tests and '-m "not live"' in tests
    assert 'exit "$pytest_exit"' in tests                    # no gate behind it: pytest decides the job
    order = [step.get("name") for step in job["steps"]]
    assert order.index("Start isolated MongoDB replica set") < order.index(
        "Verify MongoDB primary and a committed transaction") < order.index("Run these test files")


def test_the_frontend_job_runs_the_component_tests_as_ci_does():
    workflow, ci = _workflow(), yaml.safe_load(CI.read_text(encoding="utf-8"))
    job, tests = workflow["jobs"]["frontend"], ci["jobs"]["frontend-tests"]
    assert job["defaults"] == tests["defaults"]
    install = next(step["run"] for step in job["steps"] if step.get("name") == "Install dependencies")
    assert install == next(step["run"] for step in tests["steps"] if step.get("name") == "Install dependencies")
    run = next(step["run"] for step in job["steps"] if step.get("name") == "Run component tests")
    ci_run = next(step["run"] for step in tests["steps"] if step.get("name") == "Run component tests")
    assert ci_run in run and '--runTestsByPath "${files[@]}"' in run
