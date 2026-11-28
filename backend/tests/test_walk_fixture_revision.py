"""Lead review of the offline operator's preflight, authentication and recoverable writes."""
from datetime import date
import json
from uuid import uuid4

import httpx
import pytest

from .test_walk_fixture_command import BARN, SECOND, HORSE, OwnerAPI, case, config, execute


@pytest.mark.parametrize("mode", ["--list", "--apply"])
@pytest.mark.parametrize("slot,domain", [(None, None), ("OWNER", "sub.example.com"), ("BARN", "example.com.invalid"),
                                         ("SECOND_BARN", "notexample.com"), ("UNUSED", "other.test")])
def test_invalid_recipient_configuration_precedes_all_http(tmp_path, mode, slot, domain):
    api = OwnerAPI()
    env = config(WALK_FIXTURE_OWNER_TOKEN=api.token)
    if slot:
        env["WALK_FIXTURE_" + slot + "_EMAIL"] = uuid4().hex + "@" + domain
    else:
        del env["WALK_FIXTURE_ALLOWED_EMAIL_DOMAINS"]
    code = execute([mode], tmp_path, env, api.handle)
    assert not api.seen
    assert code == 2


def test_domains_are_casefolded_and_matched_after_last_at(tmp_path):
    api = OwnerAPI()
    env = config(WALK_FIXTURE_OWNER_TOKEN=api.token, WALK_FIXTURE_BARN_EMAIL='"walk@label"@ExAmPlE.CoM',
                 WALK_FIXTURE_ALLOWED_EMAIL_DOMAINS="example.test,  EXAMPLE.com")
    execute(["--list"], tmp_path, env, api.handle)
    assert api.seen


@pytest.mark.parametrize("mode", ["--list", "--apply"])
def test_explicit_output_directory_precedes_http(tmp_path, monkeypatch, mode):
    from scripts import walk_fixtures
    api = OwnerAPI()
    monkeypatch.chdir(tmp_path)
    code = walk_fixtures.main([mode], environ=config(WALK_FIXTURE_OWNER_TOKEN=api.token),
                              transport=httpx.MockTransport(api.handle))
    assert not api.seen
    assert code == 2 and not list(tmp_path.iterdir())


@pytest.mark.parametrize("present", [True, False])
def test_horse_needs_separate_permission_only_for_creation(tmp_path, present):
    api = OwnerAPI()
    if present:
        api.horses.append(api.horse)
    execute(["--apply"], tmp_path, config(WALK_FIXTURE_OWNER_TOKEN=api.token,
            WALK_FIXTURE_APPROVED_OPERATIONS="signup,invite"), api.handle)
    assert ("GET", "/api/horses") in api.seen
    assert not api.requests
    assert case(tmp_path, "owned-horse")["id"] == (HORSE if present else None)


def replay(directory, env, operation, route, refusal, status):
    attempts = []
    def dispatch(request):
        if request.method == "POST" and request.url.path == operation:
            attempts.append(operation)
            return httpx.Response(status, json=refusal) if refusal is not None else httpx.Response(status, text="?")
        return route(request)
    execute(["--apply"], directory, env, dispatch)
    first = len(attempts)
    journal = directory / ".walk-fixture-progress.json"
    progress = json.loads(journal.read_text()) if journal.exists() else {"steps": {}}
    intents = [value for key, value in progress["steps"].items() if not key.startswith("person/")]
    execute(["--apply"], directory, env, dispatch)
    return first, len(attempts), intents


def expected_outcome(status, retry):
    return (1, 2, [{"state": "refused", "status": status}]) if retry else (1, 1, ["started"])


@pytest.mark.parametrize("status,body,retry", [
    (422, {"code": "quick_add_rejected", "detail": "Review the required fields."}, True),
    (422, {"detail": {"code": "quick_add_rejected"}}, False),
    (503, {"code": "quick_add_rejected"}, False), (422, None, False)])
def test_horse_replays_only_a_definite_refusal(tmp_path, status, body, retry):
    api = OwnerAPI()
    def route(req):
        if "quick-add-receipts" in req.url.path:
            return httpx.Response(404, json={"detail": {"code": "quick_add_unknown"}})
        return api.handle(req)
    result = replay(tmp_path, config(WALK_FIXTURE_OWNER_TOKEN=api.token), "/api/horses", route, body, status)
    assert result == expected_outcome(status, retry)


@pytest.mark.parametrize("status,body,retry", [
    (422, {"detail": {"code": "signup_fields_required", "missing": ["phone"], "invalid": {}}}, True),
    (400, {"detail": "Password must be at least 8 characters"}, True),
    (422, {"detail": "unexpected"}, False), (503, {"detail": {"code": "signup_fields_required"}}, False)])
