"""FF-44-R006: the scheduled readiness probe (scripts/readiness_probe.py).

Pins the 28 Oct 2026 incident shape: liveness 200 while readiness is 503
"database unreachable" must fail the probe, a single blip must not, and the
probe's output must never echo a response body.
"""
import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("readiness_probe", ROOT / "backend/scripts/readiness_probe.py")
probe_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(probe_mod)

BASE = "https://api.example.test"
READY = {"status": "ok", "database": "connected", "started_at": "2026-10-28T12:50:40.385036+00:00",
         "index_blocks_failed": [], "job_failures": {}}
STUCK = {"status": "degraded", "database": "unreachable", "started_at": "2026-10-25T10:41:13.339741+00:00",
         "index_blocks_failed": [], "job_failures": {}}


def scripted(responses):
    """A fetch that answers from a list of (live, (ready_status, ready_body)) per attempt."""
    calls = []
    queue = list(responses)

    def fetch(url, timeout):
        calls.append(url)
        if url.endswith(probe_mod.LIVE_PATH):
            return queue[0][0], {"status": "alive"} if queue[0][0] == 200 else None
        live, ready = queue.pop(0)
        return ready
    return fetch, calls


def run(argv, fetch):
    lines, sleeps = [], []
    code = probe_mod.main(argv, env={}, fetch=fetch, sleep=sleeps.append, out=lines.append)
    return code, lines, sleeps


@pytest.mark.parametrize("live,ready_status,body,verdict", [
    (200, 200, READY, "ready"),
    (200, 503, STUCK, "stuck"),
    (200, None, None, "stuck"),           # readiness timed out while the process answers
    (200, 200, {"status": "degraded"}, "stuck"),
    (None, None, None, "down"),
    (502, 502, None, "down"),
])
def test_classify(live, ready_status, body, verdict):
    assert probe_mod.classify(live, ready_status, body) == verdict


def test_incident_shape_fails_with_restart_hint():
    fetch, calls = scripted([(200, (503, STUCK)), (200, (503, STUCK))])
    code, lines, sleeps = run(["--url", BASE], fetch)
    assert code == 1
    assert sleeps == [probe_mod.DEFAULT_GAP]
    assert len(calls) == 4
    assert "stuck" in lines[0] and "database=unreachable" in lines[0]
    assert lines[-1].startswith("NOT READY: https://api.example.test: stuck")
    assert probe_mod.HINT_STALE_DATABASE in lines[-1]
    assert probe_mod.HINT_INDEX_BLOCK not in lines[-1]


def test_stuck_then_down_keeps_the_stale_database_hint():
    fetch, _ = scripted([(200, (503, STUCK)), (None, (None, None))])
    code, lines, _ = run(["--url", BASE], fetch)
    assert code == 1
    assert lines[-1].startswith("NOT READY: https://api.example.test: down")
    assert "(earlier attempt: " + probe_mod.HINT_STALE_DATABASE in lines[-1]


def test_failed_index_block_is_not_told_to_restart():
    blocked = dict(READY, status="degraded", index_blocks_failed=["horses_indexes"])
    fetch, _ = scripted([(200, (503, blocked)), (200, (503, blocked))])
    code, lines, _ = run(["--url", BASE], fetch)
    assert code == 1
    assert probe_mod.HINT_INDEX_BLOCK in lines[-1]
    assert probe_mod.HINT_STALE_DATABASE not in lines[-1]
    assert "database=connected" in lines[0] and "index_blocks_failed=1" in lines[0]


def test_single_blip_passes_and_stops_early():
    fetch, calls = scripted([(200, (503, STUCK)), (200, (200, READY))])
    code, lines, sleeps = run(["--url", BASE], fetch)
    assert code == 0
    assert sleeps == [probe_mod.DEFAULT_GAP] and len(calls) == 4
    assert lines[-1] == "all ready"


def test_ready_first_time_makes_no_second_attempt():
    fetch, calls = scripted([(200, (200, READY))])
    code, _, sleeps = run(["--url", BASE], fetch)
    assert code == 0 and sleeps == [] and len(calls) == 2


