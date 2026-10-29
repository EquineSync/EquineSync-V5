"""The CI shard merge produces exactly what the known-failure gate expects from one run.

backend/scripts/ci_merge_shards.py combines CircleCI's parallel backend shards.
These tests check it against the gate's own parsers, so a merge the gate would
read differently than an unsplit run fails here first.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look their module up here
    spec.loader.exec_module(module)
    return module


merge_mod = _load("ci_merge_shards", ROOT / "backend" / "scripts" / "ci_merge_shards.py")
gate = _load("ci_known_failure_gate_for_merge_test", ROOT / "backend" / "tests" / "ci_known_failure_gate.py")


def _case(module: str, name: str, outcome: str | None = None) -> str:
    child = {"failure": '<failure message="boom">trace</failure>',
             "error": '<error message="err">trace</error>',
             "skipped": '<skipped message="skip" />'}.get(outcome, "")
    return f'<testcase classname="backend.tests.{module}" name="{name}" time="0.1">{child}</testcase>'


def _shard(root: Path, index: int, cases: list[tuple[str, str, str | None]], summary: str,
           exit_code: int = 0, write_junit: bool = True) -> None:
    shard = root / str(index)
    shard.mkdir(parents=True)
    counts = {
        "tests": len(cases),
        "failures": sum(1 for c in cases if c[2] == "failure"),
        "errors": sum(1 for c in cases if c[2] == "error"),
        "skipped": sum(1 for c in cases if c[2] == "skipped"),
    }
    if write_junit:
        body = "".join(_case(*c) for c in cases)
        attrs = " ".join(f'{k}="{v}"' for k, v in counts.items())
        (shard / "junit.xml").write_text(
            f'<?xml version="1.0"?><testsuites><testsuite name="pytest" {attrs} time="1.5">{body}'
            f"</testsuite></testsuites>", encoding="utf-8")
    (shard / "pytest-output.txt").write_text(f"..F\nshort test summary\n{summary}\n", encoding="utf-8")
    (shard / "pytest-exit-code.txt").write_text(f"{exit_code}\n", encoding="utf-8")


def test_merged_report_is_read_by_the_gate_as_one_consistent_run(tmp_path):
    shards = tmp_path / "shards"
    _shard(shards, 0, [("test_a", "test_one", None), ("test_a", "test_two", "failure")],
           "1 failed, 1 passed, 2 deselected in 12.50s", exit_code=1)
    _shard(shards, 1, [("test_b", "test_three", None), ("test_b", "test_four", "skipped"),
                       ("test_c", "test_five", "error")],
           "1 passed, 1 skipped, 1 deselected, 1 error in 30.25s")
    result = merge_mod.merge(shards, 2, tmp_path)

    junit = gate.parse_junit(tmp_path / "junit-backend.xml")
    summary = gate.parse_pytest_summary(tmp_path / "pytest-output.txt")
    assert junit.total == 5 and junit.suite_total == 5
    assert (junit.passed, junit.failed, junit.errors, junit.skipped) == (2, 1, 1, 1)
    assert (summary.passed, summary.failed, summary.errors, summary.skipped) == (2, 1, 1, 1)
    assert summary.deselected == 3
    assert junit.failed_nodes == {"backend/tests/test_a.py::test_two"}
    assert junit.error_nodes == {"backend/tests/test_c.py::test_five"}
    assert (tmp_path / "pytest-exit-code.txt").read_text().strip() == "1"
    assert result["cases"] == 5
    assert "in 30.25s" in (tmp_path / "pytest-output.txt").read_text().splitlines()[-1]


def test_subtests_are_summed_so_the_gate_aggregate_still_balances(tmp_path):
    shards = tmp_path / "shards"
    _shard(shards, 0, [("test_a", "test_one", None)], "1 passed, 2 subtests passed in 1.00s")
    _shard(shards, 1, [("test_b", "test_two", None)], "1 passed, 3 subtests passed in 2.00s")
    merge_mod.merge(shards, 2, tmp_path)
    assert gate.parse_pytest_summary(tmp_path / "pytest-output.txt").passing_subtests == 5


def test_a_testcase_reported_by_two_shards_is_refused(tmp_path):
    shards = tmp_path / "shards"
    _shard(shards, 0, [("test_a", "test_one", None)], "1 passed in 1.00s")
    _shard(shards, 1, [("test_a", "test_one", None)], "1 passed in 1.00s")
    with pytest.raises(merge_mod.ShardError, match="reported by shards 0 and 1"):
        merge_mod.merge(shards, 2, tmp_path)


def test_a_missing_shard_is_refused(tmp_path):
    shards = tmp_path / "shards"
    _shard(shards, 0, [("test_a", "test_one", None)], "1 passed in 1.00s")
    with pytest.raises(merge_mod.ShardError, match="expected shards"):
        merge_mod.merge(shards, 2, tmp_path)


def test_an_unexpected_extra_shard_is_refused(tmp_path):
    shards = tmp_path / "shards"
    for i in range(3):
        _shard(shards, i, [("test_a", f"test_{i}", None)], "1 passed in 1.00s")
    with pytest.raises(merge_mod.ShardError, match="expected shards"):
        merge_mod.merge(shards, 2, tmp_path)


def test_a_shard_with_tests_but_no_junit_is_refused(tmp_path):
    shards = tmp_path / "shards"
    _shard(shards, 0, [("test_a", "test_one", None)], "1 passed in 1.00s", write_junit=False)
    with pytest.raises(merge_mod.ShardError, match="junit.xml missing"):
        merge_mod.merge(shards, 1, tmp_path)


def test_a_shard_whose_summary_is_unreadable_is_refused(tmp_path):
    shards = tmp_path / "shards"
    _shard(shards, 0, [("test_a", "test_one", None)], "Killed")
    with pytest.raises(merge_mod.ShardError, match="shard 0"):
        merge_mod.merge(shards, 1, tmp_path)


def test_a_shard_holding_only_live_tests_keeps_its_deselected_count(tmp_path):
    # pytest writes junit.xml with tests="0" and a summary with no named outcome.
    shards = tmp_path / "shards"
    _shard(shards, 0, [("test_a", "test_one", None)], "1 passed, 1 deselected in 1.00s")
    _shard(shards, 1, [], "2 deselected in 0.50s", exit_code=5)
    merge_mod.merge(shards, 2, tmp_path)
    assert gate.parse_junit(tmp_path / "junit-backend.xml").total == 1
    assert gate.parse_pytest_summary(tmp_path / "pytest-output.txt").deselected == 3
    assert (tmp_path / "pytest-exit-code.txt").read_text().strip() == "5"


def test_a_shard_where_no_tests_ran_contributes_nothing(tmp_path):
    shards = tmp_path / "shards"
    _shard(shards, 0, [("test_a", "test_one", None)], "1 passed in 1.00s", exit_code=1)
    _shard(shards, 1, [], "============ no tests ran in 0.01s ============", exit_code=5)
    merge_mod.merge(shards, 2, tmp_path)
    assert gate.parse_junit(tmp_path / "junit-backend.xml").total == 1
    # A real failure outranks "no tests collected" in the displayed exit code.
    assert (tmp_path / "pytest-exit-code.txt").read_text().strip() == "1"


def test_an_empty_summary_beside_real_testcases_is_refused(tmp_path):
    shards = tmp_path / "shards"
    _shard(shards, 0, [("test_a", "test_one", None)], "2 deselected in 0.50s")
    with pytest.raises(merge_mod.ShardError, match="shard 0"):
        merge_mod.merge(shards, 1, tmp_path)


def test_a_non_numeric_exit_code_is_refused(tmp_path):
    shards = tmp_path / "shards"
    _shard(shards, 0, [("test_a", "test_one", None)], "1 passed in 1.00s")
    (shards / "0" / "pytest-exit-code.txt").write_text("Killed\n")
    with pytest.raises(merge_mod.ShardError, match="not a number"):
        merge_mod.merge(shards, 1, tmp_path)


def test_the_gate_evaluates_a_merged_run_like_an_unsplit_one(tmp_path):
    shards = tmp_path / "shards"
    _shard(shards, 0, [("test_a", "test_one", None), ("test_a", "test_two", "failure")],
           "1 failed, 1 passed in 2.00s", exit_code=1)
    _shard(shards, 1, [("test_b", "test_three", None)], "1 passed, 1 deselected in 1.00s")
    merge_mod.merge(shards, 2, tmp_path)
    nodes = frozenset({"backend/tests/test_a.py::test_one", "backend/tests/test_a.py::test_two",
                       "backend/tests/test_b.py::test_three"})
    live = frozenset({"backend/tests/test_b.py::test_live"})
    every = gate.CollectCounts(selected=4, total=4, deselected=0, node_ids=nodes | live)
    common = dict(
        baseline_raw={"counts": {"total_collected": 4, "selected_non_live": 3,
                                  "live_deselected": 1, "skipped": 0}},
        collect=every,
        live_collect=gate.CollectCounts(selected=1, total=4, deselected=3, node_ids=live),
        not_live_collect=gate.CollectCounts(selected=3, total=4, deselected=1, node_ids=nodes),
        junit=gate.parse_junit(tmp_path / "junit-backend.xml"),
        pytest_summary=gate.parse_pytest_summary(tmp_path / "pytest-output.txt"),
    )
    # A known failure passes the gate; the same failure unknown to the baseline fails it.
    assert gate.evaluate(baseline={"backend/tests/test_a.py::test_two": "failure"}, **common) == []
    assert any("new failing node IDs" in f for f in gate.evaluate(baseline={}, **common))


def test_the_cli_refuses_with_exit_2_and_names_the_problem(tmp_path, capsys):
    shards = tmp_path / "shards"
    shards.mkdir()
    assert merge_mod.main(["--shards", str(shards), "--expected", "2", "--out", str(tmp_path)]) == 2
    assert "shard merge refused" in capsys.readouterr().err