def test_signup_replays_only_a_definite_refusal(tmp_path, status, body, retry):
    env = config(WALK_FIXTURE_NEW_ACTORS="CHANGE", WALK_FIXTURE_APPROVED_OPERATIONS="signup",
                 WALK_FIXTURE_CHANGE_EMAIL=uuid4().hex + "@example.com", WALK_FIXTURE_CHANGE_PASSWORD=uuid4().hex)
    def login(req):
        assert req.url.path == "/api/auth/login"
        return httpx.Response(401, json={"detail": "Invalid credentials"})
    result = replay(tmp_path, env, "/api/auth/signup", login, body, status)
    assert result == expected_outcome(status, retry)


def invite_case():
    manager, manager_id = uuid4().hex, str(uuid4())
    member, member_id = uuid4().hex, str(uuid4())
    env = config(WALK_FIXTURE_NEW_ACTORS="GROOM", WALK_FIXTURE_APPROVED_OPERATIONS="invite",
                 WALK_FIXTURE_MEMBER_TOKEN=member, WALK_FIXTURE_MEMBER_EMAIL=uuid4().hex + "@example.com",
                 WALK_FIXTURE_MEMBER_PASSWORD=uuid4().hex, WALK_FIXTURE_GROOM_EMAIL=uuid4().hex + "@example.com",
                 WALK_FIXTURE_GROOM_PASSWORD=uuid4().hex)
    me = {"id": member_id, "full_name": "Walk fixture Member", "email": env["WALK_FIXTURE_MEMBER_EMAIL"],
          "barn_id": BARN, "home_barn_id": BARN, "minor_status": "adult", "role": "horse_owner"}
    manager_address = uuid4().hex + "@example.com"
    def route(req):
        path = req.url.path
        if path == "/api/auth/login":
            return httpx.Response(401, json={"detail": "Invalid credentials"})
        barn = req.headers.get("X-Active-Barn")
        if path == "/api/auth/me":
            if req.headers.get("Authorization") == "Bearer " + manager:
                return httpx.Response(200, json={"id": manager_id, "role": "barn_manager",
                                                  "email": manager_address, "barn_id": barn})
            if barn == SECOND:
                return httpx.Response(403, json={"detail": "You are not a member of that barn"})
            return httpx.Response(200, json=me)
        if path == "/api/invites":
            return httpx.Response(200, json=[])
        if path == "/api/onboarding/commands/staff-invite":
            return httpx.Response(200, json={"state": "completed"})
        pytest.fail("Unexpected request")
    return env, manager, manager_address, route


@pytest.mark.parametrize("status,body,retry", [
    (429, {"detail": {"code": "onboarding_command_rejected", "message": "Mail limit"}}, True),
    (429, {"detail": "Mail limit"}, False), (409, {"detail": {"code": "onboarding_receipt_pending"}}, False)])
def test_invitation_replays_only_a_definite_refusal(tmp_path, status, body, retry):
    env, token, _, route = invite_case()
    env.pop("WALK_FIXTURE_MEMBER_TOKEN")
    env["WALK_FIXTURE_BARN_TOKEN"] = token
    result = replay(tmp_path, env, "/api/onboarding/commands/staff-invite", route, body, status)
    assert result == expected_outcome(status, retry)


@pytest.mark.parametrize("status", [200, 401, 429])
def test_shared_manager_login_once_across_both_facilities(tmp_path, status):
    env, token, address, route = invite_case()
    password = uuid4().hex
    for slot in ("BARN", "SECOND_BARN"):
        env["WALK_FIXTURE_" + slot + "_EMAIL"] = address.upper() if slot == "BARN" else address
        env["WALK_FIXTURE_" + slot + "_PASSWORD"] = password
    logins, writes = [], []
    def handle(req):
        if req.url.path == "/api/auth/login" and json.loads(req.content)["email"].casefold() == address:
            logins.append(status)
            return httpx.Response(status, json={"token": token} if status == 200 else {"detail": "Invalid credentials"})
        if req.url.path == "/api/onboarding/commands/staff-invite":
            writes.append(req.headers.get("X-Active-Barn"))
        return route(req)
    execute(["--apply"], tmp_path, env, handle)
    assert logins == [status]
    assert sorted(writes) == (sorted([BARN, SECOND]) if status == 200 else [])


@pytest.mark.parametrize("age,born", [("under_13", None), ("minor_13_to_17", None), ("adult", "2099-01-01"), ("adult", date.today().isoformat()),
                                      ("adult", "invalid"), ("unknown", None)])
def test_recorded_minor_or_conflicting_age_is_held(tmp_path, age, born):
    api = OwnerAPI()
    api.actor.update(minor_status=age, birthdate=born)
    api.run(["--apply"], tmp_path)
    assert not api.requests
    assert case(tmp_path, "horse-owner")["id"] is None


@pytest.mark.parametrize("status,body,retry", [
    (404, {"detail": "That referral code was not found."}, True),
    (409, {"detail": "A referral comes from someone outside your own account."}, True),
    (409, {"detail": "This account already has a referral on record."}, False),
    (404, {"detail": "Not Found"}, False)])
