"""Regression witnesses for interruptions and partial API data."""
from uuid import uuid4

import httpx
import pytest

from .test_walk_fixture_command import BARN, HORSE, SECOND, OwnerAPI, case, config, execute, fresh_process


def test_new_manager_cannot_repeat_unconfirmed_invitation(tmp_path):
    actor_password = uuid4().hex
    env = config(WALK_FIXTURE_MEMBER_EMAIL=uuid4().hex + "@example.com", WALK_FIXTURE_MEMBER_PASSWORD=actor_password,
                 WALK_FIXTURE_NEW_ACTORS="MEMBER", WALK_FIXTURE_APPROVED_OPERATIONS="invite")
    ids = {uuid4().hex: str(uuid4()) for _ in range(2)}
    sends = []

    def route(request):
        path = request.url.path
        if path == "/api/auth/login":
            return httpx.Response(401, json={"detail": "Invalid credentials"})
        key = request.headers["Authorization"].removeprefix("Bearer ")
        assert request.headers["X-Active-Barn"] == BARN
        if path == "/api/auth/me":
            return httpx.Response(200, json={"id": ids[key], "barn_id": BARN, "role": "barn_manager"})
        if path == "/api/invites":
            return httpx.Response(200, json=[])  # previous outcome not visible yet
        if path == "/api/onboarding/commands/staff-invite":
            sends.append(ids[key])
            return httpx.Response(503)
        pytest.fail("Unexpected request")

    first, second = ids
    env["WALK_FIXTURE_BARN_TOKEN"] = first
    fresh_process(["--apply"], tmp_path, env, route, kill_at="/api/onboarding/commands/staff-invite")
    env["WALK_FIXTURE_BARN_TOKEN"] = second
    fresh_process(["--apply"], tmp_path, env, route)
    assert sends == [ids[first]]
    assert case(tmp_path, "two-barn-member")["id"] is None


@pytest.mark.parametrize("broken", [None, {"unavailable": True}, ["invalid row"]], ids=["null", "object", "row"])
def test_unreadable_memberships_hold_one_actor_and_preserve_other_results(broken, tmp_path):
    api = OwnerAPI()
    api.horses.append(api.horse)
    member = uuid4().hex
    probes = []
    member_self = {**api.actor, "full_name": "Walk fixture Member", "id": str(uuid4()),
                   "barn_id": SECOND, "home_barn_id": SECOND, "barns": broken, "workspace": "private"}

    def route(request):
        if request.headers.get("authorization") == "Bearer " + member:
            assert request.url.path == "/api/auth/me"
            if request.headers.get("x-active-barn"):
                probes.append(request.url.path)
                return httpx.Response(403, json={"detail": "You are not a member of that barn"})
            return httpx.Response(200, json=member_self)
        return api.handle(request)

    error, status = None, None
    try:
        status = execute(["--apply"], tmp_path,
                         config(WALK_FIXTURE_MEMBER_TOKEN=member, WALK_FIXTURE_OWNER_TOKEN=api.token), route)
    except Exception as caught:
        error = type(caught).__name__
    assert error is None, error
    assert probes == []
    assert status == 1
    assert case(tmp_path, "two-barn-member")["id"] is None
    assert case(tmp_path, "owned-horse")["id"] == HORSE


def test_explicit_horse_command_mismatch_remains_held_after_restart(tmp_path):
    api = OwnerAPI()
    posted, receipts = [], []

    def route(request):
        if request.method == "POST":
            posted.append(request.url.path)
            return httpx.Response(409, json={"detail": {"code": "quick_add_mismatch"}})
        if "/quick-add-receipts/" in request.url.path:
            receipts.append(request.url.path)
        return api.handle(request)

    env = config(WALK_FIXTURE_OWNER_TOKEN=api.token)
    fresh_process(["--apply"], tmp_path, env, route)
    fresh_process(["--apply"], tmp_path, env, route)
    assert posted == ["/api/horses"]
    assert receipts == []
    assert case(tmp_path, "owned-horse")["id"] is None


