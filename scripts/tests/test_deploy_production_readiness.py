"""Finite production-workflow tests with non-forwarding command fixtures.

Runs the workflow's actual shell bodies in bash. PATH contains only local
fixtures for curl/date/git/jq/seq/sleep; none invokes real commands or networking.
`python3` is a wrapper that runs only the repository's pure decision helper,
backend/scripts/render_deploy.py (no network, isolated mode).
All credentials, URLs, responses, timestamps and deploy identities are synthetic.
No application import, GitHub dispatch or hosting operation is performed.
"""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/deploy.yml"
START = "2026-10-24T00:00:00Z"
NEW = "2026-10-24T00:00:01Z"
TRIGGER = "Trigger Render production deploy"
WAIT = "Wait for Render production deploy"
HEALTH = "Verify production health"
WWW = "Verify www serves this release"
ROLLBACK_PREFLIGHT = "Verify rollback prerequisites"
ROLLBACK_SHA = "843ffd55f90237af53d28d307f0c84b905271a5e"
ROLLBACK_FRONTEND = "8cc75e5dea9758a9ade4b1f85c820a2bde251b19"
ROLLBACK_TAG = "refs/tags/rollback/promotion-80-843ffd55"
ROLLBACK_CHOICE = "production-rollback-843ffd55"
VERIFY_CHOICE = "verify-rollback-843ffd55"


def workflow_job(name):
    text = WORKFLOW.read_text().split("\njobs:\n", 1)[1]
    match = re.search(r"^  " + re.escape(name) + r":\n(.*?)(?=^  [\w-]+:\n|\Z)",
                      text, re.MULTILINE | re.DOTALL)
    if not match:
        raise AssertionError(f"Missing workflow job {name}")
    return match.group(1)


def production_steps(job="production"):
    production = workflow_job(job)
    matches = list(re.finditer(r"^      - name: (.+)$", production, re.MULTILINE))
    steps = {}
    for i, match in enumerate(matches):
        stop = matches[i + 1].start() if i + 1 < len(matches) else len(production)
        block = production[match.end():stop]
        body = block.split("        run: |\n", 1)[1]
        lines = body.splitlines()
        if any(line.strip() and not line.startswith("          ") for line in lines):
            raise AssertionError("Unexpected workflow indentation")
        steps[match.group(1)] = (block, "\n".join(line[10:] for line in lines) + "\n")
    return steps


