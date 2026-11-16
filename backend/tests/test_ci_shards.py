"""The sharded backend gate (backend/scripts/ci_shards.py and .github/workflows/ci.yml).

Every test file runs in exactly one shard, the split is deterministic and
balanced, and the merged reports are what the unchanged known-failure gate
(backend/tests/ci_known_failure_gate.py) accepts: these tests feed the merge
output to the real gate module.
"""
import importlib.util
import json
import re
import statistics
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module          # dataclasses look their module up while the class is built
    spec.loader.exec_module(module)
    return module


cs = _load("ci_shards", "backend/scripts/ci_shards.py")
gate = _load("ci_known_failure_gate", "backend/tests/ci_known_failure_gate.py")


# The workflow runs this many shards (.github/workflows/ci.yml); a test below keeps the two in step.
SHARDS = 6


# ── the split ────────────────────────────────────────────────────────────

def test_every_test_file_lands_in_exactly_one_shard():
    files = cs.test_files()
    bins = cs.plan(files, cs.load_durations(), SHARDS)
    flat = [f for b in bins for f in b]
    assert len(flat) == len(set(flat)) == len(files)
    assert set(flat) == set(files)


def test_the_split_is_deterministic():
    files, durations = cs.test_files(), cs.load_durations()
    assert cs.plan(files, durations, SHARDS) == cs.plan(list(reversed(files)), dict(reversed(list(durations.items()))), SHARDS)


def test_the_split_is_balanced_by_measured_time():
    files, durations = cs.test_files(), cs.load_durations()
    loads = [cs.shard_weight(b, durations) for b in cs.plan(files, durations, SHARDS)]
    assert max(loads) - min(loads) <= 0.05 * max(loads), loads


def test_longest_first_assignment_on_a_small_case():
    # Names deliberately out of weight order, so only a heaviest-first sort gets this.
    durations = {"a.py": 2, "b.py": 10, "c.py": 3, "d.py": 7, "e.py": 6}
    # b(10) | d(7); e(6) -> lighter (13); c(3) -> b's bin (13); a(2) -> tie, lowest index (15).
    assert cs.plan(sorted(durations), durations, 2) == [["a.py", "b.py", "c.py"], ["d.py", "e.py"]]


def test_an_unmeasured_file_weighs_the_median():
    durations = {"a.py": 1.0, "b.py": 2.0, "c.py": 30.0}
    assert cs.shard_weight(["new.py"], durations) == 2.0


def test_frontend_build_files_share_one_shard_and_only_that_one_builds():
    bins = cs.plan(cs.test_files(), cs.load_durations(), SHARDS)
    holders = [i for i, b in enumerate(bins) if any(f in cs.FRONTEND_BUILD_FILES for f in b)]
    assert len(holders) == 1
    assert set(cs.FRONTEND_BUILD_FILES) <= set(bins[holders[0]])


def test_every_test_that_reads_the_frontend_build_is_pinned():
    # A new test that grades frontend/build must join the shard that builds it.
    importer = re.compile(r"^\s*(?:from|import)\s+core\.rf16_pwa_native_app_store_readiness\b", re.M)
    readers = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "backend/tests").glob("test_*.py")
                     if importer.search(p.read_text(encoding="utf-8")))
    assert readers == sorted(cs.FRONTEND_BUILD_FILES)


def test_durations_name_only_test_files():
    durations = cs.load_durations()
    assert durations and all(re.fullmatch(r"backend/tests/test_\w+\.py", k) for k in durations)
    assert all(v >= 0 for v in durations.values())


def test_merge_keeps_one_exit_code_when_every_shard_agrees(tmp_path):
    _two_shards(tmp_path)
    (tmp_path / "shard-1" / cs.SHARD_EXIT).write_text("0\n")
    assert cs.merge(2, tmp_path, FILES)[2] == "0"


