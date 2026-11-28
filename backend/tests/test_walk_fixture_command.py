"""Contract of the lead's standalone command. All HTTP here terminates in memory."""
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import httpx
import pytest

ORIGIN = "https://equinesync-api-app-development.onrender.com"
SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "walk_fixtures.py"
BARN = "barn_12345678ab"
SECOND = "barn_09876543cd"
OWNER = "7a24c22b-142e-44ec-a86b-0cdfeace2392"
HORSE = "d65c7358-0a5d-4bb6-b1d4-f30f4889dc42"
HORSE_NAME = "Walk fixture Horse"
OWNER_NAME = "Walk fixture Owner"


def execute(args, directory, env, handler):
    from scripts import walk_fixtures
    return walk_fixtures.main([*args, "--output-dir", str(directory)], environ=env,
                              transport=httpx.MockTransport(handler))


def _fresh_worker(pipe, args, directory, env):
    def remote(request):
        pipe.send(("http", request.method, str(request.url), dict(request.headers), request.content))
        response = pipe.recv()
        if response is None:
            raise httpx.ReadTimeout("Synthetic lost response", request=request)
        return httpx.Response(response[0], content=response[1])
    try:
        pipe.send(("done", execute(args, directory, env, remote)))
    finally:
        pipe.close()


def fresh_process(args, directory, env, handler, *, kill_at=None):
    # The simulated API lives in the parent. Only the CLI process restarts.
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe()
    worker = context.Process(target=_fresh_worker, args=(child, args, directory, env))
    worker.start()
    child.close()
    try:
        while parent.poll(20):
            message = parent.recv()
            if message[0] == "done":
                worker.join(5)
                assert worker.exitcode == 0
                return message[1]
            _, method, url, headers, body = message
            try:
                reply = handler(httpx.Request(method, url, headers=headers, content=body))
                if kill_at and method == "POST" and url == ORIGIN + kill_at:
                    worker.kill()  # withhold the response; no child finally/except block can run
                    worker.join(5)
                    assert worker.exitcode is not None and worker.exitcode < 0
                    return
                parent.send((reply.status_code, reply.content))
            except httpx.TimeoutException:
                parent.send(None)
        pytest.fail("The isolated fixture process did not finish")
    finally:
        parent.close()
        if worker.is_alive():
            worker.terminate()
        worker.join(5)


def config(**more):
    return {"WALK_FIXTURE_BARN_ID": BARN, "WALK_FIXTURE_SECOND_BARN_ID": SECOND,
            "WALK_FIXTURE_ALLOWED_EMAIL_DOMAINS": "example.com", "WALK_FIXTURE_APPROVED_OPERATIONS": "horse", **more}


def read_rows(directory):
    return json.loads((directory / "walk-fixtures.json").read_text())["fixtures"]


def case(directory, key):
    return next(r for r in read_rows(directory) if r["case"] == key)


class OwnerAPI:
    def __init__(self):
        self.token = uuid4().hex
        self.actor = {"id": OWNER, "full_name": OWNER_NAME, "barn_id": BARN, "home_barn_id": BARN,
                      "role": "horse_owner", "minor_status": "adult"}
        self.horse = {"id": HORSE, "owner_id": OWNER, "name": HORSE_NAME, "barn_id": BARN}
        self.horses = []
        self.seen = []
        self.requests = []
        self.error = None
        self.lost = False

    def handle(self, request):
        method, path = request.method, request.url.path
        self.seen.append((method, path))
        assert str(request.url).startswith(ORIGIN + "/api/")
        assert request.headers["authorization"] == "Bearer " + self.token
        if path == "/api/auth/me":
            return httpx.Response(200, json=self.actor)
        if path == "/api/horses" and method == "GET":
            if self.error:
                return self.error
            return httpx.Response(200, json=self.horses)
        if path == "/api/horses" and method == "POST":
            self.requests.append((request.headers.get("X-Editor-Request-ID"), json.loads(request.content)))
            if not self.horses:
                self.horses.append(dict(self.horse))
            if self.lost:
                raise httpx.ReadTimeout("reply lost", request=request)
            return httpx.Response(200, json=self.horse)
        if path.startswith("/api/quick-add-receipts/quick_add_horse/"):
            return httpx.Response(200, json={"state": "completed", "result": {"id": HORSE}})
        if path == "/api/horses/" + HORSE:
            return httpx.Response(200, json=self.horse)
        pytest.fail("Unexpected request method or path")

    def run(self, args, directory):
        return execute(args, directory, config(WALK_FIXTURE_OWNER_TOKEN=self.token), self.handle)


def test_operator_can_find_one_standalone_fixture_command_and_its_three_modes():
    scripts = {p.name for p in SCRIPT.parent.glob("*.py")}
    assert "walk_fixtures.py" in scripts
    result = subprocess.run([sys.executable, str(SCRIPT), "--help"], env={"PATH": os.defpath}, capture_output=True, text=True)
    assert result.returncode == 0
    assert all(word in result.stdout for word in ("--apply", "--list", "dry"))


