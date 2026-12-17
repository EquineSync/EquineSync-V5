"""Payment before access (``core/paywall_gate``), measured against the sample barn's people and barns.

``PAYWALL_GATE_ROLES`` names ``barn_owner``, ``horse_owner`` and ``trainer``. One fixture does five things against
the app's own test database, records every answer, and removes what it made after each; each test looks at one.

1. The seed itself, from an empty target. It stops cleanly at the barns' creation, names the barn makers who wait
   for a plan, and writes nothing past the barn step; the removal that follows must leave every collection as it
   was.
2. By hand, a sample person in each role the gate names signs up on the public route: with the free plan named,
   and with no plan named. Then what the account can do before anything is paid.
3. In the test only, never in the seed: a platform administrator comps a barn plan to the unpaid barn owner,
   naming the owner's own workspace before any barn exists, and the barn's creation is tried. Then the same once
   the workspace exists.
4. The barn is made first, with the gate off; then the gate goes on, and each sample person's reads are called.
5. The gate on, from an empty target, run after run with the same cast and settings: the first run waits; a run
   repeated before any plan exists signs the makers in and waits again; the test's administrator gives the first
   barn's maker a plan, and the next run makes that barn and waits for the second; then the second's plan, and
   the next run carries on and builds everything. A refresh keeps the barns and their plans and makes neither
   again; ``teardown --all`` removes them, and every row of a plan or a comp stays.

The seed never changes a setting, never writes a plan or a comp, and never signs in as a platform administrator.
Every comp here is made by the test, on the app's admin billing router with a stand-in for the administrator's
session (as ``tests/test_admin_comped_plans.py`` does). In steps 2 and 3 the comps are tagged (they run inside the
test's tagging, so the removal takes them); in step 5 they are made between two runs, outside it, without the tag,
as on a real target. ``gaps.GATE`` is the gap list's account of all this, and the last tests hold it to what was
measured.

Expectations about people are read from the cast fixture. No person, horse or barn is named in a test id.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.sample_barn import cast as casting
from scripts.sample_barn import clock, gaps, kept, locks, screens, sends, settings, tags, teardown
from scripts.sample_barn import run as running
from scripts.sample_barn.driver import Driver, StepFailed
from scripts.sample_barn.packs import all_packs, intake, orders, people, quirks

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

#: The packs whose switches this module leaves off: the staff notes, and the office's two (the vet's order and the
#: intake), which ``test_sample_barn_office.py`` turns on.
LEFT_OFF = (quirks, orders, intake)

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


#: The collections whose untagged rows a refresh must leave exactly as they are: a plan's, a comp's, and the audit
#: trail.
PLAN_AND_AUDIT = ("subscriptions", "account_subscriptions", "account_usage_limits", "billing_actions", "audit_log")
CREATE = "/api/barn-access/create"
SIGN_UP = "/api/auth/signup"


def _untagged_in(database, names):
    """The untagged rows of the collections ``names``, by collection, as ``teardown.snapshot`` gives them."""
    every = _untagged(database)
    return {name: every.get(name, []) for name in names}


def _made_audit(database):
    """The audit rows of how each kept barn was made (``kept.MADE_AUDIT``), with the tag or without: (barn, action,
    tagged, row), sorted."""
    rows = database.audit_log.find({"barn_id": {"$in": kept.kept_barns(database)},
                                    "action": {"$in": list(kept.MADE_AUDIT)}})
    return sorted((row["barn_id"], row["action"], tags.is_tagged(row), repr(sorted(row.items())))
                  for row in rows)


def _spy(client, calls):
    """A stand-in for the client's ``request`` that records each request as (method, path, status, code) and hands
    the answer back unchanged."""
    request = client.request

    def spied(method, url, *args, **kwargs):
        response = request(method, url, *args, **kwargs)
        calls.append((str(method).upper(), str(url).split("?")[0], *_answer(response)))
        return response
    return spied


class _Log(logging.Handler):
    """Every log line the app and the seed write while it is attached, as written."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.lines = []

    def emit(self, record) -> None:
        try:
            self.lines.append(record.getMessage())
        except Exception:
            self.lines.append(str(record.msg))


