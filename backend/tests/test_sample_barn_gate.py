"""Payment before access (``core/paywall_gate``), measured against the sample barn's people and barns.

``PAYWALL_GATE_ROLES`` names ``barn_owner``, ``horse_owner`` and ``trainer``. One fixture does five things against
the app's own test database, records every answer, and removes what it made after each; each test looks at one.

1. The seed itself, from an empty target. It stops at the first step the gate refuses; the removal that follows
   must leave every collection as it was.
2. By hand, a sample person in each role the gate names signs up on the public route: with the free plan named,
   and with no plan named. Then what the account can do before anything is paid.
3. In the test only, never in the seed: a platform administrator comps a barn plan to the unpaid barn owner,
   naming the owner's own workspace before any barn exists, and the barn's creation is tried. Then the same once
   the workspace exists.
4. The barn is made first, with the gate off; then the gate goes on, and each sample person's reads are called.
5. The gate on, and the two barns made another way: the one function of the seed that hands the packs a barn
   and its owner's session is replaced by one that has the test's administrator comp the plan first. Everything
   after that function runs unchanged.

The seed never changes a setting, never writes a plan or a comp, and never signs in as a platform administrator.
Every comp here is made by the test, on the app's admin billing router with a stand-in for the administrator's
session (as ``tests/test_admin_comped_plans.py`` does). ``gaps.GATE`` is the gap list's account of all this, and
the last tests hold it to what was measured.

Expectations about people are read from the cast fixture. No person, horse or barn is named in a test id.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.sample_barn import cast as casting
from scripts.sample_barn import clock, gaps, locks, screens, sends, settings, tags, teardown
from scripts.sample_barn import run as running
from scripts.sample_barn.driver import Driver, StepFailed
from scripts.sample_barn.packs import all_packs, people, quirks

BACKEND = Path(__file__).resolve().parents[1]
FIXTURE = BACKEND / "tests" / "fixtures" / "sample_barn_cast.json"

#: The domains of the fixture's own addresses, as the run's setting names them.
FIXTURE_DOMAINS = ",".join(sorted({row["email"].rpartition("@")[2]
                                   for row in json.loads(FIXTURE.read_text(encoding="utf-8"))["people"]
                                   if row.get("email")}))
PASSWORD = "not-a-real-password-" + uuid.uuid4().hex[:6]
ANCHOR = dt.date(2027, 1, 31)

#: The one setting the training packs' switches share, and the value that turns every one of them on.
TRAINING_SETTING = screens.LESSONS_SWITCH.setting
TRAINING_ON = ",".join(sorted({switch.feature for pack in all_packs() for switch in pack.SWITCHES
                               if switch.setting == TRAINING_SETTING}))

GATE_SETTING = "PAYWALL_GATE_ROLES"
GATED_ROLES = ("barn_owner", "horse_owner", "trainer")
REFUSED = (402, "payment_required")
MANAGEMENT = {"admin", "barn_manager", "barn_owner"}            # core.barn_scope.BARN_MANAGEMENT_ROLES
WHY = "Sample barn gate test only"

# What an account is asked for once it exists: its own account, its barn-access page, and the kind of thing every
# screen needs.
PROBES = (("GET", "/auth/me", None), ("GET", "/barn-access", None),
          ("PUT", "/notifications/preferences", sends.QUIET_PREFERENCES),
          ("GET", "/horses", None), ("GET", "/dashboard/summary", None), ("GET", "/tasks/today", None))
OPEN_TO_AN_UNPAID_ACCOUNT = {"GET /auth/me", "GET /barn-access"}


def _untagged(database):
    return teardown.snapshot(database, where={tags.TAG_FIELD: {"$ne": True}})


def _emptied(database) -> None:
    """The app's database with no row in it, the way the suite's own ``isolated_app_database`` leaves it. The
    session's app keeps its background jobs running (the notice dispatcher every few seconds, the task
    materializer), and they act on whatever rows earlier tests left behind. A comparison of every collection
    needs a database nobody else has work in.

    Only on this machine: the seed's own two locks must pass for the database, asked of the environment and then
    of the server, and it must not be the one remote database they let the seed write to."""
    env = {**os.environ, "DB_NAME": database.name, locks.SECOND_SETTING: database.name}
    assert locks.refusal(env) is None and database.name != locks.STAGING_DATABASE, (
        "this module empties the app's database, so it runs only against a MongoDB on this machine")
    # And of the server itself: a port on this machine can lead to a server somewhere else.
    locks.require_server_unlocked(env, database.client.list_database_names())
    for name in database.list_collection_names():
        if not name.startswith("system."):
            database[name].delete_many({})


def _answer(response):
    """An answer as (status, code): the code of a refusal, or nothing."""
    code = ""
    if response.status_code >= 400:
        try:
            detail = response.json().get("detail")
        except Exception:
            detail = None
        code = detail.get("code", "") if isinstance(detail, dict) else ""
    return response.status_code, code


def _ask(session, method, path, body=None):
    return _answer(session.request(method, path, expect=(), **({"json": body} if body is not None else {})))


def _asked(session, cast, read, database):
    """The read's route as the person would ask it. Where it holds ``{horse}``: a horse the read is about, as the
    person's own session lists it; where that listing is refused, any sample horse, so that what answers is the
    route itself and not a horse that is missing. Where it holds the show (``{event}``) or the group lesson's
    opening and date (``{opening}``, ``{date}``): those the seed stored, read from the database for the same
    reason."""
    path = read.path
    if "{horse}" in path:
        ids, _ = screens._horse_ids(session, cast, read)
        horse_id = ids[0] if ids else database.horses.find_one(tags.TAG_FILTER, {"id": 1})["id"]
        path = path.replace("{horse}", horse_id)
    if "{event}" in path:
        path = path.replace("{event}", database.training_events.find_one(
            {**tags.TAG_FILTER, "kind": screens.SHOW_KIND}, {"id": 1})["id"])
    if "{opening}" in path:
        waiting = database.lesson_group_waitlist.find_one(tags.TAG_FILTER, {"opening_id": 1, "date": 1})
        path = path.replace("{opening}", waiting["opening_id"]).replace("{date}", str(waiting["date"]))
    return path


def _signup_body(cast, person, role):
    """The sign-up a sample person would send in ``role``: every value the cast's, no plan named."""
    country, state = people.where(cast, person)
    profile = {
        "barn_owner": {"facility_name": cast.barn_name, "facility_address": cast.address,
                       "facility_role": people.FACILITY_ROLE},
        "horse_owner": {"horse_name": (cast.horses_of(person.key) or list(cast.horses))[0].name,
                        "horse_relationship": "owner"},
        "trainer": {"display_name": person.display_name, "facility_affiliation": cast.barn_name,
                    "service_area": state, "role_type": "independent"},
    }[role]
    return {"email": person.email, "password": PASSWORD, "full_name": person.display_name, "phone": person.phone,
            "country": country, "state": state, "accept_terms": True, "accept_privacy": True, "role": role,
            "profile": profile}