def test_split_refuses_an_empty_shard(monkeypatch, tmp_path):
    monkeypatch.setattr(cs, "test_files", lambda: ["test_only.py"])
    with pytest.raises(SystemExit, match="has no test files"):
        cs.main(["split", "--shards", "2", "--index", "2", "--out", str(tmp_path / "f.txt")])


def test_split_command_writes_the_files_and_the_build_flag(tmp_path):
    out, flags = tmp_path / "files.txt", tmp_path / "github-output"
    holder = next(i for i, b in enumerate(cs.plan(cs.test_files(), cs.load_durations(), SHARDS), 1)
                  if cs.FRONTEND_BUILD_FILES[0] in b)
    assert cs.main(["split", "--shards", str(SHARDS), "--index", str(holder), "--out", str(out),
                    "--github-output", str(flags)]) == 0
    assert cs.FRONTEND_BUILD_FILES[0] in out.read_text().splitlines()
    assert "needs_frontend_build=true" in flags.read_text()
    other = 1 if holder != 1 else 2
    cs.main(["split", "--shards", str(SHARDS), "--index", str(other), "--out", str(out), "--github-output", str(flags)])
    assert flags.read_text().splitlines()[-2] == "needs_frontend_build=false"
    with pytest.raises(SystemExit):
        cs.main(["split", "--shards", str(SHARDS), "--index", str(SHARDS + 1)])


# ── the merge, checked by the real gate ──────────────────────────────────

FILES = ["backend/tests/test_alpha.py", "backend/tests/test_beta.py", "backend/tests/test_gamma.py"]


def _case(module, name, outcome=None):
    case = ET.Element("testcase", {"classname": f"backend.tests.{module}", "name": name, "time": "0.5"})
    if outcome:
        ET.SubElement(case, outcome, {"message": "x"})
    return case


def _write_shard(root, index, files, cases, summary, exit_code="0", subtests=0):
    folder = root / f"shard-{index}"
    folder.mkdir(parents=True)
    suite = ET.Element("testsuite", {"name": "pytest", "time": "12.5",
                                     "tests": str(len(cases) + subtests),
                                     "failures": str(sum(1 for c in cases if c.find("failure") is not None)),
                                     "errors": str(sum(1 for c in cases if c.find("error") is not None)),
                                     "skipped": str(sum(1 for c in cases if c.find("skipped") is not None))})
    suite.extend(cases)
    wrapper = ET.Element("testsuites")
    wrapper.append(suite)
    ET.ElementTree(wrapper).write(folder / cs.SHARD_JUNIT)
    (folder / cs.SHARD_FILES).write_text("\n".join(files) + "\n")
    (folder / cs.SHARD_OUTPUT).write_text(f"FAILED something\n{summary}\n")
    (folder / cs.SHARD_EXIT).write_text(exit_code + "\n")


def _two_shards(tmp_path):
    _write_shard(tmp_path, 1, FILES[:2],
                 [_case("test_alpha", "test_a"), _case("test_beta", "test_b", "failure")],
                 "1 failed, 1 passed, 2 deselected, 3 warnings, 4 subtests passed in 10.00s", "1", subtests=4)
    _write_shard(tmp_path, 2, FILES[2:], [_case("test_gamma", "test_c")],
                 "========== 1 passed, 1 deselected in 5.50s (0:00:05) ==========")


def test_merge_sums_the_shards(tmp_path):
    _two_shards(tmp_path)
    junit, output, exit_code = cs.merge(2, tmp_path, FILES)
    assert exit_code == "shard1=1 shard2=0"
    counts, seconds = cs.parse_summary(output)
    assert counts == {"failed": 1, "passed": 2, "deselected": 3, "warnings": 3, "subtests passed": 4}
    assert seconds == 15.5
    suite = junit.find("testsuite")
    assert [suite.get(k) for k in ("tests", "failures", "errors", "skipped")] == ["7", "1", "0", "0"]
    assert len(suite.findall("testcase")) == 3