def _run(app_client, database, env, cast):
    """One seed run, every request it makes recorded: what it reported, what it asked, and what it left. Every
    run is given the same ``env`` and ``cast``: the inputs of the first."""
    calls = []
    app_client.request = _spy(app_client, calls)
    try:
        report = running.seed(app_client, database, env, cast, clock.Anchor(ANCHOR))
    finally:
        del app_client.request
    return SimpleNamespace(report=report, calls=calls, makers=kept.makers(database),
                           accounts=sorted(row["id"] for row in database.users.find(tags.TAG_FILTER, {"id": 1})),
                           tagged=teardown.count_tagged(database))


def _creations(run):
    return [tuple(answer) for method, path, *answer in run.calls if (method, path) == ("POST", CREATE)]


def _sign_ups(run):
    return [tuple(answer) for method, path, *answer in run.calls if (method, path) == ("POST", SIGN_UP)]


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
        for switch in (*orders.SWITCHES, *intake.SWITCHES):  # and the office's two packs' routes, whatever the shell says
            patch.delenv(switch.setting, raising=False)
        seen.covers = paywall_gate.snapshot()
        env = {**os.environ, locks.SECOND_SETTING: database.name, settings.PASSWORD_SETTING: PASSWORD,
               settings.ADDRESS_DOMAINS_SETTING: FIXTURE_DOMAINS}
        seen.before = teardown.snapshot(database)
        try:
            # 1. The seed itself, from an empty target.
            seen.first = _run(app_client, database, env, cast)
            seen.after_stop = SimpleNamespace(tagged=teardown.count_tagged(database), untagged=_untagged(database),
                                              written=sorted(name for name in database.list_collection_names()
                                                             if database[name].count_documents({})))
            seen.setting_after_stop = os.environ.get(GATE_SETTING)
            running.remove(database, env, everything=True)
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
            running.remove(database, env, everything=True)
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
            running.remove(database, env, everything=True)
            seen.before_step_5 = teardown.snapshot(database)

            # 5. The gate on, from an empty target, run after run with the same cast and settings. The comps are
            #    the test's, made between two runs and outside the seed's tagging: untagged, as on a real target.
            log = _Log()
            logging.getLogger().addHandler(log)
            try:
                makers = [(slot, cast.arriving(arrives)[0]) for slot, arrives in people.MAKERS]
                runs = seen.runs = SimpleNamespace(makers=makers, comps={}, workspaces={}, mirrors_comped={},
                                                   mirrors_made={})

                def give_a_plan(slot):
                    """The test's administrator gives the ``slot`` barn's maker a plan: the person's own plan, which
                    makes the account's workspace, then a barn plan on that workspace."""
                    row = database.users.find_one({"id": kept.makers(database)[slot].user_id})
                    runs.comps[slot] = (comp(plan_tier_code=paywall_gate.DEFAULT_OWNER_PLAN, user_id=row["id"]),
                                        comp(plan_tier_code=barn_plan, barn_id=row["barn_id"]))
                    runs.workspaces[slot] = row["barn_id"]
                    runs.mirrors_comped[slot] = workspace_mirrors(slot)

                def workspace_mirrors(*slots):
                    """The plan mirror rows keyed by the own workspaces of the ``slots`` barns' makers (all of them
                    where none is named), by collection."""
                    ids = [runs.workspaces[slot] for slot in slots or runs.workspaces]
                    return {name: database[name].count_documents({"account_id": {"$in": ids}})
                            for name in kept.PLAN_ROWS}

                runs.waits = _run(app_client, database, env, cast)
                runs.waits_again = _run(app_client, database, env, cast)
                untagged = _untagged(database)
                give_a_plan("first")
                runs.waits_for_second = _run(app_client, database, env, cast)
                runs.mirrors_made["first"] = workspace_mirrors("first")
                runs.tagged_after_one = sorted(runs.waits_for_second.tagged)
                give_a_plan("second")
                runs.untagged_since_comps = {name: [row for row in rows if row not in untagged.get(name, [])]
                                             for name, rows in _untagged(database).items()}
                runs.resumed = _run(app_client, database, env, cast)
                runs.mirrors_made["second"] = workspace_mirrors("second")
                # Seeded for the pinned day, not the day this runs: the reads that follow the app's clock are not
                # made.
                runs.resumed_problems = running.check(app_client, database, env, cast, today=False)
                runs.barns = {maker.slot: database.barns.find_one({"id": maker.barn_id})
                              for maker in kept.makers(database).values()}
                runs.plans_before_refresh = _untagged_in(database, PLAN_AND_AUDIT)
                runs.made_audit_before_refresh = _made_audit(database)
                runs.refreshed = _run(app_client, database, env, cast)
                runs.plans_after_refresh = _untagged_in(database, PLAN_AND_AUDIT)
                runs.made_audit_after_refresh = _made_audit(database)
                runs.barns_after_refresh = {slot: database.barns.find_one({"id": row["id"]})
                                            for slot, row in runs.barns.items()}
                hands = Driver(app_client, cast.private_words())
                with sends.nothing_leaves(), tags.tagging(database.name, on_insert=sends.claim_new_notice,
                                                          on_update=sends.keep_notice_claim):
                    runs.me = {slot: hands.sign_in(person.key, person.email, PASSWORD).get("/auth/me")
                               for slot, person in makers}
                runs.problems_after_refresh = running.check(app_client, database, env, cast, today=False)
                runs.untagged_before_all = _untagged(database)
                runs.everything = running.remove(database, env, everything=True)
                runs.untagged_after_all = _untagged(database)
                runs.mirrors_after_all = workspace_mirrors()
                runs.tagged_after_all = teardown.count_tagged(database)
            finally:
                logging.getLogger().removeHandler(log)
            seen.log = log.lines
            yield seen
        finally:
            running.remove(database, env, everything=True)
            seen.at_the_end = teardown.snapshot(database)
            _emptied(database)
            # What stays is what the test's own comps of step 5 wrote: the rows of a plan or a comp, which no
            # removal takes.
            since = getattr(getattr(seen, "runs", None), "untagged_since_comps", {})
            made = {(name, row["_id"]) for name, rows in since.items() for row in rows}
            stayed = {(name, row["_id"]) for name, rows in seen.at_the_end.items() for row in rows}
            assert stayed - {(name, row["_id"]) for name, rows in seen.before.items() for row in rows} <= made, (
                "the gate tests left rows behind that the test's comps did not write")
            assert all(row in seen.at_the_end.get(name, []) for name, rows in seen.before.items() for row in rows)