def test_down_fails_without_restart_hint():
    fetch, _ = scripted([(None, (None, None)), (None, (None, None))])
    code, lines, _ = run(["--url", BASE], fetch)
    assert code == 1
    assert lines[-1] == "NOT READY: https://api.example.test: down"


def test_every_url_is_probed_and_any_failure_fails():
    answers = {"https://a.example.test": (200, READY), "https://b.example.test": (503, STUCK)}

    def fetch(url, timeout):
        base, _, path = url.partition("/api/")
        if path == "health/live":
            return 200, {"status": "alive"}
        return answers[base]
    code, lines, _ = run(["--url", "https://a.example.test", "--url", "https://b.example.test"], fetch)
    assert code == 1
    assert "https://b.example.test: stuck" in lines[-1]
    assert "https://a.example.test" not in lines[-1]


def test_urls_from_environment():
    fetch, _ = scripted([(200, (200, READY))])
    code = probe_mod.main([], env={"PROBE_URLS": BASE + "/"}, fetch=fetch,
                          sleep=lambda s: None, out=lambda s: None)
    assert code == 0


@pytest.mark.parametrize("url", [
    "http://api.example.test",                 # not https
    "https://api.example.test/api/health",     # a path
    "https://api.example.test?token=x",        # a query
    "https://user:pw@api.example.test",        # credentials
])
def test_refuses_anything_but_an_https_origin(url):
    with pytest.raises(SystemExit):
        probe_mod.main(["--url", url], env={}, fetch=lambda u, t: (200, READY))


def test_no_url_refused():
    with pytest.raises(SystemExit):
        probe_mod.main([], env={}, fetch=lambda u, t: (200, READY))


def test_output_never_echoes_unexpected_values():
    hostile = {"status": "degraded", "database": "mongodb+srv://user:hunter2@host",
               "started_at": "hunter2", "index_blocks_failed": "hunter2",
               "job_failures": "hunter2", "secret": "hunter2"}
    fetch, _ = scripted([(200, (503, hostile)), (200, (503, hostile))])
    code, lines, _ = run(["--url", BASE], fetch)
    assert code == 1
    text = "\n".join(lines)
    assert "hunter2" not in text and "mongodb" not in text
    assert "database=- started_at=- index_blocks_failed=- failing_jobs=-" in text


class _Handler(BaseHTTPRequestHandler):
    routes = {}

    def do_GET(self):
        status, body = self.routes[self.path]
        payload = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


@pytest.fixture
def server():
    httpd = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def test_fetch_reads_a_503_body(server):
    _Handler.routes = {"/ready": (503, STUCK), "/ok": (200, READY), "/html": (200, b"<html>")}
    assert probe_mod.fetch(server + "/ready", 5) == (503, STUCK)
    assert probe_mod.fetch(server + "/ok", 5) == (200, READY)
    assert probe_mod.fetch(server + "/html", 5) == (200, None)


def test_fetch_reports_no_answer():
    assert probe_mod.fetch("http://127.0.0.1:9/nothing", 2) == (None, None)


def test_fetch_keeps_the_status_when_the_error_body_read_fails(monkeypatch):
    # A blip while reading a 503 body must not crash the probe (and skip the retry).
    class _Error(probe_mod.urllib.error.HTTPError):
        def read(self, *args):
            raise TimeoutError("read timed out")

    def urlopen(request, timeout):
        raise _Error(request.full_url, 503, "Service Unavailable", {}, None)

    monkeypatch.setattr(probe_mod.urllib.request, "urlopen", urlopen)
    assert probe_mod.fetch(BASE + probe_mod.READY_PATH, 5) == (503, None)


def test_timeout_outlasts_the_readiness_wait():
    # Readiness waits out Motor's 30 s server selection before answering 503.
    assert probe_mod.DEFAULT_TIMEOUT > 30