def _administrator(client):
    """The test's platform administrator: a function that posts a comp on the app's own admin billing router,
    over the app's own database. Test only; the seed has nothing like it."""
    import httpx
    from fastapi import FastAPI
    from core.db import db as app_db
    from privileged_session_support import proven_verdict
    from routes.admin_billing_actions import build_router

    admin = {"id": "sample-barn-gate-test-administrator", "role": "admin", "barn_id": "hq",
             "platform_role": "super_admin", "_privileged_session": proven_verdict()}

    async def current():
        return dict(admin)

    async def post(body):
        office = FastAPI()
        office.include_router(build_router(db=app_db, get_current_user=current), prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=office), base_url="http://office") as api:
            return _answer(await api.post("/api/admin/billing/comps", json={"reason": WHY, **body}))

    return lambda **body: client.portal.call(post, body)


@pytest.fixture(scope="module")
def gated(app_client, mongo_client):
    from core import paywall_gate
    from core.db import db as app_db

    database = mongo_client[app_db.name]
    cast = casting.load(FIXTURE)
    _emptied(database)                                   # rows earlier tests left, a barn of an interrupted run
    comp = _administrator(app_client)
    barn_plan = paywall_gate.DEFAULT_PLANS["barn_owner"]
    seen = SimpleNamespace(database=database, cast=cast, barn_plan=barn_plan)

    with pytest.MonkeyPatch.context() as patch:
        patch.delenv(paywall_gate.DISABLE_ENV, raising=False)
        patch.setenv(GATE_SETTING, ",".join(GATED_ROLES))
        patch.setenv("FACILITY_FEATURES", "locations")   # the packs' family switch, on
        patch.setenv(TRAINING_SETTING, TRAINING_ON)       # and the training packs' (lessons, group lesson, show)
        patch.delenv(quirks.SETTING, raising=False)       # the app's staff-notes routes are off in this module
        seen.covers = paywall_gate.snapshot()
        env = {**os.environ, locks.SECOND_SETTING: database.name, settings.PASSWORD_SETTING: PASSWORD,
               settings.ADDRESS_DOMAINS_SETTING: FIXTURE_DOMAINS}
        seen.before = teardown.snapshot(database)
        try:
            # 1. The seed itself, from an empty target.
            try:
                running.seed(app_client, database, env, cast, clock.Anchor(ANCHOR))
                seen.stopped = None
            except StepFailed as failed:
                seen.stopped = failed
            seen.after_stop = SimpleNamespace(tagged=teardown.count_tagged(database), untagged=_untagged(database))
            seen.setting_after_stop = os.environ.get(GATE_SETTING)
            running.remove(database, env)
            seen.after_removal = teardown.snapshot(database)

            # 2. By hand: a sample person in each role the gate names signs up.
            hands = Driver(app_client, cast.private_words())
            seen.signups = {}
            with sends.nothing_leaves(), tags.tagging(database.name, on_insert=sends.claim_new_notice, on_update=sends.keep_notice_claim):
                for role in GATED_ROLES:
                    person = (cast.arriving(casting.CREATES_FIRST_BARN)[0] if role == "barn_owner"
                              else next(entry for entry in cast.sign_ins() if entry.role == role))
                    body = _signup_body(cast, person, role)
                    free = _answer(app_client.post("/api/auth/signup", json={**body, "tier": "free"}))
                    accepted = _answer(app_client.post("/api/auth/signup", json=body))
                    row = database.users.find_one({"email": person.email.lower()}) or {}
                    session = hands.sign_in(person.key, person.email, PASSWORD)
                    seen.signups[role] = SimpleNamespace(
                        free=free, accepted=accepted, row=row, session=session,
                        asked_to_pay=session.get("/auth/me").get("payment_required"),
                        can={f"{method} {path}": _ask(session, method, path, body_)
                             for method, path, body_ in PROBES},
                        barn=_ask(session, "POST", "/barn-access/create", {
                            "name": cast.barn_name, "facility_type": people.FACILITY_TYPE,
                            "timezone": cast.time_zone}) if role != "barn_owner" else None)

                # 3. Test only: a comp before any barn exists, then the barn's creation.
                owner = seen.signups["barn_owner"]
                workspace = owner.row["barn_id"]
                create = {"name": cast.barn_name, "facility_type": people.FACILITY_TYPE, "timezone": cast.time_zone}
                seen.comp = SimpleNamespace(
                    workspace_exists_before=database.barns.count_documents({"id": workspace}),
                    naming_the_workspace=comp(plan_tier_code=barn_plan, barn_id=workspace),
                    naming_the_person=comp(plan_tier_code=barn_plan, user_id=owner.row["id"]))
                seen.comp.creation = _ask(owner.session, "POST", "/barn-access/create", create)
                seen.comp.plans_after = database.subscriptions.count_documents({})
                # ... and once the owner's own workspace exists. A comp of a person's plan makes it, as a
                # checkout would.
                seen.later = SimpleNamespace(
                    persons_plan=comp(plan_tier_code=paywall_gate.DEFAULT_OWNER_PLAN, user_id=owner.row["id"]),
                    workspace_exists=database.barns.count_documents({"id": workspace}),
                    naming_the_workspace=comp(plan_tier_code=barn_plan, barn_id=workspace))
                seen.later.asked_to_pay = owner.session.get("/auth/me").get("payment_required")
                seen.later.creation = _ask(owner.session, "POST", "/barn-access/create", create)
                session = hands.sign_in(owner.session.user["id"], owner.row["email"], PASSWORD)
                seen.later.manages = _ask(session, "GET", "/dashboard/summary")
                barn = database.barns.find_one({"created_by": owner.row["id"]}) or {}
                seen.later.plan_on_the_barn = database.subscriptions.find_one({"barn_id": barn.get("id")}) or {}
                seen.later.plans_left_on_the_workspace = database.subscriptions.count_documents({"barn_id": workspace})
            running.remove(database, env)
            seen.after_comps = teardown.snapshot(database)

            # 4. The barn made first, with the gate off; then the gate goes on.
            patch.delenv(GATE_SETTING)
            seen.ungated = running.seed(app_client, database, env, cast, clock.Anchor(ANCHOR))
            seen.platform_roles = database.users.count_documents(
                {**tags.TAG_FILTER, "platform_role": {"$nin": [None, ""]}})
            patch.setenv(GATE_SETTING, ",".join(GATED_ROLES))
            hands = Driver(app_client, cast.private_words())
            reads = screens.home_reads(cast) + screens.row_reads(screens.supplied_rows())
            seen.barn_exists = {}
            with sends.nothing_leaves(), tags.tagging(database.name, on_insert=sends.claim_new_notice, on_update=sends.keep_notice_claim):
                for person in cast.sign_ins():
                    session = hands.sign_in(person.key, person.email, PASSWORD)
                    me = session.get("/auth/me")
                    seen.barn_exists[person.key] = SimpleNamespace(
                        role=person.role, app_role=me.get("role"), asked_to_pay=me.get("payment_required"),
                        reads=[_ask(session, "GET", _asked(session, cast, read, database)) for _, read in reads
                               if person in screens.readers(cast, read) and not screens.reads_off([("", read)], env)])
                # People with no account (an owner on record, a child rider's profile) are made in the manager's
                # session: what that session is answered when it tries.
                keeper = next(person for person in cast.sign_ins() if person.role == "barn_manager")
                seen.record_by_manager = _ask(hands.as_(keeper.key), "POST", "/owners",
                                              {"full_name": "an owner kept on record"})
            running.remove(database, env)

            # 5. The gate on; the barns made another way (the test's administrator comps each barn's plan
            #    between the sign-up and the barn), and everything after unchanged.
            handed = []

            def another_way(run, person, barn_name, address, facility_role):
                people.sign_up(run, person, barn_name, address, facility_role)
                row = database.users.find_one({"email": person.email.lower()})
                assert comp(plan_tier_code=paywall_gate.DEFAULT_OWNER_PLAN, user_id=row["id"]) == (200, "")
                assert comp(plan_tier_code=barn_plan, barn_id=row["barn_id"]) == (200, "")
                barn_id, session = people.open_barn(run, person, barn_name)
                handed.append((person.key, barn_id, session.user_id))
                return barn_id, session

            with pytest.MonkeyPatch.context() as swap:
                swap.setattr(people, "barn_and_owner", another_way)
                seen.other_way = running.seed(app_client, database, env, cast, clock.Anchor(ANCHOR))
            seen.handed = handed
            # Seeded for the pinned day, not the day this runs: the reads that follow the app's clock are not made.
            seen.other_way_problems = running.check(app_client, database, env, cast, today=False)
            seen.other_way_barns = {row["id"]: row for row in database.barns.find(
                {**tags.TAG_FILTER, "source": "self_serve_signup"})}
            yield seen
        finally:
            running.remove(database, env)
            seen.at_the_end = teardown.snapshot(database)
            _emptied(database)
            assert seen.at_the_end == seen.before, "the gate tests left rows behind"