# ---- 1. the seed, from an empty target -------------------------------------------------------------------

def test_the_gate_covers_the_three_roles_named(gated):
    assert gated.covers["off"] is False and gated.covers["roles"] == sorted(GATED_ROLES)
    assert gated.covers["unrecognised"] == []


def _waiting(gated):
    """The barn makers as a waiting report names them: (slot, the cast's role), in the order the barns are made."""
    return [(slot, person.role) for slot, person in gated.runs.makers]


def test_on_a_gated_target_the_seed_stops_cleanly_at_the_barns_creation_and_names_the_makers_who_wait(gated):
    first = gated.first
    assert first.report.waiting == _waiting(gated)
    assert _sign_ups(first) == [(200, "")] * 2
    assert _creations(first) == [REFUSED] * 2, "each barn maker is tried before the run stops"
    assert first.report.built == [] and first.report.foreign == {}
    lines = first.report.lines()
    assert [line for line in lines if line.startswith(running.WAITING)]
    assert [line for line in lines if line.startswith("  the ")] == [
        f"  the {slot} barn's maker: the cast's {role}" for slot, role in _waiting(gated)]


def test_the_stopped_run_made_the_makers_accounts_and_wrote_nothing_past_the_barn_step(gated):
    tagged = gated.after_stop.tagged
    assert tagged.get("users") == 2 and tagged.get(kept.COLLECTION) == 2 and "barns" not in tagged
    assert sorted(maker.user_id for maker in gated.first.makers.values()) == gated.first.accounts
    assert {maker.barn_id for maker in gated.first.makers.values()} == {None}
    # The sign-ups' own writes (the accounts, their sessions and address-confirmation tokens, the audit trail) and
    # the seed's record of each barn maker: no plan, no comp, and nothing a later step writes.
    assert gated.after_stop.written == sorted(["audit_log", "auth_tokens", kept.COLLECTION, "refresh_tokens", "users"])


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
    assert gated.ungated.built == [pack.NAME for pack in all_packs() if pack not in LEFT_OFF]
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