@pytest.mark.parametrize("url", [
    "https://api.equine-sync.com", "https://unapproved.invalid",
    ORIGIN + ".invalid", ORIGIN + "@unapproved.invalid", "https://user@" + ORIGIN[8:],
    ORIGIN.replace("https://", "http://"), ORIGIN + ":8080", ORIGIN + "/api/extra", ORIGIN + "?key=value",
    ORIGIN + "#extra", " " + ORIGIN, ORIGIN + "\n", "https://127.0.0.1", "",
], ids=["production", "unknown", "suffix", "destination-userinfo", "userinfo", "scheme", "port", "path",
        "query", "fragment", "space", "newline", "local", "empty"])
def test_refuses_noncanonical_target_before_any_request(url, tmp_path):
    calls = []
    status = execute(["--base-url", url, "--apply"], tmp_path, config(WALK_FIXTURE_OWNER_TOKEN=uuid4().hex),
                     lambda r: calls.append(r) or httpx.Response(500))
    assert calls == []
    assert status == 2


def test_default_plan_with_all_credentials_makes_zero_http_requests(tmp_path, capsys):
    env = config()
    for actor in ("CHANGE", "CLOSE", "MEMBER", "OWNER", "GROOM", "REFERRER", "TRAINER"):
        for field in ("TOKEN", "EMAIL", "PASSWORD"):
            env[f"WALK_FIXTURE_{actor}_{field}"] = uuid4().hex + ("@example.com" if field == "EMAIL" else "")
    calls = []
    result = execute([], tmp_path, env, lambda r: calls.append(r) or httpx.Response(500))
    assert calls == []
    assert result == 0
    output = capsys.readouterr().out
    assert HORSE_NAME in output and "dry run" in output.lower()


def test_list_uses_only_existing_sessions_and_pure_reads(tmp_path):
    api = OwnerAPI()
    api.horses.append(api.horse)
    api.run(["--list"], tmp_path)
    assert set(api.seen) <= {("GET", "/api/auth/me"), ("GET", "/api/horses"), ("GET", "/api/horses/" + HORSE)}
    assert case(tmp_path, "owned-horse")["id"] == HORSE
    calls = []
    execute(["--list"], tmp_path, config(WALK_FIXTURE_OWNER_EMAIL=uuid4().hex + "@example.com", WALK_FIXTURE_OWNER_PASSWORD=uuid4().hex),
            lambda r: calls.append(r) or httpx.Response(500))
    assert calls == []


def test_apply_discovers_before_create_and_rerun_creates_nothing(tmp_path):
    api = OwnerAPI()
    api.run(["--apply"], tmp_path)
    assert len(api.requests) == 1
    assert api.seen.index(("GET", "/api/horses")) < api.seen.index(("POST", "/api/horses"))
    assert api.requests[0][0] and api.requests[0][1] == {"name": HORSE_NAME}
    assert case(tmp_path, "owned-horse")["id"] == HORSE
    api.run(["--apply"], tmp_path)
    assert len(api.requests) == 1
    assert case(tmp_path, "owned-horse")["status"] == "already there"


def test_lost_reply_and_fresh_process_keep_same_quick_add_identity(tmp_path):
    api = OwnerAPI()
    api.lost = True
    settled = False
    receipts = []

    def handle(request):
        if "/quick-add-receipts/" in request.url.path:
            receipts.append(request.url.path.rsplit("/", 1)[-1])
            if not settled:
                return httpx.Response(200, json={"state": "pending"})
        if request.url.path == "/api/horses" and request.method == "GET":
            return httpx.Response(200, json=[])  # list has not caught up
        return api.handle(request)

    env = config(WALK_FIXTURE_OWNER_TOKEN=api.token)
    fresh_process(["--apply"], tmp_path, env, handle)
    assert len(api.requests) == 1
    key = api.requests[0][0]
    assert key and receipts == [key]
    assert case(tmp_path, "owned-horse")["id"] is None
    settled = True
    fresh_process(["--apply"], tmp_path, env, handle)
    assert receipts[-1] == key and len(receipts) >= 2
    assert all(posted_key == key for posted_key, _ in api.requests)
    assert case(tmp_path, "owned-horse")["id"] == HORSE