def test_ready_word_matches_the_api():
    # classify() treats only status "ok" as ready; the API must still say exactly that.
    source = (ROOT / "backend/routes/system.py").read_text(encoding="utf-8")
    assert '"status": "ok" if db_ok else "degraded"' in source
    assert '"database": "connected" if db_ok else "unreachable"' in source


def _workflow():
    return (ROOT / ".github/workflows/readiness-probe.yml").read_text(encoding="utf-8")


def test_workflow_probes_production_on_a_schedule_with_read_only_permissions():
    workflow = _workflow()
    assert "schedule:" in workflow and "cron: '7,37 * * * *'" in workflow
    assert "PROBE_URLS: https://api.equine-sync.com\n" in workflow
    assert "permissions:\n  contents: read" in workflow
    assert "secrets." not in workflow
    assert "python backend/scripts/readiness_probe.py\n" in workflow  # defaults, no overrides
    # The sparse checkout must fetch the script the job runs, or every run fails falsely.
    assert "sparse-checkout: backend/scripts/readiness_probe.py\n" in workflow
    assert (ROOT / "backend/scripts/readiness_probe.py").is_file()


def test_workflow_timeout_covers_the_worst_case():
    import re as _re
    workflow = _workflow()
    urls = _re.search(r"PROBE_URLS: (.+)\n", workflow).group(1).split()
    minutes = int(_re.search(r"timeout-minutes: (\d+)", workflow).group(1))
    per_url = (probe_mod.DEFAULT_ATTEMPTS * 2 * probe_mod.DEFAULT_TIMEOUT
               + (probe_mod.DEFAULT_ATTEMPTS - 1) * probe_mod.DEFAULT_GAP)
    frontend = 2 * (probe_mod.FRONTEND_ATTEMPTS * probe_mod.FRONTEND_TIMEOUT       # www and the git-main preview
                    + (probe_mod.FRONTEND_ATTEMPTS - 1) * probe_mod.FRONTEND_GAP)
    setup = 90  # checkout + setup-python + the release/production read, generously
    assert len(urls) * per_url + frontend + setup < minutes * 60


# ── frontend release identity (FF-44-R001, 31 Oct 2026) ──────────────────

from datetime import datetime, timedelta, timezone

WWW, PREVIEW, RELEASE = "1" * 40, "2" * 40, "3" * 40
NOW = datetime(2026, 10, 31, 12, 0, tzinfo=timezone.utc)
LONG_AGO = NOW - timedelta(hours=3)


def test_www_serving_the_preview_build_fails_even_if_it_matches_nothing_else():
    ok, message = probe_mod.check_frontend(PREVIEW, PREVIEW, RELEASE, LONG_AGO, NOW, False)
    assert not ok and "git-main preview" in message
    ok, _ = probe_mod.check_frontend(PREVIEW, PREVIEW, None, None, NOW, False)   # no release known
    assert not ok


def test_www_on_another_commit_fails_after_the_grace():
    ok, message = probe_mod.check_frontend(WWW, PREVIEW, RELEASE, LONG_AGO, NOW, False)
    assert not ok and WWW in message and RELEASE in message


def test_a_fresh_promotion_gets_twenty_minutes_to_build():
    ok, message = probe_mod.check_frontend(WWW, PREVIEW, RELEASE, NOW - timedelta(minutes=19), NOW, False)
    assert ok and message.startswith("pending")
    ok, _ = probe_mod.check_frontend(WWW, PREVIEW, RELEASE, NOW - timedelta(minutes=20), NOW, False)
    assert not ok


def test_www_on_release_passes():
    ok, message = probe_mod.check_frontend(RELEASE, PREVIEW, RELEASE, LONG_AGO, NOW, True)
    assert ok and "serves release/production" in message


def test_no_published_commit_warns_until_required():
    ok, message = probe_mod.check_frontend(None, PREVIEW, RELEASE, LONG_AGO, NOW, False)
    assert ok and message.startswith("WARN")
    ok, _ = probe_mod.check_frontend(None, PREVIEW, RELEASE, LONG_AGO, NOW, True)
    assert not ok


