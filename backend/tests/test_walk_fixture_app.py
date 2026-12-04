"""The real FastAPI app plus the isolated test database; no direct fixture writes.

Only the two facility managers and barns are test scaffolding. The command makes
the walk cases itself. SMTP/provider delivery terminates at the in-memory sink.
"""
from collections import Counter
import json
import logging
import re
from urllib.parse import parse_qs
from uuid import uuid4

import httpx
import pytest


@pytest.mark.parametrize("birthdate_required", [True, False], ids=["age-required", "manual-accept-no-birthdate"])
def test_real_app_prepares_cases_and_second_apply_makes_nothing(client, tmp_path, monkeypatch, caplog, capsys, birthdate_required):
    import resend
    from scripts import walk_fixtures

    caplog.set_level(logging.INFO)
    monkeypatch.setenv("PAYWALL_GATE_ROLES", "")  # owner policy remains at its normal default
    monkeypatch.setenv("ENFORCE_EMAIL_VERIFICATION", "false")
    monkeypatch.setenv("IDENTITY_FEATURES", "birthdate_required" if birthdate_required else "")
    monkeypatch.setenv("PROVIDER_FEATURES", "referrals")
    monkeypatch.setenv("RESEND_API_KEY", uuid4().hex)
    secrets = []
    mail = []
    def deliver(message):
        html = message.get("html", "")
        mail.append((message["to"][0], message["subject"], html))
        secrets.extend(re.findall(r"[?&]token=([A-Za-z0-9_-]+)", html))
        return {"id": str(uuid4())}
    monkeypatch.setattr(resend.Emails, "send", deliver)

    def address():
        return "walk-" + uuid4().hex + "@example.com"

    env = {"WALK_FIXTURE_REFERRER_PROFILE": "horse_trainer",
           "WALK_FIXTURE_ALLOWED_EMAIL_DOMAINS": "example.com",
           "WALK_FIXTURE_APPROVED_OPERATIONS": "signup,invite,accept,referral,horse",
           "WALK_FIXTURE_NEW_ACTORS": "CHANGE,CLOSE,MEMBER,OWNER,GROOM,REFERRER,TRAINER"}
    for slot, tag in [("BARN", "First"), ("SECOND_BARN", "Second")]:
        name = "Walk fixture " + tag
        email, password = address(), uuid4().hex
        secrets.extend([email, password])
        signup = client.post("/api/auth/signup", json={
            "profile_type": "horse_trainer", "profile": {"display_name": name, "facility_affiliation": name,
                "service_area": "Walk fixture area", "role_type": "independent"},
            "email": email, "password": password, "full_name": name + " manager", "phone": "555-0100",
            "country": "US", "state": "KY", "accept_terms": True, "accept_privacy": True, "birthdate": "1980-01-01"})
        assert signup.is_success, ("manager signup", signup.status_code)
        token = signup.json()["token"]
        secrets.extend(v for k, v in signup.json().items() if "token" in k and isinstance(v, str))
        barn = client.post("/api/barn-access/create", headers={"Authorization": "Bearer " + token},
                           json={"name": name, "facility_type": "private"})
        assert barn.status_code == 201, ("manager facility", barn.status_code)
        current = client.get("/api/auth/me", headers={"Authorization": "Bearer " + token})
        assert current.status_code == 200
        assert (current.json()["role"], current.json()["barn_id"]) == ("barn_manager", barn.json()["barn"]["id"])
        env["WALK_FIXTURE_" + slot + "_TOKEN"] = token
        env["WALK_FIXTURE_" + slot + "_ID"] = barn.json()["barn"]["id"]

    actors = env["WALK_FIXTURE_NEW_ACTORS"].split(",")
    for actor in actors:
        env[f"WALK_FIXTURE_{actor}_EMAIL"] = address()
        env[f"WALK_FIXTURE_{actor}_PASSWORD"] = uuid4().hex

    calls = []
    def route(request):
        # Forward solely to TestClient's ASGI transport, never to a socket.
        path = request.url.path
        calls.append((request.method, path))
        reply = client.request(request.method, path,
                               params=parse_qs(request.url.query.decode()),
                               headers={k: v for k, v in request.headers.items() if k in
                                        ("authorization", "content-type", "x-active-barn", "x-editor-request-id")},
                               content=request.content, follow_redirects=False)
        if reply.is_success and path in {"/api/auth/login", "/api/auth/signup", "/api/invites/accept"}:
            secrets.extend(v for k, v in reply.json().items() if "token" in k and isinstance(v, str))
        return httpx.Response(reply.status_code, content=reply.content)

    def apply():
        return walk_fixtures.main(["--apply", "--output-dir", str(tmp_path)], environ=env,
                                  transport=httpx.MockTransport(route))

    def counts():
        return Counter((method, path) for method, path in calls
                       if (method != "GET" and path != "/api/auth/login") or path == "/api/me/referral-code")

    # Each invocation can consume only invitation tokens from synthetic delivery
    # already received. No link is followed; the lead supplies just its token.
    manually_accepted = set()
    for _ in range(4):
        apply()
        before_retry, sent = counts(), len(mail)
        apply()
        assert counts() == before_retry, "Unchanged inputs repeated a fixture write"
        assert len(mail) == sent, "Unchanged inputs sent additional mail"
        for actor in actors:
            for recipient, subject, html in mail:
                if recipient != env[f"WALK_FIXTURE_{actor}_EMAIL"] or "invited" not in subject:
                    continue
                match = re.search(r"accept-invite\?token=([A-Za-z0-9_-]+)", html)
                assert match is not None, "Synthetic invite mail contained no acceptance token"
                slot = "SECOND_BARN" if "Walk fixture Second" in subject else "BARN"
                if birthdate_required:
                    env[f"WALK_FIXTURE_{actor}_{slot}_INVITE_TOKEN"] = match.group(1)
                elif (actor, slot) not in manually_accepted:
                    # The app's normal acceptance form omits birthdate with the flag off.
                    response = client.post("/api/invites/accept", json={"token": match.group(1),
                        "password": env[f"WALK_FIXTURE_{actor}_PASSWORD"], "full_name": "Walk fixture " + actor.title()})
                    assert response.is_success, (actor, slot, response.status_code)
                    manually_accepted.add((actor, slot))

    rows = json.loads((tmp_path / "walk-fixtures.json").read_text())["fixtures"]
    cases = {r["case"]: r for r in rows}
    required = {"two-barn-member", "change-account", "close-account", "owned-horse", "groom", "trainer-referral"}
    for key in sorted(required):
        assert cases[key]["id"], (key, cases[key]["status"])
    assert cases["change-account"]["id"] != cases["close-account"]["id"]
    if not birthdate_required:
        for key in ("two-barn-member", "groom", "change-account", "close-account"):
            assert "birth date" in cases[key]["status"].lower() and "held" not in cases[key]["status"].lower()
    # Independently inspect the app as each recipient. A populated roster or a
    # successful POST alone cannot establish a switch, owner, role or referral.
    def session(actor):
        response = client.post("/api/auth/login", json={
            "email": env[f"WALK_FIXTURE_{actor}_EMAIL"], "password": env[f"WALK_FIXTURE_{actor}_PASSWORD"]})
        assert response.status_code == 200, (actor, "sign-in", response.status_code)
        secrets.extend(v for k, v in response.json().items() if "token" in k and isinstance(v, str))
        return {"Authorization": "Bearer " + response.json()["token"]}

    def get(path, headers):
        response = client.get("/api/" + path, headers=headers)
        assert response.status_code == 200, (path, response.status_code)
        return response.json()

    first = env["WALK_FIXTURE_BARN_ID"]
    second = env["WALK_FIXTURE_SECOND_BARN_ID"]
    member = session("MEMBER")
    for barn in (first, second):
        person = get("auth/me", {**member, "X-Active-Barn": barn})
        assert person["id"] == cases["two-barn-member"]["id"] and person["barn_id"] == barn
        assert person["home_barn_id"] == first
        assert {r["barn_id"] for r in person["barns"] if r["active"]} == {barn}
        assert {r["barn_id"]: r["role"] for r in person["barns"]} == {first: "horse_owner", second: "horse_owner"}
    owner = session("OWNER")
    owner_id = get("auth/me", owner)["id"]
    horse = get("horses/" + cases["owned-horse"]["id"], {**owner, "X-Active-Barn": first})
    assert (horse["name"], horse["owner_id"], horse["barn_id"]) == ("Walk fixture Horse", owner_id, first)
    horse_list = get("horses", {**owner, "X-Active-Barn": first})
    assert [h["id"] for h in horse_list if h["name"] == "Walk fixture Horse"] == [horse["id"]]
    groom = get("auth/me", {**session("GROOM"), "X-Active-Barn": first})
    assert (groom["id"], groom["role"], groom["barn_id"]) == (cases["groom"]["id"], "groom", first)
    if not birthdate_required:
        assert not groom.get("birthdate") and not groom.get("minor_status")
    directory = get("staff-portal/staff-directory", {"Authorization": "Bearer " + env["WALK_FIXTURE_BARN_TOKEN"],
                                                   "X-Active-Barn": first})
    assert [r["role"] for r in directory["items"] if r["id"] == groom["id"]] == ["groom"]
    for actor in ("CHANGE", "CLOSE"):
        actor_session = session(actor)
        person = get("auth/me", actor_session)
        assert person["id"] == cases[actor.lower() + "-account"]["id"]
        if birthdate_required:
            assert person["minor_status"] == "adult"
        else:
            assert not person.get("birthdate") and not person.get("minor_status")
        if actor == "CLOSE":
            preview = get("account/deletion-check", actor_session)
            assert preview["decision"] == "allow"
            assert all(preview[k] == [] for k in ("plans_to_cancel", "facility_plans", "store_subscriptions"))
    referral_people = []
    for actor, side in (("REFERRER", "referrer"), ("TRAINER", "referee")):
        headers = session(actor)
        person = get("auth/me", headers)
        assert (person["role"], person["workspace"]) == ("trainer", "private")
        referral_people.append(person["id"])
        items = get("me/referrals", headers)["items"]
        match = [r for r in items if r["id"] == cases["trainer-referral"]["id"]]
        assert len(match) == 1
        assert (match[0]["you_are"], match[0]["referred_kind"], match[0]["status"]) == (side, "trainer", "pending")
    assert len(set(referral_people)) == 2
    expected = counts()
    assert expected["POST", "/api/horses"] == 1
    if birthdate_required:
        assert expected["POST", "/api/invites/accept"] >= 3
    else:
        assert len(manually_accepted) == 4 and expected["POST", "/api/invites/accept"] == 0
    assert expected["POST", "/api/me/referral"] == 1
    assert expected["POST", "/api/auth/signup"] >= 2
    assert not any(method == "DELETE" or "/admin/" in path for method, path in calls)
    before_mail = len(mail)
    assert apply() == 0
    assert expected == counts() and len(mail) == before_mail
    written = "".join(f.read_text() for f in tmp_path.iterdir() if f.is_file())
    captured = capsys.readouterr()
    output = written + captured.out + captured.err + caplog.text
    caplog.clear()  # retain the boolean verdict without replaying sensitive captured text on failure
    secrets.extend(value for key, value in env.items() if key.endswith(("_PASSWORD", "_EMAIL", "_TOKEN")))
    assert not any(value in output for value in secrets), "Synthetic credential appeared in fixture output"