# The same inert executable is installed under each command name. It never
# delegates to another executable. Unknown commands/expressions fail closed.
STUB = r'''
import datetime
import json
import os
from pathlib import Path
import sys

root = Path(os.environ["FIXTURE_ROOT"])
config = json.loads((root / "config.json").read_text())
command = Path(sys.argv[0]).name
args = sys.argv[1:]
with (root / "calls.jsonl").open("a") as stream:
    stream.write(json.dumps({"command": command, "args": args}) + "\n")

if command == "sleep":
    assert args in (["10"], ["15"])
elif command == "seq":
    assert args in (["1", "18"], ["1", "40"], ["1", "6"])
    print("\n".join(str(i) for i in range(1, int(args[1]) + 1)))
elif command == "date":
    if args == ["-u", "+%Y-%m-%dT%H:%M:%SZ"]:
        print("2026-10-24T00:00:00Z")
    elif len(args) == 4 and args[:2] == ["-u", "-d"] and args[3] == "+%s":
        try:
            print(int(datetime.datetime.fromisoformat(args[2].replace("Z", "+00:00")).timestamp()))
        except ValueError:
            sys.exit(1)
    else:
        sys.exit(98)
elif command == "git":
    tag = "refs/tags/rollback/promotion-80-843ffd55"
    assert args == ["ls-remote", "--exit-code", "origin", tag]
    if config.get("tag_lookup_error"):
        sys.exit(2)
    print(config.get("tag_sha", "843ffd55f90237af53d28d307f0c84b905271a5e") + "\t" + tag)
elif command == "jq":
    try:
        value = json.loads(sys.stdin.read())
    except ValueError:
        sys.exit(1)
    expression = args[-1]
    if args == ["."]:
        print(json.dumps(value))
    elif expression == ".id // .deploy.id // empty":
        print(value.get("id") or value.get("deploy", {}).get("id") or "")
    elif expression == ".status // .deploy.status // empty":
        print(value.get("status") or value.get("deploy", {}).get("status") or "")
    elif expression == ".started_at // empty":
        print(value.get("started_at") or "")
    else:
        sys.exit(98)
elif command == "curl":
    if "--request" in args:
        method = args[args.index("--request") + 1]
        if method == "POST":
            result = config.get("post", {"body": {"id": "dep-synthetic"}, "exit": 0})
        elif method == "GET" and any(url.endswith("/env-vars/TRAINING_FEATURES") for url in args):
            result = config.get("features", {"body": {"key": "TRAINING_FEATURES",
                                                       "value": "lessons,lesson_notices"}, "exit": 0})
        elif method == "GET" and args[args.index("--url") + 1].endswith("/deploys?limit=20"):
            result = config.get("list", {"body": [], "exit": 0})
        elif method == "GET":
            result = config.get("poll", {"body": {"status": "live"}, "exit": 0})
        else:
            sys.exit(98)
        body = result.get("body", "")
        sys.stdout.write(body if isinstance(body, str) else json.dumps(body))
        sys.exit(result.get("exit", 0))
    else:
        result = config.get("health", {"body": {"started_at": "2026-10-24T00:00:01Z",
                                                "release": {"commit": "a" * 40}}, "code": "200"})
        sequence = config.get("health_sequence")
        if sequence:   # one answer per health call, the last one repeating
            seen = sum(1 for line in (root / "calls.jsonl").read_text().splitlines()
                       if json.loads(line)["command"] == "curl" and "--request" not in json.loads(line)["args"])
            result = sequence[min(seen - 1, len(sequence) - 1)]
        if "frontend" in config and any(url.endswith("/version.json") for url in args):
            result = config["frontend"]
        if result.get("exit", 0):
            sys.exit(result["exit"])
        body = result["body"]
        text = body if isinstance(body, str) else json.dumps(body)
        if "--write-out" in args:
            text += "\n" + result["code"]
        sys.stdout.write(text)
else:
    sys.exit(98)
'''


HELPER = ROOT / "backend/scripts/render_deploy.py"
PYTHON_WRAPPER = r'''
import json, os, runpy, sys
from pathlib import Path
root = Path(os.environ["FIXTURE_ROOT"])
with (root / "calls.jsonl").open("a") as stream:
    stream.write(json.dumps({"command": "python3", "args": sys.argv[1:]}) + "\n")
if not sys.argv[1:] or sys.argv[1] != "backend/scripts/render_deploy.py":
    sys.exit(98)
sys.argv = ["@HELPER@"] + sys.argv[2:]
runpy.run_path("@HELPER@", run_name="__main__")
'''