def test_the_real_gate_reads_the_merged_reports(tmp_path):
    _two_shards(tmp_path)
    junit, output, _ = cs.merge(2, tmp_path, FILES)
    ET.ElementTree(junit).write(tmp_path / "junit.xml")
    (tmp_path / "out.txt").write_text(output)
    parsed = gate.parse_junit(tmp_path / "junit.xml")
    summary = gate.parse_pytest_summary(tmp_path / "out.txt")
    assert (parsed.total, parsed.failed, parsed.suite_total) == (3, 1, 7)
    assert (summary.passed, summary.failed, summary.deselected, summary.passing_subtests) == (2, 1, 3, 4)
    assert parsed.failed_nodes == {"backend/tests/test_beta.py::test_b"}
    assert parsed.suite_total == parsed.total + summary.passing_subtests     # the gate's aggregate rule


def _gate_on_merged_shards(tmp_path, known_failures, drop_case=False):
    """Run the real gate's main() on merged shard reports and matching collect logs."""
    _two_shards(tmp_path)
    junit, output, exit_code = cs.merge(2, tmp_path, FILES)
    if drop_case:   # a shard lost a test: the gate's inventory check must catch it
        suite = junit.find("testsuite")
        suite.remove(suite.findall("testcase")[0])
    ET.ElementTree(junit).write(tmp_path / "junit.xml")
    (tmp_path / "out.txt").write_text(output)
    (tmp_path / "exit.txt").write_text(exit_code)
    nodes = ["backend/tests/test_alpha.py::test_a", "backend/tests/test_beta.py::test_b",
             "backend/tests/test_gamma.py::test_c"]
    live = ["backend/tests/test_alpha.py::test_live1", "backend/tests/test_alpha.py::test_live2",
            "backend/tests/test_gamma.py::test_live3"]
    (tmp_path / "collect.log").write_text("\n".join(nodes + live) + "\n\n6 tests collected in 1.00s\n")
    (tmp_path / "live.txt").write_text("\n".join(live) + "\n\n3/6 tests collected (3 deselected) in 1.00s\n")
    (tmp_path / "notlive.txt").write_text("\n".join(nodes) + "\n\n3/6 tests collected (3 deselected) in 1.00s\n")
    baseline = json.loads((ROOT / "backend/tests/ci_known_failure_baseline.json").read_text())
    baseline["counts"] = {"total_collected": 6, "selected_non_live": 3, "live_deselected": 3,
                          "passed": 3 - len(known_failures), "failed": len(known_failures), "errors": 0,
                          "skipped": 0}
    baseline["known_failure_or_error_nodes"] = [{"nodeid": n, "outcome": "failure"} for n in known_failures]
    (tmp_path / "baseline.json").write_text(json.dumps(baseline))
    code = gate.main([
        "--baseline", str(tmp_path / "baseline.json"), "--junit", str(tmp_path / "junit.xml"),
        "--collect-log", str(tmp_path / "collect.log"), "--live-collect-log", str(tmp_path / "live.txt"),
        "--not-live-collect-log", str(tmp_path / "notlive.txt"), "--pytest-output", str(tmp_path / "out.txt"),
        "--pytest-exit-code-file", str(tmp_path / "exit.txt"), "--summary-output", str(tmp_path / "s.md")])
    return code, (tmp_path / "s.md").read_text()


def test_the_unchanged_gate_passes_merged_shards_when_the_failure_is_known(tmp_path):
    code, summary = _gate_on_merged_shards(tmp_path, ["backend/tests/test_beta.py::test_b"])
    assert code == 0 and "**Non-regression gate:** PASS" in summary


def test_the_unchanged_gate_fails_merged_shards_only_for_the_new_failure(tmp_path):
    code, summary = _gate_on_merged_shards(tmp_path, [])
    assert code != 0 and "**Non-regression gate:** FAIL" in summary
    assert "new failing node IDs appeared: 1" in summary
    assert "does not match" not in summary and "decreased" not in summary   # inventory and counts reconcile