@pytest.mark.parametrize("label", ["Change", "Close"])
def test_unpaid_selfserve_owner_settings_and_deletion_routes(client, monkeypatch, label):
    """Settings and Your Data call these reads. My Profile directs email changes to support."""
    import resend
    monkeypatch.setenv("PROVIDER_FEATURES", "referrals")
    monkeypatch.setenv("PAYWALL_GATE_DISABLED", "0")
    monkeypatch.setenv("PAYWALL_GATE_ROLES", "")
    monkeypatch.setenv("IDENTITY_FEATURES", "")
    monkeypatch.setenv("ENFORCE_EMAIL_VERIFICATION", "false")
    monkeypatch.setenv("RESEND_API_KEY", uuid4().hex)
    monkeypatch.setattr(resend.Emails, "send", lambda message: {"id": str(uuid4())})
    response = client.post("/api/auth/signup", json={
        "profile_type": "horse_owner", "profile": {"horse_name": "Walk fixture Horse", "horse_relationship": "owner"},
        "full_name": "Walk fixture " + label, "email": uuid4().hex + "@example.com", "password": uuid4().hex,
        "phone": "555-0100", "country": "US", "state": "KY", "accept_terms": True, "accept_privacy": True})
    assert response.is_success
    auth = {"Authorization": "Bearer " + response.json()["token"]}
    def read(path):
        reply = client.get("/api/" + path, headers=auth)
        assert reply.status_code == 200, (path, reply.status_code)
        return reply.json()
    me = read("auth/me")
    assert (me["role"], me["workspace"]) == ("horse_owner", "private")
    assert not me.get("birthdate") and not me.get("minor_status")
    # Positive paywall control for this very session, alongside the exempt settings reads.
    assert client.get("/api/me/referrals", headers=auth).status_code == 402
    assert read("account/context")["active_context"]
    decision = read("account/deletion-check")
    assert decision["decision"] == "allow"
    assert all(decision[key] == [] for key in ("plans_to_cancel", "facility_plans", "store_subscriptions"))
    assert read("account/deletion-preview")["sections"]