def test_the_barn_made_with_the_gate_off_was_removed_with_everything_else(gated):
    assert gated.before_step_5 == gated.before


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


# ---- 5. run after run: waiting, the plans, the resume, a refresh, teardown --all ----------------------------

#: Where a barn's row holds its plan: what the plan's move onto the barn wrote (``core/barn_plan``).
PLAN_ON_THE_BARN = ("subscription_id", "subscription_tier_code", "subscription_entitlements")
#: The app's own writes, at one barn's creation, to rows the comp made (measured): the comped plan moves onto the
#: new barn and the maker's workspace records where it went (``core/barn_plan``). A run counts them as writes to rows
#: it did not make; no removal undoes them.
MOVED_AT_CREATION = {"account_subscriptions": 1, "account_usage_limits": 1, "barns": 1, "subscriptions": 4}


def test_a_run_repeated_before_any_plan_exists_signs_the_makers_in_and_waits_again(gated):
    runs = gated.runs
    assert runs.waits.report.waiting == runs.waits_again.report.waiting == _waiting(gated)
    assert _sign_ups(runs.waits) == [(200, "")] * 2
    assert _sign_ups(runs.waits_again) == [], "no second sign-up"
    assert _creations(runs.waits_again) == [REFUSED] * 2
    assert runs.waits_again.accounts == runs.waits.accounts and len(runs.waits.accounts) == 2
    assert runs.waits_again.makers == runs.waits.makers
    assert runs.waits_again.report.kept_first == {kept.COLLECTION: 2, "users": 2}
    assert runs.waits_again.report.built == [] and runs.waits_again.report.foreign == {}


def test_with_one_maker_given_a_plan_the_run_makes_that_barn_only_and_waits_for_the_other(gated):
    runs = gated.runs
    assert runs.comps["first"] == ((200, ""), (200, ""))
    one = runs.waits_for_second
    assert one.report.waiting == _waiting(gated)[1:]
    assert _sign_ups(one) == [] and _creations(one) == [(201, ""), REFUSED]
    assert one.makers["first"].barn_id and one.makers["second"].barn_id is None
    assert one.report.built == []
    # The barn step's writes and no other: the first barn, its maker's membership of it and its plan's rows, and the
    # sign-ins. The address-confirmation tokens went with the refresh: only a sign-up makes them.
    assert runs.tagged_after_one == sorted(["account_memberships", "account_subscriptions", "account_usage_limits",
                                            "audit_log", "barns", kept.COLLECTION, "refresh_tokens", "users"])
    assert one.tagged["barns"] == 1
    assert one.report.foreign == MOVED_AT_CREATION


def test_once_every_maker_has_a_plan_the_run_carries_on_from_the_same_inputs_and_builds_everything(gated):
    """The same cast and settings as the first run, and the one function of the seed that hands the packs a barn
    and its owner's session: every pack whose switch is on built and every check passed, the gate on throughout."""
    runs = gated.runs
    assert runs.comps["second"] == ((200, ""), (200, ""))
    resumed = runs.resumed
    assert resumed.report.waiting == []
    assert _sign_ups(resumed) == [] and _creations(resumed) == [(201, "")], "the first barn is not made again"
    assert resumed.report.built == [pack.NAME for pack in all_packs() if pack not in LEFT_OFF]
    assert resumed.makers["first"] == runs.waits_for_second.makers["first"]
    assert resumed.accounts and set(runs.waits.accounts) <= set(resumed.accounts)
    assert {maker.barn_id for maker in resumed.makers.values()} == set(runs.barns[slot]["id"] for slot in runs.barns)
    assert {row["source"] for row in runs.barns.values()} == {"self_serve_signup"}
    assert resumed.report.foreign == MOVED_AT_CREATION, "the second barn's creation only"
    assert runs.resumed_problems == []