def test_the_unchanged_gate_catches_a_test_lost_by_the_shards(tmp_path):
    code, summary = _gate_on_merged_shards(tmp_path, ["backend/tests/test_beta.py::test_b"], drop_case=True)
    assert code != 0 and "does not match non-live collection" in summary


def test_merge_refuses_a_missing_shard(tmp_path):
    _two_shards(tmp_path)
    with pytest.raises(ValueError, match="shard 3 is missing"):
        cs.merge(3, tmp_path, FILES)


def test_merge_refuses_a_file_in_two_shards(tmp_path):
    _write_shard(tmp_path, 1, FILES[:2], [_case("test_alpha", "test_a")], "1 passed in 1.00s")
    _write_shard(tmp_path, 2, FILES[1:], [_case("test_gamma", "test_c")], "1 passed in 1.00s")
    with pytest.raises(ValueError, match="ran in shard 1 and shard 2"):
        cs.merge(2, tmp_path, FILES)


def test_merge_refuses_a_file_in_no_shard(tmp_path):
    _write_shard(tmp_path, 1, FILES[:1], [_case("test_alpha", "test_a")], "1 passed in 1.00s")
    _write_shard(tmp_path, 2, FILES[2:], [_case("test_gamma", "test_c")], "1 passed in 1.00s")
    with pytest.raises(ValueError, match="do not cover the suite exactly"):
        cs.merge(2, tmp_path, FILES)


@pytest.mark.parametrize("summary", ["", "pytest aborted: MongoDB not reachable",
                                     "1 passed, 1 frobbed in 1.00s", "1 passed, 1 passed in 1.00s"])
def test_merge_refuses_a_shard_without_a_clean_summary(tmp_path, summary):
    _write_shard(tmp_path, 1, FILES, [_case("test_alpha", "test_a")], summary)
    with pytest.raises(ValueError):
        cs.merge(1, tmp_path, FILES)


def test_merge_command_fails_without_writing_reports(tmp_path, capsys):
    _two_shards(tmp_path)
    assert cs.main(["merge", "--shards", "3", "--dir", str(tmp_path), "--junit", str(tmp_path / "j.xml"),
                    "--output", str(tmp_path / "o.txt"), "--exit-code", str(tmp_path / "e.txt")]) == 1
    assert not (tmp_path / "j.xml").exists()
    assert "merge refused" in capsys.readouterr().err


def test_summary_line_round_trips_through_the_gate(tmp_path):
    line = cs.summary_line({"passed": 10989, "deselected": 1327, "warnings": 39, "subtests passed": 203}, 2534.53)
    assert line.endswith("in 2534.53s (0:42:14) ====================")
    (tmp_path / "o.txt").write_text(line + "\n")
    summary = gate.parse_pytest_summary(tmp_path / "o.txt")
    assert (summary.passed, summary.deselected, summary.passing_subtests) == (10989, 1327, 203)


# ── the workflow ─────────────────────────────────────────────────────────

def _workflow():
    return yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))


def test_required_check_names_are_unchanged():
    jobs = _workflow()["jobs"]
    assert jobs["backend-tests"]["name"] == "Backend known-failure non-regression gate"
    assert jobs["backend-collect"]["name"] == "Backend suite is collectable"
    assert jobs["backend-shards"]["name"].startswith("Backend tests (shard ")


def test_gate_waits_for_every_shard_and_runs_even_when_one_fails():
    gate_job = _workflow()["jobs"]["backend-tests"]
    assert set(gate_job["needs"]) == {"backend-collect", "backend-shards"}
    assert gate_job["if"].startswith("${{ always() && ") and "draft == false" in gate_job["if"]
    assert gate_job["timeout-minutes"] == 60


def test_shards_skip_drafts_and_have_their_own_timeout():
    shards = _workflow()["jobs"]["backend-shards"]
    assert "draft == false" in shards["if"]
    assert shards["timeout-minutes"] == 30
    assert shards["strategy"]["fail-fast"] is False