def test_local_unpaid_owner_and_private_trainer_referral_access(client, monkeypatch):
    """The app itself decides eligibility. Only the synthetic mail boundary is replaced."""
    import resend

    monkeypatch.setenv("IDENTITY_FEATURES", "birthdate_required")
    monkeypatch.setenv("PROVIDER_FEATURES", "referrals")
    monkeypatch.setenv("PAYWALL_GATE_ROLES", "")
    monkeypatch.setenv("PAYWALL_GATE_DISABLED", "0")
    monkeypatch.setenv("ENFORCE_EMAIL_VERIFICATION", "false")
    monkeypatch.setenv("RESEND_API_KEY", uuid4().hex)
    monkeypatch.setattr(resend.Emails, "send", lambda message: {"id": str(uuid4())})
    statuses = {}
    for kind, profile in [
        ("horse_owner", {"horse_name": "Walk fixture Horse", "horse_relationship": "owner"}),
        ("horse_trainer", {"display_name": "Walk fixture Trainer", "facility_affiliation": "Walk fixture Independent",
                          "service_area": "Walk fixture area", "role_type": "independent"}),
    ]:
        response = client.post("/api/auth/signup", json={
            "profile_type": kind, "profile": profile, "full_name": "Walk fixture Access " + kind,
            "email": uuid4().hex + "@example.com", "password": uuid4().hex, "birthdate": "1980-01-01",
            "phone": "555-0100", "country": "US", "state": "KY", "accept_terms": True, "accept_privacy": True})
        assert response.is_success, (kind, response.status_code)
        read = client.get("/api/me/referrals", headers={"Authorization": "Bearer " + response.json()["token"]})
        statuses[kind] = read.status_code
    assert statuses == {"horse_owner": 402, "horse_trainer": 200}


@pytest.mark.parametrize("profile", ["", "barn_manager", "horse_owner"], ids=["omitted", "unsupported", "not-a-trainer"])
def test_new_referrer_needs_explicit_supported_signup_profile(tmp_path, profile):
    env = config(WALK_FIXTURE_REFERRER_EMAIL=uuid4().hex + "@example.com", WALK_FIXTURE_REFERRER_PASSWORD=uuid4().hex,
                 WALK_FIXTURE_REFERRER_PROFILE=profile, WALK_FIXTURE_NEW_ACTORS="REFERRER",
                 WALK_FIXTURE_APPROVED_OPERATIONS="signup")
    attempts = []
    def route(request):
        attempts.append(request.url.path)
        if request.url.path == "/api/auth/login":
            return httpx.Response(401, json={"detail": "Invalid credentials"})
        return httpx.Response(503)
    execute(["--apply"], tmp_path, env, route)
    assert attempts == ["/api/auth/login"]
    assert case(tmp_path, "referrer")["id"] is None


def test_owner_referrer_402_is_reported_without_asking_for_code_claim_or_payment(tmp_path):
    tokens = {uuid4().hex: "Referrer", uuid4().hex: "Trainer"}
    ids = {actor: str(uuid4()) for actor in tokens.values()}
    calls = []
    def route(request):
        actor = tokens[request.headers["Authorization"].removeprefix("Bearer ")]
        path = request.url.path
        calls.append((request.method, path))
        if path == "/api/auth/me":
            return httpx.Response(200, json={"id": ids[actor], "full_name": "Walk fixture " + actor, "workspace": "private",
                                      "barn_id": "acct_owner_" + ids[actor].replace("-", "")[:24], "minor_status": "adult",
                                      "role": "trainer" if actor == "Trainer" else "horse_owner"})
        if path == "/api/me/referrals" and actor == "Referrer":
            return httpx.Response(402, json={"detail": {"code": "payment_required"}})
        return httpx.Response(503)
    referrer, trainer = tokens
    execute(["--apply"], tmp_path, config(WALK_FIXTURE_APPROVED_OPERATIONS="referral",
            WALK_FIXTURE_REFERRER_TOKEN=referrer, WALK_FIXTURE_TRAINER_TOKEN=trainer), route)
    row = case(tmp_path, "trainer-referral")
    assert row["id"] is None and "402" in row["status"]
    assert set(calls) <= {("GET", "/api/auth/me"), ("GET", "/api/me/referrals")}