def test_a_refresh_keeps_the_barns_and_their_plans_and_makes_neither_again(gated):
    runs = gated.runs
    refreshed = runs.refreshed
    assert _sign_ups(refreshed) == [] and _creations(refreshed) == []
    assert refreshed.report.waiting == [] and refreshed.report.built == runs.resumed.report.built
    assert refreshed.makers == runs.resumed.makers
    assert refreshed.report.kept_first == {"account_memberships": 2, "account_subscriptions": 2,
                                           "account_usage_limits": 2, "audit_log": 4, "barns": 2,
                                           kept.COLLECTION: 2, "users": 2}
    # The record of how each kept barn was made, its creation and its plan's move onto it, stays with the barn.
    assert [(barn, action) for barn, action, _, _ in runs.made_audit_before_refresh] == sorted(
        (maker.barn_id, action) for maker in refreshed.makers.values() for action in kept.MADE_AUDIT)
    assert runs.made_audit_after_refresh == runs.made_audit_before_refresh
    assert {slot: me.get("barn_id") for slot, me in runs.me.items()} == {
        slot: maker.barn_id for slot, maker in refreshed.makers.items()}
    for slot, barn in runs.barns.items():
        assert barn.get("subscription_tier_code") == gated.barn_plan, slot
        assert {key: runs.barns_after_refresh[slot].get(key) for key in PLAN_ON_THE_BARN} == {
            key: barn.get(key) for key in PLAN_ON_THE_BARN}, slot
    for name in PLAN_AND_AUDIT:
        assert runs.plans_after_refresh[name] == runs.plans_before_refresh[name], name
    assert refreshed.report.foreign == {}
    assert runs.problems_after_refresh == []


def test_teardown_all_removes_the_kept_rows_and_leaves_every_plan_comp_and_audit_row_and_says_so(gated):
    runs = gated.runs
    everything = runs.everything
    assert runs.tagged_after_all == {} and everything["kept"] == {}
    for name in (*PLAN_AND_AUDIT, "barns", "users"):
        assert runs.untagged_after_all.get(name, []) == runs.untagged_before_all.get(name, []), name
    assert everything["plans"] == {"barns": 2, "billing_actions": 4, "subscriptions": 2}
    lines = running.plans_lines(everything["plans"], everything=True)
    assert "point at a barn or an account just removed" in lines[0] and "needs a new plan" in lines[0]


def test_the_plan_mirrors_a_comp_writes_for_a_makers_own_workspace_go_when_the_barn_is_made(gated):
    """A barn plan comped on a barn maker's own workspace writes that workspace's plan mirrors, keyed by its id. The
    barn's creation moves the plan onto the barn, and the app derives the workspace's mirrors again from the plan
    the workspace still holds: it holds none, so they go (``core/barn_plan._refresh_mirrors``). None is left after
    ``teardown --all`` either, so its plans report, which also counts these two collections by the personal
    workspaces the sample accounts own, finds none of them."""
    runs = gated.runs
    one, none = dict.fromkeys(kept.PLAN_ROWS, 1), dict.fromkeys(kept.PLAN_ROWS, 0)
    assert runs.mirrors_comped == {"first": one, "second": one}
    assert runs.mirrors_made == {"first": none, "second": none}
    assert runs.mirrors_after_all == none
    assert not set(kept.PLAN_ROWS) & set(runs.everything["plans"])


def test_no_credential_appears_in_a_report_or_in_the_log(gated):
    runs = gated.runs
    reports = [run.report for run in (gated.first, runs.waits, runs.waits_again, runs.waits_for_second,
                                      runs.resumed, runs.refreshed)]
    texts = [line for report in reports for line in report.lines()]
    assert texts and gated.log
    for text in texts + gated.log:
        assert PASSWORD not in text and "eyJ" not in text, "no password and no session token"
    sheet = json.loads(FIXTURE.read_text(encoding="utf-8"))
    names = {row["name"] for row in sheet["horses"]} | {sheet["barn"]["name"], sheet["barn"]["second_barn"]}
    for row in sheet["people"]:
        names |= {row[field] for field in ("display_name", "email", "phone") if row.get(field)}
    assert not [line for line in texts if any(name in line for name in names)]
    # A person's key, and each part of their name, in any case: in the fixture a key is a first name.
    words = set()
    for row in sheet["people"]:
        words |= {row["key"].lower()} | {part.lower() for part in row["display_name"].split() if len(part) >= 3}
    assert not [line for line in texts if words & set(re.findall(r"[a-z0-9_]+", line.lower()))]


