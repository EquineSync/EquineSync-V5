"""A completed signup survives loss of its first response."""
import json
from uuid import uuid4

import httpx

from .test_walk_fixture_command import case, config, fresh_process


def test_recovers_authenticated_identity_after_signup_reply_is_lost(tmp_path):
    email, password, token = uuid4().hex + "@example.com", uuid4().hex, uuid4().hex
    person_id = str(uuid4())
    person = {"id": person_id,
              "workspace": "private", "barn_id": "acct_owner_" + person_id[:8],
              "role": "horse_owner", "minor_status": "adult"}
    calls = []
    created = False

    def handle(request):
        nonlocal created
        path = request.url.path
        calls.append((request.method, path))
        if path == "/api/auth/login":
            if created and json.loads(request.content) == {"email": person["email"], "password": password}:
                return httpx.Response(200, json={"token": token})
            return httpx.Response(401, json={"detail": "Invalid credentials"})
        if path == "/api/auth/signup":
            body = json.loads(request.content)
            if body.get("password") != password or body.get("profile_type") != "horse_owner":
                return httpx.Response(422)
            person.update(email=body.get("email"), full_name=body.get("full_name"))
            created = True
            return httpx.Response(200, json={"token": token})
        if path == "/api/auth/me" and request.headers.get("Authorization") == "Bearer " + token:
            return httpx.Response(200, json=person)
        return httpx.Response(403)

    env = config(WALK_FIXTURE_NEW_ACTORS="CHANGE", WALK_FIXTURE_APPROVED_OPERATIONS="signup",
                 WALK_FIXTURE_CHANGE_EMAIL=email, WALK_FIXTURE_CHANGE_PASSWORD=password)
    fresh_process(["--apply"], tmp_path, env, handle, kill_at="/api/auth/signup")
    fresh_process(["--apply"], tmp_path, env, handle)
    row = case(tmp_path, "change-account")
    assert (row["id"], row["name"]) == (person_id, "Walk fixture Change")
    assert person.get("full_name") == row["name"]
    assert calls == [("POST", "/api/auth/login"), ("POST", "/api/auth/signup"),
                     ("POST", "/api/auth/login"), ("GET", "/api/auth/me")]