def test_matrix_split_and_merge_agree_on_the_shard_count():
    text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    shards = _workflow()["jobs"]["backend-shards"]["strategy"]["matrix"]["shard"]
    assert shards == list(range(1, len(shards) + 1))
    counts = set(re.findall(r"--shards (\d+)", text))
    assert counts == {str(len(shards))}
    assert f"for index in {' '.join(str(i) for i in shards)}; do" in text
    assert len(shards) == SHARDS   # the count these tests plan with is the count CI runs


def test_the_gate_command_is_unchanged():
    steps = _workflow()["jobs"]["backend-tests"]["steps"]
    run = next(s["run"] for s in steps if s.get("name") == "Run known-failure non-regression gate")
    for flag in ("--baseline backend/tests/ci_known_failure_baseline.json", "--junit junit-backend.xml",
                 "--collect-log collect.log", "--live-collect-log live-collect.txt",
                 "--not-live-collect-log not-live-collect.txt", "--pytest-output pytest-output.txt",
                 "--pytest-exit-code-file pytest-exit-code.txt"):
        assert flag in run


def test_each_shard_runs_only_its_files_and_not_live():
    steps = _workflow()["jobs"]["backend-shards"]["steps"]
    run = next(s["run"] for s in steps if s.get("name") == "Run this shard's CI-runnable tests")
    assert 'mapfile -t files < shard-files.txt' in run and 'python -m pytest "${files[@]}"' in run
    assert '-m "not live"' in run and "--junitxml=junit-shard.xml" in run
    build = [s for s in steps if s.get("name") == "Build the frontend for the RF16 build rows"]
    assert build and build[0]["if"] == "steps.split.outputs.needs_frontend_build == 'true'"


def test_collect_job_publishes_the_inventories_the_gate_reads():
    jobs = _workflow()["jobs"]["backend-collect"]
    text = json.dumps(jobs)
    assert "-m live --collect-only" in text and '-m \\"not live\\" --collect-only' in text
    upload = next(s for s in jobs["steps"] if s.get("uses", "").startswith("actions/upload-artifact"))
    for name in ("/tmp/collect.log", "/tmp/live-collect.txt", "/tmp/not-live-collect.txt"):
        assert name in upload["with"]["path"]


def test_the_shard_that_builds_the_frontend_carries_the_build_in_its_weight():
    files, durations = cs.test_files(), cs.load_durations()
    bins = cs.plan(files, durations, SHARDS)
    holder = next(b for b in bins if cs.FRONTEND_BUILD_FILES[0] in b)
    # Priced as the planner prices them: a file with no measured time weighs the median.
    default = statistics.median(durations.values())
    tests_only = sum(durations.get(f, default) for f in holder)
    assert cs.shard_weight(holder, durations) == pytest.approx(tests_only + cs.FRONTEND_BUILD_SECONDS)
    others = [sum(durations.get(f, default) for f in b) for b in bins if b is not holder]
    assert tests_only < min(others)   # it is given less test time to make room for the build


def test_an_unmeasured_file_on_the_build_shard_is_priced_as_the_planner_prices_it():
    """A PR adding a test file does not refresh the times. Put such a file on the build shard directly (whatever
    shard the plan would give it) and check the build shard's weight still counts it at the median."""
    durations = cs.load_durations()
    holder = next(b for b in cs.plan(cs.test_files(), durations, SHARDS) if cs.FRONTEND_BUILD_FILES[0] in b)
    probe = holder + ["backend/tests/test_unmeasured_probe.py"]
    assert "backend/tests/test_unmeasured_probe.py" not in durations
    default = statistics.median(durations.values())
    expected = sum(durations.get(f, default) for f in probe) + cs.FRONTEND_BUILD_SECONDS
    assert cs.shard_weight(probe, durations) == pytest.approx(expected)