def test_only_a_payment_required_refusal_of_a_barn_is_a_clean_stop_and_any_other_answer_but_201_fails():
    """``open_barn`` on a stand-in session: a 201 hands back the barn's id; a 402 with the app's
    ``payment_required`` hands back nothing, a clean stop; anything else raises the step's failure."""
    class Answer:
        def __init__(self, status, body):
            self.status_code, self._body = status, body

        def json(self):
            return self._body

    class Session:
        def __init__(self, answer):
            self.answer, self.asked = answer, []

        def request(self, method, path, **kwargs):
            self.asked.append((method, path))
            return self.answer

    run = SimpleNamespace(driver=Driver(None), cast=SimpleNamespace(time_zone="America/New_York"))
    made = Session(Answer(201, {"barn": {"id": "barn-made"}}))
    assert people.open_barn(run, made, "a barn") == "barn-made"
    assert made.asked == [("POST", "/barn-access/create")]
    assert people.open_barn(run, Session(Answer(402, {"detail": {"code": "payment_required"}})), "a barn") is None
    others = ((402, {"detail": {"code": "another_code"}}), (402, {}), (403, {"detail": {"code": "payment_required"}}),
              (409, {"detail": {"code": "barn_exists"}}), (200, {"barn": {"id": "x"}}),
              (503, {"detail": "not created"}))
    for status, body in others:
        with pytest.raises(StepFailed) as failed:
            people.open_barn(run, Session(Answer(status, body)), "a barn")
        assert (failed.value.method, failed.value.path, failed.value.status) == ("POST", "/barn-access/create", status)


@pytest.mark.parametrize("word", ["pay", "MEN", "Ent", "requi", "red"])
def test_the_clean_stop_reads_the_apps_own_code_whatever_words_the_run_keeps_out_of_what_it_shows(word):
    """The run takes the cast's private words out of every answer it shows (a part of a name can sit inside the
    app's code). The stop at the 402 is told by the code as the app gave it, so a cast whose names hold such a word
    still stops cleanly; another refusal still fails, and shows the code with the word taken out."""
    class Answer:
        def __init__(self, status, body):
            self.status_code, self._body = status, body

        def json(self):
            return self._body

    class Session:
        def __init__(self, answer):
            self.answer = answer

        def request(self, method, path, **kwargs):
            return self.answer

    run = SimpleNamespace(driver=Driver(None, (word,)), cast=SimpleNamespace(time_zone="America/New_York"))
    assert people.open_barn(run, Session(Answer(402, {"detail": {"code": "payment_required"}})), "a barn") is None
    with pytest.raises(StepFailed) as failed:
        people.open_barn(run, Session(Answer(409, {"detail": {"code": "payment_required_elsewhere"}})), "a barn")
    assert failed.value.status == 409 and word.lower() not in failed.value.code.lower()
    assert f"({failed.value.code})" in str(failed.value)


@pytest.mark.parametrize("status", [401, 503])
def test_a_recorded_barn_maker_who_cannot_sign_in_stops_as_not_kept_and_another_failure_fails_the_step(
        mongo_db, status):
    """A barn maker the seed recorded signs in again, from the same inputs. Where the app refuses the sign-in
    (the cast's address or the password setting changed since), no plain teardown helps: the run stops as for a
    kept account that is not the cast's, which points at ``teardown --all``. Any other failure is the step's."""
    kept.record_account(mongo_db, "first", "user-recorded")

    class Hands:
        def sign_in(self, key, email, password):
            raise StepFailed("POST", "/auth/login", status, "a code")

    run = SimpleNamespace(database=mongo_db, driver=Hands(), password=lambda key: "not-a-real-password")
    person = SimpleNamespace(key="a_working_key", email="unused")
    expected = people.NotKept if status == 401 else StepFailed
    with pytest.raises(expected) as stopped:
        people.barn_and_owner(run, "first", person, "a barn", "an address", "a role")
    if status == 401:
        assert stopped.value.slot == "first" and "cannot sign in" in str(stopped.value)
    else:
        assert stopped.value.status == 503
    assert kept.makers(mongo_db) == {"first": kept.Maker("first", "user-recorded", None)}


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
            answers = set(_creations(gated.first))
            assert len(answers) == 1
            assert line.from_empty == ("POST /barn-access/create", *answers.pop())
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