def test_www_preview_and_release_on_one_commit_passes():
    # A fast-forwarded release/production makes the git-main preview build the same commit.
    ok, message = probe_mod.check_frontend(RELEASE, RELEASE, RELEASE, LONG_AGO, NOW, True)
    assert ok and "serves release/production" in message


def test_a_build_from_another_branch_fails_on_its_own():
    ok, message = probe_mod.check_frontend(None, None, None, None, NOW, False, www_ref="main")
    assert not ok and "came from main" in message
    ok, _ = probe_mod.check_frontend(RELEASE, PREVIEW, RELEASE, LONG_AGO, NOW, True, www_ref="release/production")
    assert ok


def test_without_a_commit_time_there_is_no_grace():
    ok, _ = probe_mod.check_frontend(WWW, PREVIEW, RELEASE, None, NOW, False)
    assert not ok


def test_a_commit_time_slightly_ahead_counts_as_fresh():
    ok, message = probe_mod.check_frontend(WWW, PREVIEW, RELEASE, NOW + timedelta(minutes=2), NOW, False)
    assert ok and message.startswith("pending: release/production moved 0 min ago")


def test_unknown_release_head_only_warns():
    ok, message = probe_mod.check_frontend(WWW, None, None, None, NOW, True)
    assert ok and message.startswith("WARN")


@pytest.mark.parametrize("status,body,expected", [
    (200, {"commit": RELEASE, "ref": "release/production"}, (RELEASE, "release/production")),
    (200, None, (None, None)),                       # the SPA's index.html for a missing file
    (200, {"commit": "abc", "ref": "main; rm"}, (None, None)),
    (200, {"commit": None}, (None, None)),
    (404, {"commit": RELEASE}, (None, None)),
    (None, None, (None, None)),
])
def test_frontend_version_reads_only_a_json_commit_and_ref(status, body, expected):
    calls, sleeps = [], []

    def fetch(url, timeout):
        calls.append(url)
        return status, body
    assert probe_mod.frontend_version("https://www.example.test", fetch, sleep=sleeps.append) == expected
    retried = not (status == 200 and isinstance(body, dict))   # a JSON answer is final, even if unusable
    assert calls == ["https://www.example.test/version.json"] * (2 if retried else 1)
    assert sleeps == ([10] if retried else [])


def test_frontend_version_retries_one_transient_miss():
    answers = iter([(None, None), (200, {"commit": RELEASE})])
    assert probe_mod.frontend_version("https://www.example.test", lambda u, t: next(answers),
                                      sleep=lambda s: None)[0] == RELEASE


def _site_fetch(www, preview, www_ref=None):
    def fetch(url, timeout):
        if url.endswith(probe_mod.LIVE_PATH):
            return 200, {"status": "alive"}
        if url.endswith(probe_mod.READY_PATH):
            return 200, READY
        if url.startswith("https://www.example.test"):
            return 200, {"commit": www, "ref": www_ref} if www else None
        if url.startswith("https://preview.example.test"):
            return 200, {"commit": preview} if preview else None
        raise AssertionError(url)
    return fetch


def _run_frontend(fetch, env_extra=None):
    lines = []
    env = {"EXPECT_COMMIT": RELEASE, "EXPECT_COMMIT_AT": "2026-10-01T00:00:00Z", **(env_extra or {})}
    code = probe_mod.main(["--url", BASE, "--frontend", "https://www.example.test",
                           "--preview", "https://preview.example.test"],
                          env=env, fetch=fetch, sleep=lambda s: None, out=lines.append)
    return code, lines


def test_main_fails_when_www_serves_main():
    code, lines = _run_frontend(_site_fetch(PREVIEW, PREVIEW))
    assert code == 1 and "git-main preview" in lines[-1] and probe_mod.HINT_FRONTEND in lines[-1]