class WorkflowFixture:
    def __init__(self, root, response=None, overrides=None):
        self.root = root
        self.bin = root / "bin"
        self.bin.mkdir()
        (root / "config.json").write_text(json.dumps(response or {}))
        (root / "calls.jsonl").write_text("")
        self.output = root / "github-output"
        self.output.write_text("")
        for name in ("curl", "date", "git", "jq", "seq", "sleep"):
            script = self.bin / name
            script.write_text("#!" + sys.executable + " -I\n" + STUB)
            script.chmod(0o700)
        # python3 runs only the pure helper, from the repository, isolated.
        python = self.bin / "python3"
        python.write_text("#!" + sys.executable + " -I\n" + PYTHON_WRAPPER.replace("@HELPER@", str(HELPER)))
        python.chmod(0o700)
        # Deliberately do not inherit credentials, shell hooks or the user's PATH.
        self.env = {
            "PATH": str(self.bin), "LC_ALL": "C", "FIXTURE_ROOT": str(root),
            "RENDER_SERVICE_ID": "srv-synthetic", "RENDER_API_KEY": "synthetic-not-a-key",
            "HEALTH_URL": "https://readiness.invalid/api/health/ready",
            "GITHUB_REF": "refs/heads/release/production", "GITHUB_SHA": "a" * 40,
            "GITHUB_OUTPUT": str(self.output), "GITHUB_STEP_SUMMARY": str(root / "summary"),
            "EXPECTED_DEPLOY_SHA": "a" * 40, "EXPECTED_FRONTEND_SHA": "a" * 40,
            "PRODUCTION_TARGET": "production",
            "FRONTEND_URL": "https://www.invalid",
        }
        for key, value in (overrides or {}).items():
            if value is None:
                self.env.pop(key, None)
            else:
                self.env[key] = value

    def run(self, name, job="production"):
        body = production_steps(job)[name][1]
        body = body.replace("${{ steps.deploy.outputs.deploy_id }}", "dep-synthetic")
        body = body.replace("${{ steps.deploy.outputs.deploy_started_at }}", START)
        if "${{" in body:
            raise AssertionError("Unexpected workflow expression")
        return subprocess.run(["/bin/bash", "--noprofile", "--norc", "-c", body],
                              cwd=self.root, env=self.env, text=True,
                              capture_output=True, timeout=15)

    def calls(self, command=None):
        records = [json.loads(line) for line in (self.root / "calls.jsonl").read_text().splitlines()]
        return [r for r in records if command is None or r["command"] == command]


