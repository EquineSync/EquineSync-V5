"""Lead review of the offline operator's preflight, authentication and recoverable writes."""
from datetime import datetime, timezone
import json
from uuid import uuid4

import httpx
import pytest

from .test_walk_fixture_command import BARN, SECOND, HORSE, OwnerAPI, case, config, execute, fresh_process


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
    (422, {"detail": [{"type": "missing", "loc": ["body", "email"], "msg": "Field required"}]}, True),
    (422, {"detail": [{"type": "int_too_large", "loc": ["request"], "msg": "Number too large."}]}, False),
    (429, {"detail": "Too many requests. Try again in 2 minutes."}, True),
    (429, {"detail": "Upstream unavailable"}, False),
    (200, {"pending_verification": True}, False),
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


@pytest.mark.parametrize("age,born", [("under_13", None), ("minor_13_to_17", None), ("adult", "2099-01-01"), ("adult", "2014-07-01"),
                                      ("adult", "invalid"), ("unknown", None)],
                         ids=["child", "teen", "future-dob", "minor-dob", "invalid-dob", "unknown-band"])
def test_recorded_minor_or_conflicting_age_is_held(tmp_path, monkeypatch, age, born):
    from scripts import walk_fixtures

    class FixedTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 28, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(walk_fixtures, "datetime", FixedTime, raising=False)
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


def test_missing_age_has_a_caveat_for_the_verified_identity(tmp_path):
    api = OwnerAPI()
    api.actor.update(minor_status=None, birthdate=None)
    api.horses = [api.horse]
    api.run(["--list"], tmp_path)
    person = case(tmp_path, "horse-owner")
    assert person["id"] == api.actor["id"]
    assert "birth date" in person["status"].lower() and "held" not in person["status"].lower()
    assert case(tmp_path, "owned-horse")["id"] == HORSE


def test_an_existing_nontrainer_cannot_create_a_referral_code_or_claim(tmp_path):
    tokens = {uuid4().hex: (label, str(uuid4())) for label in ("Referrer", "Trainer")}
    env = config(WALK_FIXTURE_APPROVED_OPERATIONS="referral", **{
        "WALK_FIXTURE_" + label.upper() + "_TOKEN": token for token, (label, _) in tokens.items()})
    operations = []
    def route(req):
        label, uid = tokens[req.headers["Authorization"].removeprefix("Bearer ")]
        if req.url.path == "/api/auth/me":
            return httpx.Response(200, json={"id": uid, "full_name": "Walk fixture " + label,
                "role": "trainer" if label == "Trainer" else "horse_owner", "minor_status": "adult",
                "workspace": "private", "barn_id": "acct_owner_" + uid[:8]})
        if req.url.path == "/api/me/referrals":
            return httpx.Response(200, json={"items": [], "can_refer": True, "can_claim": True})
        operations.append((req.method, req.url.path))
        return httpx.Response(503)
    execute(["--apply"], tmp_path, env, route)
    assert operations == []
    assert case(tmp_path, "trainer-referral")["id"] is None


def test_horse_clean_refusal_then_success_keeps_one_request_reference(tmp_path):
    api = OwnerAPI()
    attempts = []
    def handle(req):
        if req.method == "POST" and req.url.path == "/api/horses":
            attempts.append(req.headers["X-Editor-Request-ID"])
            if len(attempts) == 1:
                return httpx.Response(422, json={"code": "quick_add_rejected", "detail": "Review the required fields."})
        return api.handle(req)
    env = config(WALK_FIXTURE_OWNER_TOKEN=api.token)
    for _ in range(3):
        execute(["--apply"], tmp_path, env, handle)
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert case(tmp_path, "owned-horse")["id"] == HORSE
    assert len(api.horses) == 1


def test_crash_on_retry_saves_started_before_post_and_never_replays_blindly(tmp_path):
    api = OwnerAPI()
    key_and_intent, receipts = [], []
    def handle(req):
        if req.method == "POST" and req.url.path == "/api/horses":
            key = req.headers["X-Editor-Request-ID"]
            steps = json.loads((tmp_path / ".walk-fixture-progress.json").read_text())["steps"]
            key_and_intent.append((key, steps.get(key)))
            if len(key_and_intent) == 1:
                return httpx.Response(422, json={"detail": "Review the required fields.", "code": "quick_add_rejected"})
            # The command is accepted. Its reply is withheld and discovery hasn't caught up.
            return httpx.Response(200, json=api.horse)
        if "quick-add-receipts" in req.url.path:
            receipts.append(req.url.path.split("/")[-1])
            return httpx.Response(200, json={"state": "pending"})
        return api.handle(req)
    env = config(WALK_FIXTURE_OWNER_TOKEN=api.token)
    fresh_process(["--apply"], tmp_path, env, handle)
    fresh_process(["--apply"], tmp_path, env, handle, kill_at="/api/horses")
    fresh_process(["--apply"], tmp_path, env, handle)
    assert len(key_and_intent) == 2
    original = key_and_intent[0][0]
    assert key_and_intent == [(original, "started"), (original, "started")]
    assert receipts == [original]
    assert case(tmp_path, "owned-horse")["id"] is None


@pytest.mark.parametrize("existing", [False, True], ids=["missing", "existing"])
def test_list_of_trainers_only_reads_referral_histories(tmp_path, existing):
    tokens = {uuid4().hex: (label, str(uuid4())) for label in ("Referrer", "Trainer")}
    env = config(WALK_FIXTURE_APPROVED_OPERATIONS="referral", **{
        "WALK_FIXTURE_" + label.upper() + "_TOKEN": token for token, (label, _) in tokens.items()})
    rid, calls = "ref_" + uuid4().hex[:24], []
    def route(req):
        label, uid = tokens[req.headers["Authorization"].removeprefix("Bearer ")]
        calls.append((label, req.method, req.url.path))
        if req.url.path == "/api/auth/me":
            return httpx.Response(200, json={"id": uid, "full_name": "Walk fixture " + label, "role": "trainer",
                "workspace": "private", "barn_id": "acct_owner_" + uid[:8], "minor_status": "adult"})
        if req.url.path == "/api/me/referrals":
            items = [{"id": rid, "you_are": "referrer" if label == "Referrer" else "referee",
                      "status": "pending", "referred_kind": "trainer"}] if existing else []
            return httpx.Response(200, json={"items": items, "can_refer": True, "can_claim": True})
        return httpx.Response(503)
    execute(["--list"], tmp_path, env, route)
    assert set(calls) == {(label, "GET", path) for label in ("Referrer", "Trainer")
                          for path in ("/api/auth/me", "/api/me/referrals")}
    assert case(tmp_path, "trainer-referral")["id"] == (rid if existing else None)