def test_referral_replays_only_a_definite_refusal(tmp_path, status, body, retry):
    tokens = {uuid4().hex: (slot, str(uuid4())) for slot in ("Referrer", "Trainer")}
    env = config(WALK_FIXTURE_APPROVED_OPERATIONS="referral", **{
        "WALK_FIXTURE_" + slot.upper() + "_TOKEN": token for token, (slot, _) in tokens.items()})
    def route(req):
        slot, uid = tokens[req.headers["Authorization"].removeprefix("Bearer ")]
        if req.url.path == "/api/auth/me":
            return httpx.Response(200, json={"id": uid, "full_name": "Walk fixture " + slot, "role": "trainer",
                "barn_id": "acct_owner_" + uid[:8], "workspace": "private", "minor_status": "adult"})
        if req.url.path == "/api/me/referrals":
            return httpx.Response(200, json={"items": [], "can_refer": True, "can_claim": True})
        if req.url.path == "/api/me/referral-code":
            return httpx.Response(200, json={"owner_user_id": uid, "code": "WALK"})
        pytest.fail("Unexpected request")
    result = replay(tmp_path, env, "/api/me/referral", route, body, status)
    assert result == expected_outcome(status, retry)


@pytest.mark.parametrize("status,message", [(401, "Account unavailable"), (429, "Too many requests")])
def test_refused_actor_login_is_not_repeated_or_treated_as_missing(tmp_path, status, message):
    email, password = uuid4().hex + "@example.com", uuid4().hex
    env = config(WALK_FIXTURE_NEW_ACTORS="CHANGE,CLOSE", WALK_FIXTURE_APPROVED_OPERATIONS="signup")
    for actor in ("CHANGE", "CLOSE"):
        env[f"WALK_FIXTURE_{actor}_EMAIL"] = email if actor == "CHANGE" else email.upper()
        env[f"WALK_FIXTURE_{actor}_PASSWORD"] = password
    calls = []
    def handle(req):
        calls.append(req.url.path)
        return httpx.Response(status, json={"detail": message})
    execute(["--apply"], tmp_path, env, handle)
    assert calls == ["/api/auth/login"]


def test_no_arguments_needs_neither_domains_nor_directory(tmp_path, monkeypatch):
    from scripts import walk_fixtures
    monkeypatch.chdir(tmp_path)
    calls = []
    code = walk_fixtures.main([], environ={}, transport=httpx.MockTransport(lambda req: calls.append(req)))
    assert code == 0 and not calls and not list(tmp_path.iterdir())


@pytest.mark.parametrize("status,body,retry", [
    (400, {"detail": "Password must be at least 8 characters"}, True),
    (410, {"detail": "This invitation is no longer valid."}, False),
    (503, {"detail": "Password must be at least 8 characters"}, False)])
def test_invitation_acceptance_reconciles_uncertain_effects(tmp_path, status, body, retry):
    env, token, _, route = invite_case()
    del env["WALK_FIXTURE_MEMBER_TOKEN"]
    env.update(WALK_FIXTURE_BARN_TOKEN=token, WALK_FIXTURE_APPROVED_OPERATIONS="accept",
               WALK_FIXTURE_GROOM_BARN_INVITE_TOKEN=uuid4().hex)
    invite = {"id": str(uuid4()), "role": "groom", "email": env["WALK_FIXTURE_GROOM_EMAIL"],
              "barn_id": BARN, "full_name": "Walk fixture Groom", "status": "pending"}
    def handle(req):
        if req.url.path == "/api/invites":
            return httpx.Response(200, json=[invite])
        if req.url.path == "/api/invites/verify":
            return httpx.Response(200, json=invite)
        return route(req)
    result = replay(tmp_path, env, "/api/invites/accept", handle, body, status)
    assert result == expected_outcome(status, retry)


@pytest.mark.parametrize("field", ["id", "role", "barn_id", "email"])
def test_manager_password_session_must_confirm_scope_before_listing_or_sending(tmp_path, field):
    env, token, address, route = invite_case()
    del env["WALK_FIXTURE_MEMBER_TOKEN"]
    env.update(WALK_FIXTURE_BARN_EMAIL=address, WALK_FIXTURE_BARN_PASSWORD=uuid4().hex)
    scoped_reads, invitation_requests = [], []
    def handle(req):
        if req.url.path == "/api/auth/login" and json.loads(req.content)["email"] == address:
            return httpx.Response(200, json={"token": token})
        if req.headers.get("Authorization") == "Bearer " + token and req.url.path == "/api/auth/me":
            scoped_reads.append(req.headers.get("X-Active-Barn"))
            me = route(req).json()
            me[field] = {"id": "invalid", "role": "groom", "barn_id": SECOND, "email": "wrong@example.com"}[field]
            return httpx.Response(200, json=me)
        if req.url.path in ("/api/invites", "/api/onboarding/commands/staff-invite"):
            invitation_requests.append(req.url.path)
        return route(req)
    execute(["--apply"], tmp_path, env, handle)
    assert scoped_reads == [BARN]
    assert not invitation_requests