class ProductionReadinessTests(unittest.TestCase):
    def fixture(self, **kwargs):
        temporary = tempfile.TemporaryDirectory(prefix="equinesync-workflow-fixture-")
        self.addCleanup(temporary.cleanup)
        return WorkflowFixture(Path(temporary.name), **kwargs)

    def rollback_fixture(self, *, response=None, overrides=None):
        version = {"commit": ROLLBACK_FRONTEND, "ref": "release/production", "vercel_env": "production"}
        return self.fixture(response={
            "frontend": {"body": version, "code": "200"},
            "health": {"body": {"started_at": NEW, "release": {"commit": ROLLBACK_SHA}}, "code": "200"},
            **(response or {}),
        }, overrides={
            "TARGET": ROLLBACK_CHOICE, "PRODUCTION_TARGET": ROLLBACK_CHOICE,
            "EXPECTED_DEPLOY_SHA": ROLLBACK_SHA, "EXPECTED_FRONTEND_SHA": ROLLBACK_FRONTEND,
            "RENDER_SERVICE_ID": "srv-d8uc4eraml3c73dd2mng",
            "HEALTH_URL": "https://api.equine-sync.com/api/health/ready",
            "FRONTEND_URL": "https://www.equine-sync.com", **(overrides or {}),
        })

    def test_selection_uses_only_rehearsed_tag_and_frontend(self):
        for target in ("production", VERIFY_CHOICE, ROLLBACK_CHOICE):
            with self.subTest(target=target):
                ref = "refs/tags/test-workflow" if target == VERIFY_CHOICE else "refs/heads/release/production"
                f = self.fixture(overrides={"TARGET": target, "GITHUB_REF": ref})
                result = f.run("Resolve production build", job="resolve-production-build")
                self.assertEqual(result.returncode, 0, result.stderr)
                selected = dict(line.split("=", 1) for line in f.output.read_text().splitlines())
                if target == "production":
                    self.assertEqual(selected, {"backend_sha": "a" * 40, "frontend_sha": "a" * 40})
                    self.assertEqual(f.calls(), [])
                else:
                    self.assertEqual(selected, {"backend_sha": ROLLBACK_SHA, "frontend_sha": ROLLBACK_FRONTEND})
                    self.assertEqual(f.calls(), [{"command": "git",
                        "args": ["ls-remote", "--exit-code", "origin", ROLLBACK_TAG]}])

    def test_changed_or_missing_rollback_tag_never_selects_a_build(self):
        for response in ({"tag_sha": "b" * 40}, {"tag_lookup_error": True}):
            with self.subTest(response=response):
                f = self.rollback_fixture(response=response)
                result = f.run("Resolve production build", job="resolve-production-build")
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(f.output.read_text(), "")
                self.assertEqual(f.calls("curl"), [])

    def test_release_and_rollback_require_the_protected_branch_before_lookup(self):
        for target in ("production", ROLLBACK_CHOICE):
            for ref in ("refs/heads/main", "refs/tags/test-workflow"):
                with self.subTest(target=target, ref=ref):
                    f = self.fixture(overrides={"TARGET": target, "GITHUB_REF": ref})
                    result = f.run("Resolve production build", job="resolve-production-build")
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(f.calls(), [])
                    self.assertEqual(f.output.read_text(), "")

    def test_unusable_backend_or_frontend_sha_stops_before_dispatch(self):
        for key in ("EXPECTED_DEPLOY_SHA", "EXPECTED_FRONTEND_SHA"):
            for value in (None, "", "843ffd55", "z" * 40):
                with self.subTest(key=key, value=value):
                    f = self.rollback_fixture(overrides={key: value})
                    result = f.run(TRIGGER)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(f.calls(), [])
                    self.assertEqual(f.output.read_text(), "")

    def test_arbitrary_target_cannot_select_a_build(self):
        f = self.fixture(overrides={"TARGET": "b" * 40})
        result = f.run("Resolve production build", job="resolve-production-build")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(f.output.read_text(), "")
        self.assertEqual(f.calls(), [])

    def test_production_approval_and_verify_jobs_have_distinct_routes(self):
        workflow = WORKFLOW.read_text()
        production = workflow_job("production")
        verify = workflow_job("verify-rollback")
        resolver = workflow_job("resolve-production-build")
        guard = " ".join(production.split("if:", 1)[1].split("needs:", 1)[0].split())
        self.assertEqual(guard, ">- github.event_name == 'workflow_dispatch' && "
            "github.ref == 'refs/heads/release/production' && "
            "(inputs.target == 'production' || inputs.target == 'production-rollback-843ffd55')")
        self.assertIn("needs: resolve-production-build", production)
        self.assertIn("environment:\n      name: production", production)
        self.assertIn("EXPECTED_DEPLOY_SHA: ${{ needs.resolve-production-build.outputs.backend_sha }}", production)
        self.assertIn("EXPECTED_FRONTEND_SHA: ${{ needs.resolve-production-build.outputs.frontend_sha }}", production)
        self.assertIn("inputs.target == 'production-rollback-843ffd55' && 'production' || inputs.target", workflow)
        self.assertIn("cancel-in-progress: false", workflow)
        self.assertIn("if: github.event_name == 'workflow_dispatch' && inputs.target == 'verify-rollback-843ffd55'", verify)
        self.assertIn("needs: resolve-production-build", verify)
        for job in (resolver, verify):
            self.assertNotIn("secrets.", job)
            self.assertNotIn("environment:", job)
            self.assertNotIn("--request POST", job)
        for choice in ("production", ROLLBACK_CHOICE, VERIFY_CHOICE):
            self.assertIn("          - " + choice + "\n", workflow.split("concurrency:", 1)[0])
        gate_d = workflow_job("gate-d-app-development")
        self.assertIn("inputs.target == 'gate-d-app-development'", gate_d)
        self.assertNotIn("rollback", gate_d)
        steps = production_steps()
        self.assertLess(list(steps).index(ROLLBACK_PREFLIGHT), list(steps).index(TRIGGER))
        self.assertLess(list(steps).index("Enforce production branch"), list(steps).index(ROLLBACK_PREFLIGHT))
        self.assertIn("if: inputs.target == 'production-rollback-843ffd55'", steps[ROLLBACK_PREFLIGHT][0])

    def test_rollback_workflow_selects_distinct_backend_and_frontend(self):
        # Render's POST acknowledged without an ID. The subsequent GET must match
        # the selected rollback, even when a newer release-head deployment exists.
        listing = [
            {"deploy": {"id": "dep-head", "commit": {"id": "a" * 40}, "createdAt": "2026-10-24T00:00:02Z"}},
            {"deploy": {"id": "dep-synthetic", "commit": {"id": ROLLBACK_SHA}, "createdAt": NEW}},
        ]
        f = self.rollback_fixture(response={"post": {"body": {}, "exit": 0}, "list": {"body": listing}})
        for step in ("Enforce production branch", ROLLBACK_PREFLIGHT, TRIGGER, WAIT, HEALTH, WWW):
            result = f.run(step)
            self.assertEqual(result.returncode, 0, (step, result.stderr))
        calls = [c["args"] for c in f.calls("curl")]
        methods = [args[args.index("--request") + 1] if "--request" in args else "GET" for args in calls]
        self.assertEqual(methods, ["GET", "GET", "POST", "GET", "GET", "GET", "GET"])
        self.assertEqual(calls[0][calls[0].index("--url") + 1],
            "https://api.render.com/v1/services/srv-d8uc4eraml3c73dd2mng/env-vars/TRAINING_FEATURES")
        self.assertEqual(calls[1][-1], "https://www.equine-sync.com/version.json")
        self.assertIn("--fail", calls[0])
        self.assertIn("--fail", calls[1])
        self.assertEqual(json.loads(calls[2][calls[2].index("--data") + 1])["commitId"], ROLLBACK_SHA)
        self.assertNotIn("authorization", " ".join(calls[1]).lower())
        self.assertIn("deploy_id=dep-synthetic", f.output.read_text())

    def test_rollback_preflight_fails_closed_before_any_post(self):
        correct = {"commit": ROLLBACK_FRONTEND, "ref": "release/production", "vercel_env": "production"}
        cases = [
            {"features": {"body": {"key": "TRAINING_FEATURES", "value": "lessons, group_lessons "}}},
            {"features": {"body": {"key": "OTHER", "value": "lessons"}}},
            {"features": {"body": {"key": "TRAINING_FEATURES", "value": None}}},
            {"features": {"body": "unreadable"}},
            {"features": {"body": {"key": "TRAINING_FEATURES", "value": "lessons"}, "exit": 22}},
            {"frontend": {"body": {**correct, "commit": ROLLBACK_SHA}}},
            {"frontend": {"body": {**correct, "ref": "main"}}},
            {"frontend": {"body": {**correct, "vercel_env": "preview"}}},
            {"frontend": {"body": {"commit": ROLLBACK_FRONTEND}}},
            {"frontend": {"body": correct, "exit": 22}},
        ]
        for response in cases:
            with self.subTest(response=response):
                f = self.rollback_fixture(response=response)
                result = f.run(ROLLBACK_PREFLIGHT)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(any("POST" in c["args"] for c in f.calls("curl")))
                self.assertEqual(f.output.read_text(), "")

    def test_rollback_preflight_rejects_unbound_service_or_origins_before_contact(self):
        for key, value in (("RENDER_SERVICE_ID", "srv-other"),
                           ("HEALTH_URL", "https://staging.invalid/api/health/ready"),
                           ("FRONTEND_URL", "https://preview.invalid")):
            with self.subTest(key=key):
                f = self.rollback_fixture(overrides={key: value})
                result = f.run(ROLLBACK_PREFLIGHT)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(f.calls(), [])

    def test_missing_health_target_stops_before_dispatch(self):
        for value in (None, ""):
            with self.subTest(value=value):
                f = self.fixture(overrides={"HEALTH_URL": value})
                result = f.run(TRIGGER)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(f.calls(), [])
                self.assertEqual(f.output.read_text(), "")

    def test_whitespace_health_target_stops_before_dispatch(self):
        for value in (" ", "\t\n "):
            with self.subTest(value=value):
                f = self.fixture(overrides={"HEALTH_URL": value})
                result = f.run(TRIGGER)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("PRODUCTION_HEALTH_URL variable is required", result.stderr)
                self.assertEqual(f.calls(), [])

    def test_exact_commit_and_returned_deploy_identity_preserved(self):
        f = self.fixture()
        result = f.run(TRIGGER)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = f.calls("curl")
        self.assertEqual(len(calls), 1)
        args = calls[0]["args"]
        self.assertEqual(args[args.index("--request") + 1], "POST")
        self.assertEqual(json.loads(args[args.index("--data") + 1]),
                         {"commitId": "a" * 40, "clearCache": "do_not_clear"})
        self.assertEqual(f.output.read_text(), "deploy_started_at=" + START + "\ndeploy_id=dep-synthetic\n")

    def test_wrong_branch_stops_before_dispatch(self):
        f = self.fixture(overrides={"GITHUB_REF": "refs/heads/main"})
        result = f.run("Enforce production branch")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(f.calls(), [])

    def test_old_or_equal_instance_does_not_pass(self):
        for stamp in ("2026-10-23T23:59:59Z", START):
            with self.subTest(stamp=stamp):
                f = self.fixture(response={"health": {"body": {"started_at": stamp}, "code": "200"}})
                result = f.run(HEALTH)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(len(f.calls("curl")), 18)

    def test_new_instance_failed_readiness_stops_immediately(self):
        f = self.fixture(response={"health": {"body": {"started_at": NEW,
            "index_blocks_failed": ["synthetic-index"]}, "code": "503"}})
        result = f.run(HEALTH)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("HTTP 503", result.stderr)
        self.assertIn("synthetic-index", result.stderr)
        self.assertEqual(len(f.calls("curl")), 1)

    def test_new_ready_instance_passes_workflow_gate(self):
        f = self.fixture()
        result = f.run(HEALTH)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(f.calls("curl")), 1)

    def test_unusable_readiness_never_passes(self):
        cases = [{"body": {}, "code": "200"},
                 {"body": {"started_at": "invalid"}, "code": "200"},
                 {"body": "not json", "code": "200"},
                 {"body": "", "code": "000", "exit": 7}]
        for health in cases:
            with self.subTest(health=health):
                f = self.fixture(response={"health": health})
                result = f.run(HEALTH)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(len(f.calls("curl")), 18)

    def test_lost_dispatch_acknowledgment_has_no_automatic_retry(self):
        f = self.fixture(response={"post": {"body": "", "exit": 28}})
        result = f.run(TRIGGER)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(f.calls("curl")), 1)
        self.assertNotIn("deploy_id=", f.output.read_text())

    def test_failed_canceled_or_unresolved_deploy_is_not_redispatched(self):
        for status in ("build_failed", "canceled", "build_in_progress"):
            with self.subTest(status=status):
                f = self.fixture(response={"poll": {"body": {"status": status}}})
                result = f.run(WAIT)
                self.assertNotEqual(result.returncode, 0)
                calls = f.calls("curl")
                self.assertEqual(len(calls), 40 if status == "build_in_progress" else 1)
                for call in calls:
                    args = call["args"]
                    self.assertEqual(args[args.index("--request") + 1], "GET")
                    self.assertTrue(args[args.index("--url") + 1].endswith("/dep-synthetic"))

    def test_queued_reply_is_found_by_commit_and_time_without_a_second_post(self):
        listing = [
            {"deploy": {"id": "dep-other-commit", "commit": {"id": "b" * 40}, "createdAt": "2026-10-24T00:00:02Z"}},
            {"deploy": {"id": "dep-earlier-same", "commit": {"id": "a" * 40}, "createdAt": "2026-10-23T23:50:00Z"}},
            {"deploy": {"id": "dep-queued-ours", "commit": {"id": "a" * 40}, "createdAt": "2026-10-24T00:00:01Z"}},
        ]
        f = self.fixture(response={"post": {"body": {}, "exit": 0}, "list": {"body": listing}})
        result = f.run(TRIGGER)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(f.output.read_text(), "deploy_started_at=" + START + "\ndeploy_id=dep-queued-ours\n")
        methods = [c["args"][c["args"].index("--request") + 1] for c in f.calls("curl")]
        self.assertEqual(methods, ["POST", "GET"])          # one POST only, then a lookup

    def test_queued_reply_with_no_matching_deploy_fails_after_six_lookups(self):
        stale = [{"deploy": {"id": "dep-old", "commit": {"id": "a" * 40}, "createdAt": "2026-10-23T23:00:00Z"}}]
        f = self.fixture(response={"post": {"body": {}, "exit": 0}, "list": {"body": stale}})
        result = f.run(TRIGGER)
        self.assertNotEqual(result.returncode, 0)
        methods = [c["args"][c["args"].index("--request") + 1] for c in f.calls("curl")]
        self.assertEqual(methods, ["POST"] + ["GET"] * 6)
        self.assertEqual(len(f.calls("sleep")), 5)
        self.assertNotIn("deploy_id=", f.output.read_text())

    def test_new_instance_on_another_commit_never_passes(self):
        # Another commit's instance can answer during the swap (a deploy queued
        # ahead of ours): not ours yet, so the gate keeps polling, then fails.
        for release in ({"commit": "b" * 40}, {"commit": None, "source": None}, None):
            with self.subTest(release=release):
                body = {"started_at": NEW}
                if release is not None:
                    body["release"] = release
                f = self.fixture(response={"health": {"body": body, "code": "200"}})
                result = f.run(HEALTH)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(len(f.calls("curl")), 18)
                self.assertIn("another commit; waiting for ours", result.stdout)

    def test_another_commit_then_ours_passes(self):
        other = {"body": {"started_at": NEW, "release": {"commit": "b" * 40}}, "code": "200"}
        ours = {"body": {"started_at": NEW, "release": {"commit": "a" * 40}}, "code": "200"}
        f = self.fixture(response={"health_sequence": [other, other, ours]})
        result = f.run(HEALTH)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(f.calls("curl")), 3)
        self.assertEqual(len(f.calls("sleep")), 2)

    def test_wrong_commit_timeout_says_so(self):
        other = {"body": {"started_at": NEW, "release": {"commit": "b" * 40}}, "code": "200"}
        f = self.fixture(response={"health": other})
        result = f.run(HEALTH)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("never on " + "a" * 40, result.stderr)

    def test_a_failing_lookup_is_retried_not_fatal(self):
        f = self.fixture(response={"post": {"body": {}, "exit": 0}, "list": {"body": "busy", "exit": 22}})
        result = f.run(TRIGGER)
        self.assertNotEqual(result.returncode, 0)
        methods = [c["args"][c["args"].index("--request") + 1] for c in f.calls("curl")]
        self.assertEqual(methods, ["POST"] + ["GET"] * 6)    # six lookups despite failures, one POST
        self.assertIn("Deploy lookup 1 failed; retrying.", result.stderr)
        self.assertNotIn("deploy_id=", f.output.read_text())

    def test_www_on_this_release_passes_at_once(self):
        f = self.fixture(response={"health": {"body": {"commit": "a" * 40, "ref": "release/production"}, "code": "200"}})
        result = f.run(WWW)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(f.calls("curl")), 1)
        self.assertIn("https://www.invalid/version.json", f.calls("curl")[0]["args"])

    def test_www_built_from_another_branch_fails_after_eight_answers(self):
        f = self.fixture(response={"health": {"body": {"commit": "b" * 40, "ref": "main"}, "code": "200"}})
        result = f.run(WWW)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(f.calls("curl")), 8)
        self.assertIn("came from main", result.stderr)
        self.assertIn("The backend is live on " + "a" * 40, result.stderr)

    def test_a_promoted_preview_that_is_replaced_does_not_fail_the_release(self):
        preview = {"body": {"commit": "b" * 40, "ref": "main"}, "code": "200"}
        ours = {"body": {"commit": "a" * 40, "ref": "release/production"}, "code": "200"}
        f = self.fixture(response={"health_sequence": [preview] * 5 + [ours]})
        result = f.run(WWW)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(f.calls("curl")), 6)

    def test_wrong_branch_must_be_eight_in_a_row(self):
        wrong = {"body": {"commit": "b" * 40, "ref": "main"}, "code": "200"}
        building = {"body": "<!doctype html>", "code": "200"}
        ours = {"body": {"commit": "a" * 40, "ref": "release/production"}, "code": "200"}
        f = self.fixture(response={"health_sequence": [wrong] * 5 + [building] + [wrong] * 5 + [ours]})
        result = f.run(WWW)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(f.calls("curl")), 12)

    def test_curl_failures_and_a_helper_crash_keep_waiting(self):
        down = {"body": "", "code": "000", "exit": 28}
        crash = {"body": '{"commit": "a"}', "code": "200"}          # unusable: helper says not yet
        ours = {"body": {"commit": "a" * 40, "ref": "release/production"}, "code": "200"}
        f = self.fixture(response={"health_sequence": [down, down, crash, ours]})
        result = f.run(WWW)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(f.calls("curl")), 4)
        args = f.calls("curl")[0]["args"]
        self.assertEqual(args[args.index("--max-time") + 1], "10")
        self.assertIn("--location", args)

    def test_an_unusable_frontend_url_fails_at_once(self):
        for value in ("/", " ", "http://www.invalid", "https://www.invalid/path"):
            with self.subTest(value=value):
                f = self.fixture(overrides={"FRONTEND_URL": value})
                result = f.run(WWW)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(f.calls("curl"), [])
                self.assertIn("must be an https:// origin", result.stderr)

    def test_frontend_url_with_a_trailing_slash(self):
        f = self.fixture(response={"health": {"body": {"commit": "a" * 40, "ref": "release/production"}, "code": "200"}},
                         overrides={"FRONTEND_URL": "https://www.invalid/"})
        result = f.run(WWW)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("https://www.invalid/version.json", f.calls("curl")[0]["args"])

    def test_www_waits_for_vercel_then_passes(self):
        old = {"body": {"commit": "b" * 40, "ref": "release/production"}, "code": "200"}
        new = {"body": {"commit": "a" * 40, "ref": "release/production"}, "code": "200"}
        f = self.fixture(response={"health_sequence": [old, {"body": "<!doctype html>", "code": "200"}, new]})
        result = f.run(WWW)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(f.calls("curl")), 3)
        self.assertEqual(len(f.calls("sleep")), 2)

    def test_www_that_never_updates_times_out(self):
        f = self.fixture(response={"health": {"body": {"commit": "b" * 40, "ref": "release/production"}, "code": "200"}})
        result = f.run(WWW)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(f.calls("curl")), 40)
        self.assertEqual(len(f.calls("sleep")), 39)
        self.assertIn("never served", result.stderr)

    def test_health_step_is_required_and_guard_precedes_dispatch(self):
        steps = production_steps()
        metadata = steps[HEALTH][0].split("        run: |", 1)[0]
        self.assertNotIn("        if:", metadata)
        trigger = steps[TRIGGER][1]
        self.assertLess(trigger.index("PRODUCTION_HEALTH_URL variable is required"),
                        trigger.index("deploy_started_at="))
        self.assertLess(trigger.index("deploy_started_at="), trigger.index("--request POST"))
        gate_d = WORKFLOW.read_text().split("\n  production:\n", 1)[0]
        self.assertNotIn("PRODUCTION_HEALTH_URL variable is required", gate_d)


if __name__ == "__main__":
    unittest.main(verbosity=2)