def test_main_fails_on_the_30_oct_shape_even_when_the_commit_matches():
    # Vercel built production from main: the published ref says so, whatever the commit.
    code, lines = _run_frontend(_site_fetch(RELEASE, PREVIEW, www_ref="main"))
    assert code == 1 and "came from main" in lines[-1]


def test_a_release_build_that_the_preview_shares_is_not_called_a_main_build():
    # release/production fast-forwarded to main's head and the release read failed this run.
    lines = []
    code = probe_mod.main(["--url", BASE, "--frontend", "https://www.example.test",
                           "--preview", "https://preview.example.test"], env={},
                          fetch=_site_fetch(PREVIEW, PREVIEW, www_ref="release/production"),
                          sleep=lambda s: None, out=lines.append)
    assert code == 0 and "WARN" in lines[-2]


def test_main_passes_when_www_serves_release():
    code, lines = _run_frontend(_site_fetch(RELEASE, PREVIEW))
    assert code == 0 and lines[-1] == "all ready"


def test_main_reads_the_frontend_from_the_environment():
    lines = []
    code = probe_mod.main(["--url", BASE], env={"FRONTEND_URL": "https://www.example.test",
                                                "PREVIEW_URL": "https://preview.example.test",
                                                "EXPECT_COMMIT": RELEASE, "EXPECT_COMMIT_AT": "2026-10-01T00:00:00Z"},
                          fetch=_site_fetch(WWW, PREVIEW), sleep=lambda s: None, out=lines.append)
    assert code == 1 and f"www serves {WWW}" in lines[-1]


def test_required_from_the_environment_fails_a_www_without_a_commit():
    lines = []
    code = probe_mod.main(["--url", BASE, "--frontend", "https://www.example.test"],
                          env={"FRONTEND_COMMIT_REQUIRED": "true", "EXPECT_COMMIT": RELEASE,
                               "EXPECT_COMMIT_AT": "2026-10-01T00:00:00Z"},
                          fetch=_site_fetch(None, None), sleep=lambda s: None, out=lines.append)
    assert code == 1 and "no recognisable commit" in lines[-1]


@pytest.mark.parametrize("flags", [["--frontend", "https://www.example.test/version.json"],
                                   ["--frontend", "https://www.example.test", "--preview", "http://preview.example.test"]])
def test_frontend_origins_are_validated_before_any_request(flags):
    calls = []

    def fetch(url, timeout):
        calls.append(url)
        return 200, READY
    with pytest.raises(SystemExit):
        probe_mod.main(["--url", BASE] + flags, env={}, fetch=fetch, sleep=lambda s: None, out=lambda s: None)
    assert calls == []


def test_workflow_compares_www_with_release_and_the_preview():
    workflow = _workflow()
    assert "FRONTEND_URL: https://www.equine-sync.com\n" in workflow
    assert "PREVIEW_URL: https://equine-sync-v5-git-main-equine-sync.vercel.app\n" in workflow
    assert "FRONTEND_COMMIT_REQUIRED: 'true'" in workflow     # since promotion 76 (FF-44-R001)
    assert 'gh api "repos/${GITHUB_REPOSITORY}/commits/release/production"' in workflow
    assert "GH_TOKEN: ${{ github.token }}" in workflow
    # A GitHub API problem never stops the backend probe, and only a well-formed answer is used.
    assert '2>/dev/null)" || out=""' in workflow
    assert '[[ "${sha}" =~ ^[0-9a-f]{40}$' in workflow
    assert workflow.index("EXPECT_COMMIT=") < workflow.index("python backend/scripts/readiness_probe.py")


def test_build_publishes_version_json():
    package = (ROOT / "frontend/package.json").read_text(encoding="utf-8")
    assert '"postbuild": "node scripts/write-version.js"' in package
    writer = (ROOT / "frontend/scripts/write-version.js").read_text(encoding="utf-8")
    assert "VERCEL_GIT_COMMIT_SHA" in writer and '"version.json"' in writer
    ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    build = ci[ci.index("  frontend-build:"):]
    assert build.index("run: npm run build") < build.index("json.load(open('build/version.json'))")