# ---- 1. the seed, from an empty target -------------------------------------------------------------------

def test_the_gate_covers_the_three_roles_named(gated):
    assert gated.covers["off"] is False and gated.covers["roles"] == sorted(GATED_ROLES)
    assert gated.covers["unrecognised"] == []


def test_on_a_gated_target_the_seed_stops_at_the_barns_creation_and_says_the_step_and_the_answer(gated):
    stopped = gated.stopped
    assert stopped is not None, "the seed ran to the end on a gated target"
    assert (stopped.method, stopped.path, stopped.status, stopped.code) == ("POST", "/barn-access/create", *REFUSED)
    assert str(stopped) == "POST /barn-access/create answered 402 (payment_required)"


def test_the_stopped_run_made_one_account_and_no_barn_plan_or_comp(gated):
    tagged = gated.after_stop.tagged
    assert tagged.get("users") == 1 and "barns" not in tagged
    assert not {"subscriptions", "account_subscriptions", "billing_actions", "payments"} & set(tagged)


def test_the_stopped_run_wrote_tagged_rows_only_and_its_removal_leaves_nothing_behind(gated):
    assert gated.after_stop.untagged == gated.before
    assert sum(gated.after_stop.tagged.values()) > 0
    assert gated.after_removal == gated.before


def test_the_seed_left_the_gates_setting_as_it_found_it(gated):
    assert gated.setting_after_stop == ",".join(GATED_ROLES)