def test_signup_permission_does_not_nominate_a_new_identity(tmp_path):
    attempts = []
    def login(request):
        attempts.append(request.url.path)
        return httpx.Response(401, json={"detail": "Invalid credentials"})
    env = config(WALK_FIXTURE_APPROVED_OPERATIONS="signup", WALK_FIXTURE_CHANGE_EMAIL=uuid4().hex + "@example.com",
                 WALK_FIXTURE_CHANGE_PASSWORD=uuid4().hex)
    execute(["--apply"], tmp_path, env, login)
    assert attempts == ["/api/auth/login"]
    assert case(tmp_path, "change-account")["id"] is None


def test_simultaneous_apply_refuses_second_process_before_any_http(tmp_path):
    api = OwnerAPI()
    env = config(WALK_FIXTURE_OWNER_TOKEN=api.token)
    second_results, second_calls = [], []
    def overlap(request):
        if not second_results:
            def second_api(probe):
                second_calls.append(probe.url.path)
                return httpx.Response(503)
            second_results.append(fresh_process(["--apply"], tmp_path, env, second_api))
        return api.handle(request)
    fresh_process(["--apply"], tmp_path, env, overlap)
    assert second_results == [1]
    assert second_calls == []
    assert case(tmp_path, "owned-horse")["id"] == HORSE


def test_progress_refuses_same_display_name_with_different_authenticated_id(tmp_path):
    api = OwnerAPI()
    api.horses = [api.horse]
    env = config(WALK_FIXTURE_OWNER_TOKEN=api.token)
    fresh_process(["--apply"], tmp_path, env, api.handle)
    assert case(tmp_path, "horse-owner")["id"] == api.actor["id"]
    api.actor["id"] = str(uuid4())
    api.horse["owner_id"] = api.actor["id"]
    api.seen.clear()
    fresh_process(["--apply"], tmp_path, env, api.handle)
    assert not case(tmp_path, "horse-owner")["id"]
    assert not case(tmp_path, "owned-horse")["id"]
    assert all(path == "/api/auth/me" for _, path in api.seen)


def read_existing_member(directory, *, home, corrupt=None):
    api = OwnerAPI()
    api.horses.append(api.horse)
    token, person_id = uuid4().hex, str(uuid4())
    scoped_reads = []
    def route(request):
        if request.headers["authorization"] != "Bearer " + token:
            return api.handle(request)
        assert request.method == "GET" and request.url.path == "/api/auth/me"
        context = request.headers.get("X-Active-Barn")
        if context:
            scoped_reads.append(context)
        active = context or home
        choices = [{"barn_id": barn, "role": "horse_owner", "home": home == barn, "active": active == barn}
                   for barn in (BARN, SECOND)]
        if corrupt and scoped_reads.count(BARN) == 2:
            # The original and both admission reads were complete. Only the
            # later refreshed switcher response is malformed.
            choices.append({"barn_id": corrupt[0], "role": "groom", "active": corrupt[1]})
        return httpx.Response(200, json={"id": person_id, "full_name": "Walk fixture Member", "minor_status": "adult",
                                         "role": "horse_owner", "workspace": "barn", "barn_id": active,
                                         "home_barn_id": home, "barns": choices})
    env = config(WALK_FIXTURE_MEMBER_TOKEN=token, WALK_FIXTURE_OWNER_TOKEN=api.token)
    error = None
    try:
        execute(["--list"], directory, env, route)
    except Exception as caught:
        error = type(caught).__name__
    return person_id, scoped_reads, error


@pytest.mark.parametrize("broken", [([], True), ({}, True), (None, False)], ids=["list", "object", "null"])
def test_refreshed_switcher_with_invalid_barn_id_holds_member_and_preserves_roster(broken, tmp_path):
    _, reads, error = read_existing_member(tmp_path, home=BARN, corrupt=broken)
    assert reads.count(BARN) >= 2
    assert error is None, error
    assert case(tmp_path, "two-barn-member")["id"] is None
    assert case(tmp_path, "owned-horse")["id"] == HORSE


def test_existing_two_barn_member_may_have_either_designated_home(tmp_path):
    person_id, reads, error = read_existing_member(tmp_path, home=SECOND)
    assert error is None, error
    assert {BARN, SECOND}.issubset(reads)
    assert case(tmp_path, "two-barn-member")["id"] == person_id
