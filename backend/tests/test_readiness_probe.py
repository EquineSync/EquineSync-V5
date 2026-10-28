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
    assert "alive but not ready" in lines[-1]


def test_single_blip_passes_and_stops_early():
    fetch, calls = scripted([(200, (503, STUCK)), (200, (200, READY))])
    code, lines, _ = run(["--url", BASE], fetch)
    assert code == 0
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


def test_timeout_outlasts_the_readiness_wait():
    # Readiness waits out Motor's 30 s server selection before answering 503.
    assert probe_mod.DEFAULT_TIMEOUT > 30


def test_workflow_probes_production_on_a_schedule_with_read_only_permissions():
    workflow = (ROOT / ".github/workflows/readiness-probe.yml").read_text(encoding="utf-8")
    assert "schedule:" in workflow and "cron: '*/10 * * * *'" in workflow
    assert "PROBE_URLS: https://api.equine-sync.com" in workflow
    assert "permissions:\n  contents: read" in workflow
    assert "secrets." not in workflow
    assert "python backend/scripts/readiness_probe.py" in workflow