# ---- 2. sign-up, and what an unpaid account can do -------------------------------------------------------

@pytest.mark.parametrize("role", GATED_ROLES)
def test_sign_up_refuses_the_free_plan_and_accepts_no_plan_named(gated, role):
    from core import paywall_gate

    seen = gated.signups[role]
    assert seen.free == (422, "plan_required")
    assert seen.accepted == (200, "")
    # The account is recorded on its role's own paid plan, with payment pending, in a workspace of its own.
    assert seen.row["subscription_plan_code"] == paywall_gate.DEFAULT_PLANS[role]
    assert seen.row["subscription_status"] == "pending_payment"
    assert seen.row["workspace"] == "private" and seen.row["signup_source"] == "marketplace"
    assert seen.asked_to_pay is True


@pytest.mark.parametrize("role", GATED_ROLES)
def test_an_unpaid_account_can_read_its_own_account_and_its_barn_access_page_and_nothing_else_asked(gated, role):
    can = gated.signups[role].can
    assert {step for step, answer in can.items() if answer[0] == 200} == OPEN_TO_AN_UNPAID_ACCOUNT
    assert {answer for step, answer in can.items() if step not in OPEN_TO_AN_UNPAID_ACCOUNT} == {REFUSED}


def test_a_horse_owner_and_a_trainer_who_signed_up_cannot_create_a_barn_at_all(gated):
    assert gated.signups["horse_owner"].barn == (403, "horse_owner_cannot_create_barn")
    assert gated.signups["trainer"].barn == (403, "trainer_cannot_create_barn")


