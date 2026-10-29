"""Pure stdlib gate fixtures; direct invocation never collects repository conftest.

    python3.11 -I -B -S backend/tests/test_ci_known_failure_gate.py
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
import xml.etree.ElementTree as ET


def _load_gate():
    name = "_ci_known_failure_gate_fixture"
    spec = importlib.util.spec_from_file_location(
        name, Path(__file__).with_name("ci_known_failure_gate.py")
    )
    module = importlib.util.module_from_spec(spec)
    missing = object()
    previous = sys.modules.get(name, missing)
    try:
        sys.modules[name] = module
        spec.loader.exec_module(module)
    finally:
        if previous is missing:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = previous
    return module


gate = _load_gate()


class KnownFailureGateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cases = [("test_one", None), ("test_two", None)]
        self.baseline = {
            "schema": "equinesync_pr3_known_failure_baseline_v1",
            "baseline_commit": "synthetic",
            "counts": {"total_collected": 3, "selected_non_live": 2,
                       "live_deselected": 1, "passed": 2, "failed": 0,
                       "errors": 0, "skipped": 0},
            "known_failure_or_error_nodes": [],
        }

    def write(self, name, text):
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return path

    def xml(self, *, cases=None, subtests=0, attrs=None):
        cases = self.cases if cases is None else cases
        values = {"tests": str(len(cases) + subtests),
                  "failures": str(sum(outcome == "failure" for _, outcome in cases)),
                  "errors": str(sum(outcome == "error" for _, outcome in cases)),
                  "skipped": str(sum(outcome == "skipped" for _, outcome in cases))}
        values.update(attrs or {})
        suite = ET.Element("testsuite", values)
        for name, outcome in cases:
            case = ET.SubElement(suite, "testcase", classname="backend.tests.test_fixture", name=name)
            if outcome:
                ET.SubElement(case, outcome)
        return suite

    def junit(self, suite=None, **kwargs):
        suite = self.xml(**kwargs) if suite is None else suite
        return gate.parse_junit(self.write("junit.xml", ET.tostring(suite, encoding="unicode")))

    def collect(self, names, total, deselected, filename="collect.txt"):
        summary = (f"{len(names)}/{total} tests collected ({deselected} deselected)"
                   if deselected else f"{total} tests collected")
        return gate.parse_collect_counts(self.write(
            filename, "\n".join(names) + "\n" + summary + " in 0.01s\n"
        ))

    def summary(self, text="2 passed, 1 deselected in 0.02s"):
        return gate.parse_pytest_summary(self.write("pytest-output.txt", text + "\n"))

    def inputs(self, *, cases=None, subtests=0, summary=None):
        cases = self.cases if cases is None else cases
        nodes = ["backend/tests/test_fixture.py::" + name for name, _ in cases]
        live = ["backend/tests/test_live.py::test_live"]
        return {
            "baseline_raw": self.baseline, "baseline": {},
            "collect": self.collect(nodes + live, len(nodes) + 1, 0, "all.txt"),
            "live_collect": self.collect(live, len(nodes) + 1, len(nodes), "live.txt"),
            "not_live_collect": self.collect(nodes, len(nodes) + 1, 1, "non-live.txt"),
            "junit": self.junit(cases=cases, subtests=subtests),
            "pytest_summary": self.summary(summary or "2 passed, 1 deselected in 0.02s"),
        }

    def reasons(self, **kwargs):
        return gate.evaluate(**self.inputs(**kwargs))

    def test_plain_named_cases_pass(self):
        self.assertEqual([], self.reasons())

    def test_exact_passing_subtest_inflation_passes(self):
        args = self.inputs(subtests=140, summary="2 passed, 1 deselected, 140 subtests passed in 0.02s")
        self.assertEqual(2, args["junit"].total)
        self.assertEqual(2, args["junit"].passed)
        self.assertEqual(142, args["junit"].suite_total)
        self.assertEqual([], gate.evaluate(**args))

    def test_known_named_failure_keeps_existing_baseline_semantics(self):
        args = self.inputs(cases=[("test_one", "failure"), ("test_two", None)],
                           summary="1 failed, 1 passed, 1 deselected in 0.02s")
        args["baseline"] = {"backend/tests/test_fixture.py::test_one": "failure"}
        self.assertEqual([], gate.evaluate(**args))

    def test_full_parameter_with_ipv6_double_colons_is_preserved(self):
        name = "test_uri[mongodb://[::1]:27017/]"
        args = self.inputs(cases=[(name, None), ("test_two", None)])
        self.assertIn("backend/tests/test_fixture.py::" + name, args["junit"].node_ids)
        self.assertEqual([], gate.evaluate(**args))

    def test_class_and_parameter_identity_is_normalized(self):
        suite = self.xml()
        suite[0].set("classname", "backend.tests.test_fixture.TestGroup")
        suite[0].set("name", "test_one[with.dot::suffix]")
        result = self.junit(suite)
        self.assertIn("backend/tests/test_fixture.py::TestGroup::test_one[with.dot::suffix]", result.node_ids)

    def test_missing_case_cannot_be_offset_by_unexpected_case(self):
        args = self.inputs()
        args["junit"] = self.junit(cases=[("test_one", None), ("test_unexpected", None)])
        self.assertTrue(any("missing=1 unexpected=1" in reason for reason in gate.evaluate(**args)))

    def test_duplicate_junit_identity_fails(self):
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.junit(cases=[("test_one", None), ("test_one", None)])

    def test_missing_junit_identity_fails(self):
        for key in ("name", "classname"):
            suite = self.xml()
            del suite[0].attrib[key]
            with self.assertRaisesRegex(ValueError, "identity is missing"):
                self.junit(suite)

    def test_xml_counts_are_required_nonnegative_integers(self):
        for key in ("tests", "failures", "errors", "skipped"):
            for value in (None, "-1", "1.5", "not-an-int"):
                suite = self.xml()
                if value is None:
                    del suite.attrib[key]
                else:
                    suite.set(key, value)
                with self.assertRaisesRegex(ValueError, "nonnegative integer"):
                    self.junit(suite)

    def test_failure_error_and_skip_attributes_match_children(self):
        for key in ("failures", "errors", "skipped"):
            with self.assertRaisesRegex(ValueError, "count mismatch"):
                self.junit(attrs={key: "1"})

    def test_multiple_outcomes_and_failed_subtest_shape_fail(self):
        suite = self.xml(cases=[("test_one", "failure"), ("test_two", None)])
        ET.SubElement(suite[0], "failure")
        with self.assertRaisesRegex(ValueError, "multiple outcomes"):
            self.junit(suite)
        suite = self.xml()
        ET.SubElement(suite[0], "subtest")
        with self.assertRaisesRegex(ValueError, "unsupported child shape"):
            self.junit(suite)

    def test_nested_testcase_shape_fails(self):
        suite = self.xml()
        ET.SubElement(ET.SubElement(suite, "nested"), "testcase", name="hidden", classname="hidden")
        with self.assertRaisesRegex(ValueError, "nested testcase"):
            self.junit(suite)

    def test_duplicate_selected_identity_fails(self):
        node = "backend/tests/test_fixture.py::test_one"
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.collect([node, node], 2, 0)

    def test_selected_named_count_and_collection_arithmetic_are_required(self):
        node = "backend/tests/test_fixture.py::test_one"
        for text in (node + "\n2 tests collected in 0.01s\n",
                     node + "\n1/3 tests collected (1 deselected) in 0.01s\n"):
            with self.assertRaisesRegex(ValueError, "disagrees"):
                gate.parse_collect_counts(self.write("bad-collect.txt", text))

    def test_missing_or_malformed_final_summary_fails(self):
        for text in ("", "2 passed", "2 passed in -1s", "2 passed in 0.02s\ntrailing junk"):
            with self.assertRaisesRegex(ValueError, "summary"):
                self.summary(text)

    def test_duplicate_terminal_tokens_and_aliases_fail(self):
        for text in ("1 passed, 1 passed in 0.02s", "1 error, 1 errors in 0.02s"):
            with self.assertRaisesRegex(ValueError, "duplicate"):
                self.summary(text)

    def test_failed_skipped_and_unknown_subtest_tokens_fail(self):
        for label in ("subtests failed", "subtests skipped", "xpassed", "unknown"):
            with self.assertRaisesRegex(ValueError, "unsupported"):
                self.summary("2 passed, 1 " + label + " in 0.02s")

    def test_unexplained_suite_inflation_fails(self):
        self.assertTrue(any("not explained" in reason for reason in self.reasons(subtests=1)))

    def test_subtest_delta_must_equal_exact_terminal_count(self):
        for count in (1, 3):
            reasons = self.reasons(subtests=2, summary=f"2 passed, 1 deselected, {count} subtests passed in 0.02s")
            self.assertTrue(any("not explained" in reason for reason in reasons))

    def test_named_terminal_outcomes_must_match_xml(self):
        for text in ("1 passed", "2 passed, 1 failed", "2 passed, 1 error", "2 passed, 1 skipped"):
            self.assertTrue(any("terminal" in reason for reason in self.reasons(summary=text + ", 1 deselected in 0.02s")))

    def test_terminal_deselection_must_match_collection(self):
        self.assertTrue(any("deselected" in reason for reason in self.reasons(summary="2 passed in 0.02s")))

    def test_terminal_warning_count_is_not_test_inflation(self):
        self.assertEqual([], self.reasons(summary="2 passed, 1 deselected, 140 warnings in 0.02s"))

    def test_standard_banner_and_long_duration_are_supported(self):
        summary = self.summary("=== 2 passed, 1 deselected in 810.65s (0:13:30) ===")
        self.assertEqual(2, summary.passed)
        self.assertEqual(0, summary.passing_subtests)

    def test_new_failure_and_new_error_still_fail(self):
        for outcome, token in (("failure", "failed"), ("error", "error")):
            reasons = self.reasons(cases=[("test_one", outcome), ("test_two", None)],
                                   summary=f"1 {token}, 1 passed, 1 deselected in 0.02s")
            self.assertTrue(any("new " in reason for reason in reasons))

    def test_known_failure_becoming_error_is_a_new_error(self):
        args = self.inputs(cases=[("test_one", "error"), ("test_two", None)],
                           summary="1 error, 1 passed, 1 deselected in 0.02s")
        args["baseline"] = {"backend/tests/test_fixture.py::test_one": "failure"}
        self.assertIn("new erroring node IDs appeared: 1", gate.evaluate(**args))

    def test_skip_increase_fails_and_reviewed_skip_count_remains_valid(self):
        args = self.inputs(cases=[("test_one", "skipped"), ("test_two", None)],
                           summary="1 skipped, 1 passed, 1 deselected in 0.02s")
        self.assertTrue(any("skipped count increased" in reason for reason in gate.evaluate(**args)))
        self.baseline["counts"]["skipped"] = 1
        self.assertEqual([], gate.evaluate(**args))

    def test_collection_and_selected_inventory_thresholds_remain(self):
        args = self.inputs()
        self.baseline["counts"]["total_collected"] = 4
        self.baseline["counts"]["selected_non_live"] = 3
        reasons = gate.evaluate(**args)
        self.assertTrue(any("total collection decreased" in reason for reason in reasons))
        self.assertTrue(any("selected non-live inventory decreased" in reason for reason in reasons))

    def test_live_and_deselection_expansion_thresholds_remain(self):
        args = self.inputs()
        self.baseline["counts"]["live_deselected"] = 0
        reasons = gate.evaluate(**args)
        self.assertTrue(any("live allowlist inventory expanded" in reason for reason in reasons))
        self.assertTrue(any("non-live deselection count expanded" in reason for reason in reasons))

    def cli(self, args):
        nodes = sorted(args["not_live_collect"].node_ids)
        live = sorted(args["live_collect"].node_ids)
        self.collect(nodes + live, len(nodes) + len(live), 0, "all.txt")
        self.collect(live, len(nodes) + len(live), len(nodes), "live.txt")
        self.collect(nodes, len(nodes) + len(live), len(live), "non-live.txt")
        self.write("baseline.json", json.dumps(self.baseline))
        self.write("exit.txt", "1\n")
        command = ["--baseline", str(self.root / "baseline.json"),
                   "--junit", str(self.root / "junit.xml"),
                   "--collect-log", str(self.root / "all.txt"),
                   "--live-collect-log", str(self.root / "live.txt"),
                   "--not-live-collect-log", str(self.root / "non-live.txt"),
                   "--pytest-output", str(self.root / "pytest-output.txt"),
                   "--pytest-exit-code-file", str(self.root / "exit.txt"),
                   "--summary-output", str(self.root / "summary.md")]
        with mock.patch.object(gate, "os", SimpleNamespace(environ={})), contextlib.redirect_stdout(io.StringIO()):
            code = gate.main(command)
        return code, (self.root / "summary.md").read_text()

    def test_cli_displays_named_cases_and_subtests_separately(self):
        args = self.inputs(subtests=140, summary="2 passed, 1 deselected, 140 subtests passed in 0.02s")
        code, summary = self.cli(args)
        self.assertEqual(0, code)
        self.assertIn("| Named JUnit testcases | 2 |", summary)
        self.assertIn("| Passing subtests (not selected nodes) | 140 |", summary)
        self.assertIn("Raw pytest exit code: `1`", summary)

    def test_cli_genuine_failure_stays_visible_and_nonzero(self):
        args = self.inputs(cases=[("test_one", "failure"), ("test_two", None)], subtests=140,
                           summary="1 failed, 1 passed, 1 deselected, 140 subtests passed in 0.02s")
        code, summary = self.cli(args)
        self.assertEqual(1, code)
        self.assertIn("backend/tests/test_fixture.py::test_one", summary)
        self.assertNotIn("selected count does not match", summary)
        self.assertIn("**Non-regression gate:** FAIL", summary)

    def test_cli_missing_terminal_evidence_fails_closed(self):
        args = self.inputs()
        self.write("pytest-output.txt", "")
        code, summary = self.cli(args)
        self.assertEqual(1, code)
        self.assertIn("Parser or baseline validation failed", summary)


if __name__ == "__main__":
    unittest.main(verbosity=2)