@pytest.mark.parametrize("state", ["wrong-owner", "duplicate", "wrong-barn", "truncated", "failed", "unreadable", "unknown-age", "wrong-actor"])
def test_uncertain_identity_or_horse_discovery_cannot_create_or_claim_a_horse(state, tmp_path):
    api = OwnerAPI()
    if state == "wrong-owner":
        api.horses = [dict(api.horse, owner_id=str(uuid4()))]
    elif state == "duplicate":
        api.horses = [api.horse, dict(api.horse, id=str(uuid4()))]
    elif state == "wrong-barn":
        api.actor["barn_id"] = SECOND
    elif state == "truncated":
        api.horses = [dict(api.horse, id=str(uuid4()), name="Another horse") for _ in range(500)]
    elif state == "failed":
        api.error = httpx.Response(503)
    elif state == "unreadable":
        api.error = httpx.Response(200, json={"missing": []})
    elif state == "unknown-age":
        api.actor["minor_status"] = "unknown"
    elif state == "wrong-actor":
        api.actor["full_name"] = "Another owner"
    api.run(["--apply"], tmp_path)
    assert not api.requests
    assert not case(tmp_path, "owned-horse")["id"]


def test_untrusted_response_fields_do_not_reach_the_roster_terminal_or_manifest(tmp_path, capsys):
    api = OwnerAPI()
    secret = uuid4().hex
    address = uuid4().hex + chr(64) + "example.invalid"
    api.actor.update(email=address, refresh_token=secret)
    api.horses = [dict(api.horse, id="bad|" + address, notes=secret)]
    api.run(["--list"], tmp_path)
    original = (tmp_path / "walk-fixtures.md").read_text() + (tmp_path / "walk-fixtures.json").read_text()
    assert not case(tmp_path, "owned-horse")["id"]
    api.error = httpx.Response(409, json={"detail": secret + address})
    api.run(["--apply"], tmp_path)
    capture = capsys.readouterr()
    artifacts = (tmp_path / "walk-fixtures.md").read_text() + (tmp_path / "walk-fixtures.json").read_text()
    assert all(value not in original + artifacts + capture.out + capture.err for value in [secret, address, api.token])
    assert not case(tmp_path, "owned-horse")["id"]
    for row in read_rows(tmp_path):
        assert set(row) == {"case", "name", "purpose", "id", "status"}
        assert row["name"].startswith("Walk fixture ")
        assert row["purpose"] in artifacts


def test_redirects_and_environment_proxies_cannot_receive_fixture_requests(tmp_path, monkeypatch):
    real_client = httpx.Client
    options = []
    def inspect_client(*args, **kwargs):
        options.append((kwargs.get("trust_env"), kwargs.get("follow_redirects", False)))
        return real_client(*args, **kwargs)
    monkeypatch.setattr(httpx, "Client", inspect_client)
    monkeypatch.setenv("HTTPS_PROXY", "http://unapproved.invalid")
    seen = []
    def redirect(request):
        seen.append(request.url.host)
        return httpx.Response(307, headers={"Location": "https://unapproved.invalid/sink"})
    execute(["--list"], tmp_path, config(WALK_FIXTURE_OWNER_TOKEN=uuid4().hex), redirect)
    assert seen == ["equinesync-api-app-development.onrender.com"]
    assert options and all(o == (False, False) for o in options)


@pytest.mark.parametrize("status", ["quick_add_pending", "quick_add_mismatch"])
def test_unconfirmed_or_mismatched_quick_add_never_claims_another_result(status, tmp_path):
    api = OwnerAPI()

    def handle(request):
        if request.method == "POST":
            return httpx.Response(409, json={"detail": {"code": status}})
        if "/quick-add-receipts/" in request.url.path:
            return httpx.Response(200, json={"state": "pending" if status == "quick_add_pending" else "completed",
                                             "result": {"id": HORSE}})
        return api.handle(request)

    execute(["--apply"], tmp_path, config(WALK_FIXTURE_OWNER_TOKEN=api.token), handle)
    assert case(tmp_path, "owned-horse")["id"] is None


def test_interrupted_signup_is_held_on_restart_even_when_login_is_still_refused(tmp_path):
    import http.client

    actor = "CHANGE"
    password = uuid4().hex
    address = uuid4().hex + "@example.com"
    env = config(WALK_FIXTURE_CHANGE_EMAIL=address, WALK_FIXTURE_CHANGE_PASSWORD=password)
    posted = []

    def unavailable(request):
        path = request.url.path
        if path == "/api/auth/login":
            return httpx.Response(http.client.UNAUTHORIZED, json={"detail": "Invalid credentials"})
        if path == "/api/auth/signup":
            posted.append(path)
            return httpx.Response(503)
        pytest.fail("Unexpected request")

    fresh_process(["--apply"], tmp_path, env, unavailable)
    assert posted == []
    env.update(WALK_FIXTURE_NEW_ACTORS=actor, WALK_FIXTURE_APPROVED_OPERATIONS="signup")
    fresh_process(["--apply"], tmp_path, env, unavailable, kill_at="/api/auth/signup")
    assert len(posted) == 1
    fresh_process(["--apply"], tmp_path, env, unavailable)
    assert len(posted) == 1
    assert case(tmp_path, "change-account")["id"] is None
    assert all(address not in p.read_text() and password not in p.read_text()
               for p in tmp_path.iterdir() if p.is_file())