# ---- 3. test only: a platform administrator's comp -------------------------------------------------------

def test_a_comp_naming_the_owners_own_workspace_before_any_barn_exists_is_refused_and_so_is_the_barn(gated):
    """Both answers. The owner's own workspace has no record until a checkout (or a comp of a person's plan)
    makes one, and a barn plan is comped only to a barn that exists; naming the person is refused too."""
    comp = gated.comp
    assert comp.workspace_exists_before == 0
    assert comp.naming_the_workspace == (404, "comp_target_missing")
    assert comp.naming_the_person == (422, "comp_target")
    assert comp.creation == REFUSED
    assert comp.plans_after == 0


def test_once_the_owners_workspace_exists_a_comped_barn_plan_lets_the_barn_be_made_and_moves_to_it(gated):
    later = gated.later
    assert later.persons_plan == (200, "") and later.workspace_exists == 1
    assert later.naming_the_workspace == (200, "")
    assert later.asked_to_pay is False
    assert later.creation == (201, "")
    assert later.manages == (200, "")
    plan = later.plan_on_the_barn
    assert (plan.get("plan_tier_code"), plan.get("status"), plan.get("billing_provider")) == (
        gated.barn_plan, "active", "comped")
    assert later.plans_left_on_the_workspace == 0


def test_what_the_test_comped_was_removed_with_everything_else(gated):
    assert gated.after_comps == gated.before


# ---- 4. the barn exists; then the gate goes on -----------------------------------------------------------

def test_when_the_gate_goes_on_the_barns_management_is_refused_and_the_people_it_invited_are_not(gated):
    cast = gated.cast
    assert gated.ungated.built == [pack.NAME for pack in all_packs() if pack is not quirks]
    refused, let_in = set(), set()
    for person in cast.sign_ins():
        seen = gated.barn_exists[person.key]
        assert seen.reads, person.role
        if seen.app_role in MANAGEMENT:
            assert seen.asked_to_pay is True and set(seen.reads) == {REFUSED}, person.role
            refused.add(person.role)
        else:
            assert seen.asked_to_pay is False and {status for status, _ in seen.reads} == {200}, person.role
            let_in.add(person.role)
    # Whoever makes a barn, and a manager the barn invites, manage it; everyone else the barn invites does not.
    makers = {person.role for person in cast.sign_ins()
              if person.arrives in (casting.CREATES_FIRST_BARN, casting.CREATES_SECOND_BARN)}
    assert refused == makers | {person.role for person in cast.sign_ins() if person.app_role == "barn_manager"}
    assert let_in == {person.role for person in cast.sign_ins()} - refused and let_in


def test_a_person_with_no_account_cannot_be_recorded_while_the_barns_management_is_refused(gated):
    assert gated.record_by_manager == REFUSED


def test_the_seed_made_no_plan_no_comp_and_no_platform_administrator(gated):
    assert not {"subscriptions", "account_subscriptions", "billing_actions", "payments"} & set(gated.ungated.rows)
    assert gated.platform_roles == 0


