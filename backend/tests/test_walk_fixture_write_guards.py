"""Read-only inventory and explicit authorization at the fixture's write boundaries."""
import logging
from uuid import uuid4

import httpx
import pytest

from .test_walk_fixture_command import BARN, SECOND, OwnerAPI, case, config, execute


def test_list_with_missing_horse_never_posts_quick_add(tmp_path):
    api = OwnerAPI()
    api.run(["--list"], tmp_path)
    assert ("GET", "/api/horses") in api.seen
    assert not api.requests
    assert not case(tmp_path, "owned-horse")["id"]


def test_nominating_new_identity_does_not_authorize_signup_delivery(tmp_path):
    calls = []
    def route(request):
        calls.append(request.url.path)
        return httpx.Response(401, json={"detail": "Invalid credentials"})
    env = config(WALK_FIXTURE_NEW_ACTORS="CHANGE", WALK_FIXTURE_CHANGE_EMAIL=uuid4().hex + "@example.com",
                 WALK_FIXTURE_CHANGE_PASSWORD=uuid4().hex)
    execute(["--apply"], tmp_path, env, route)
    assert calls == ["/api/auth/login"]
    assert not case(tmp_path, "change-account")["id"]


@pytest.mark.parametrize("field", ["id", "barn_id", "role", "email", "full_name", "status"])
def test_verified_invitation_must_match_recipient_and_scoped_invite(field, tmp_path, caplog, capsys):
    caplog.set_level(logging.INFO, logger="httpx")
    recipient = uuid4().hex + "@example.com"
    secret, password = uuid4().hex, uuid4().hex
    invite = {"id": str(uuid4()), "barn_id": BARN, "role": "groom", "email": recipient,
              "full_name": "Walk fixture Groom", "status": "pending"}
    replacement = {"id": str(uuid4()), "barn_id": SECOND, "role": "trainer", "email": uuid4().hex + "@example.com",
                   "full_name": "Walk fixture Someone else", "status": "expired"}[field]
    env = config(WALK_FIXTURE_APPROVED_OPERATIONS="accept", WALK_FIXTURE_NEW_ACTORS="GROOM",
                 WALK_FIXTURE_GROOM_EMAIL=recipient, WALK_FIXTURE_GROOM_PASSWORD=password,
                 WALK_FIXTURE_BARN_TOKEN=uuid4().hex, WALK_FIXTURE_GROOM_BARN_INVITE_TOKEN=secret)
    calls = []
    def route(request):
        path = request.url.path
        calls.append((request.method, path))
        if path == "/api/auth/login":
            return httpx.Response(401, json={"detail": "Invalid credentials"})
        if path == "/api/auth/me":
            return httpx.Response(200, json={"id": str(uuid4()), "role": "barn_manager", "barn_id": BARN})
        if path == "/api/invites":
            return httpx.Response(200, json=[invite])
        if path == "/api/invites/verify":
            return httpx.Response(200, json={**invite, field: replacement})
        return httpx.Response(409)

    execute(["--apply"], tmp_path, env, route)
    captured = capsys.readouterr()
    exposed = secret in (captured.out + captured.err + caplog.text)
    caplog.clear()
    assert not exposed, "The synthetic invitation token appeared in command output"
    assert ("GET", "/api/invites/verify") in calls
    assert ("POST", "/api/invites/accept") not in calls
    assert case(tmp_path, "groom")["id"] is None