def test_the_seeds_own_code_names_no_admin_or_billing_route_and_no_gate_setting():
    """The seed never changes a setting, comps a plan or acts as a platform administrator: nothing in the code
    that talks to the app names such a route, and nothing but the gap list's words names the gate."""
    scripts = BACKEND / "scripts"
    talks_to_the_app = sorted((scripts / "sample_barn" / "packs").glob("*.py")) + [
        scripts / "sample_barn" / name for name in ("run.py", "driver.py", "settings.py", "sends.py", "locks.py")
    ] + [scripts / "seed_sample_barn.py"]
    for path in talks_to_the_app:
        source = path.read_text(encoding="utf-8")
        for word in ("/admin", "/billing", "/subscriptions", "checkout", "platform_role", "PAYWALL"):
            assert word not in source, f"{path.name} names {word}"
    for path in sorted((scripts / "sample_barn").rglob("*.py")) + [scripts / "seed_sample_barn.py"]:
        assert not re.search(r"environ\[[^\]]*PAYWALL|setenv\([^)]*PAYWALL|PAYWALL_GATE_DISABLED",
                             path.read_text(encoding="utf-8")), path.name


# ---- 5. the barns made another way -----------------------------------------------------------------------

def test_one_function_hands_the_packs_each_barn_and_its_owners_session(gated):
    """With that one function replaced, every pack built and every check passed, the gate on throughout: nothing
    after it depends on how the barn came to exist."""
    cast = gated.cast
    makers = [cast.arriving(casting.CREATES_FIRST_BARN)[0].key, cast.arriving(casting.CREATES_SECOND_BARN)[0].key]
    assert [key for key, _, _ in gated.handed] == makers
    assert {barn_id for _, barn_id, _ in gated.handed} == set(gated.other_way_barns)
    assert gated.other_way.built == [pack.NAME for pack in all_packs() if pack is not quirks]
    assert gated.other_way.foreign == {}
    assert gated.other_way_problems == []


def test_only_that_function_signs_anyone_up_or_creates_a_barn():
    packs = BACKEND / "scripts" / "sample_barn" / "packs"
    for route, owner in (("/auth/signup", "sign_up"), ("/barn-access/create", "open_barn")):
        calling = [path.name for path in sorted(packs.glob("*.py")) if route in path.read_text(encoding="utf-8")]
        assert calling == ["people.py"], route
        source = (packs / "people.py").read_text(encoding="utf-8")
        assert source.count(f'"{route}"') == 1, route
        body = source[source.index(f"def {owner}("):]
        body = body[:body.index("\ndef ", 1)]
        assert f'"{route}"' in body, f"{route} is called outside {owner}"
    # One call site of the function, beside its own definition.
    assert (packs / "people.py").read_text(encoding="utf-8").count("barn_and_owner(") == 2


# ---- the gap list's account of it ------------------------------------------------------------------------

def test_the_gap_list_has_one_line_for_each_kind_of_sample_person_who_signs_in(gated):
    roles = [role for line in gaps.GATE for role in line.roles]
    assert sorted(roles) == sorted({person.role for person in gated.cast.sign_ins()})
    assert len(set(roles)) == len(roles)
    for line in gaps.GATE:
        assert line.who and line.open_path and line.seed_can


def test_the_gap_list_says_what_was_measured_for_each_kind_of_person(gated):
    cast = gated.cast
    for person in cast.sign_ins():
        line = gaps.gate_line(person.role)
        seen = gated.barn_exists[person.key]
        # Where the barn exists and has no plan: refused, or let in.
        assert line.where_the_barn_exists == (REFUSED if set(seen.reads) == {REFUSED} else None), person.role
        if person.arrives in (casting.CREATES_FIRST_BARN, casting.CREATES_SECOND_BARN):
            # From an empty target: the step the seed stops at.
            assert line.from_empty == (f"{gated.stopped.method} {gated.stopped.path}", gated.stopped.status,
                                       gated.stopped.code)
        else:
            assert line.from_empty is None, "an invited person is never reached: there is no barn to invite them to"


def test_the_gap_list_prints_the_gate_with_each_step_status_and_code(gated):
    words = "\n".join(gaps.lines())
    assert GATE_SETTING in words
    assert "POST /barn-access/create answers 402 (payment_required)" in words
    assert "plan_required" in words and "horse_owner_cannot_create_barn" in words
    assert "trainer_cannot_create_barn" in words and "comp_target_missing" in words
    for line in gaps.GATE:
        assert line.who in words
