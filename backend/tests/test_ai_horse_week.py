"""FF-38-R011, Owner O1: "How was my horse's week?" (AI_FEATURES=assistant_horse_week).

Actual routes and parser with an in-memory DB; no provider, network or Mongo.
"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json

import pytest
from fastapi.testclient import TestClient

from services.ai_draft_extractor import normalize_draft_payload
from test_ai_care_checklists import environment  # noqa: F401  (autouse key setup)
from test_ai_draft_pipeline import app_for
from test_ai_lesson_prep import DB

ROOT = "/api/ai/summaries/horse-week"
NOW = datetime.now(timezone.utc)
TODAY = NOW.date().isoformat()
OLD = (NOW - timedelta(days=20)).date().isoformat()
RECENT = (NOW - timedelta(days=1)).isoformat()


def _clock():
    """The clock as each test builds its data, not as the module was imported."""
    global NOW, TODAY, OLD, RECENT
    NOW = datetime.now(timezone.utc)
    TODAY = NOW.date().isoformat()
    OLD = (NOW - timedelta(days=20)).date().isoformat()
    RECENT = (NOW - timedelta(days=1)).isoformat()


class Extractor:
    def __init__(self):
        self.calls = []

    async def extract(self, **kwargs):
        self.calls.append(deepcopy(kwargs))
        points = [{"source_ids": ["training:t1"], "text": "June did flatwork this week."},
                  {"source_ids": ["vet:v1"], "text": "The vet's record is titled Lameness check."},
                  {"source_ids": ["training:hidden"], "text": "Invented."}]
        return normalize_draft_payload({"cited_summary": {"points": points}}, source_type="cited_summary")


def setup(*, role="horse_owner", plan="individual_owner", status="active", owner="owner-a", active_barn=None):
    _clock()
    db = DB()
    actor = {"id": "owner-a", "barn_id": "barn", "role": role, "email_verified": True,
             "subscription_plan_code": plan, "subscription_status": status}
    db.users.rows = [deepcopy(actor)]
    if active_barn:  # the request names another barn the account belongs to (X-Active-Barn)
        actor["barn_id"] = active_barn
    db.barns.rows = [{"id": "barn", "status": "active", "timezone": "UTC"}]
    db.horses.rows = [{"id": "h1", "barn_id": "barn", "name": "Juniper", "barn_name": "June", "owner_id": owner},
                      {"id": "h2", "barn_id": "barn", "name": "Not mine", "owner_id": "someone-else"}]
    db.riders.rows = [{"id": "r-mia", "barn_id": "barn", "full_name": "Mia Lowe", "age": 11}]
    db.training.rows = [
        {"id": "t1", "barn_id": "barn", "horse_id": "h1", "owner_visible": True, "date": TODAY, "discipline": "flatwork",
         "exercises": "Mia rode the serpentines", "notes": "internal staff note", "trainer_name": "Pat"},
        {"id": "hidden", "barn_id": "barn", "horse_id": "h1", "owner_visible": False, "date": TODAY, "exercises": "not shared"},
        {"id": "t-old", "barn_id": "barn", "horse_id": "h1", "owner_visible": True, "date": OLD, "exercises": "last month"},
    ]
    db.owner_updates.rows = [
        {"id": "u1", "barn_id": "barn", "horse_id": "h1", "status": "published", "visibility": "owner_facing",
         "published_at": RECENT, "kind": "routine", "body": "June was a star.",
         "audience_user_ids": [owner]},   # FF-11-R005, FF11-1: published to the horse's owner of the time
        {"id": "u-draft", "barn_id": "barn", "horse_id": "h1", "status": "draft", "visibility": "owner_facing",
         "published_at": RECENT, "body": "draft text"},
    ]
    db.vet_records.rows = [{"id": "v1", "barn_id": "barn", "horse_id": "h1", "date": TODAY, "title": "Lameness check", "notes": "private clinical note"}]
    db.medications.rows = [{"id": "m1", "barn_id": "barn", "horse_id": "h1", "name": "Bute", "dosage": "1 g", "frequency": "daily"}]
    db.injuries.rows = [{"id": "i1", "barn_id": "barn", "horse_id": "h1", "title": "Heel bruise", "status": "open"},
                        {"id": "i-old", "barn_id": "barn", "horse_id": "h1", "title": "Healed cut", "status": "resolved"}]
    db.wellness.rows = [{"id": "w1", "barn_id": "barn", "horse_id": "h1", "created_at": RECENT, "status": "ok", "score": 3, "summary": "Bright and eating"}]
    db.horse_documents.rows = [{"id": "d1", "horse_id": "h1", "status": "uploaded", "created_at": RECENT, "title": "Coggins 2026",
                                "kind": "coggins", "storage_key": "secret/key", "issuer": "Dr. Typed Name", "issuer_entry": "typed"}]
    extractor = Extractor()
    return db, extractor, TestClient(app_for(db, actor, extractor=extractor))


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("AI_FEATURES", "assistant_horse_week")


def test_switch_off_refuses_every_route():
    _, _, client = setup()
    for path in ("/offered", "/context?subject=h1", "/jobs"):
        assert client.get(ROOT + path).status_code == 404


@pytest.mark.parametrize("role", ["barn_manager", "trainer", "groom", "rider"])
def test_only_horse_owners_may_ask(on, role):
    _, _, client = setup(role=role)
    assert client.get(ROOT + "/offered").status_code == 403


@pytest.mark.parametrize("plan,status", [("free", "active"), ("individual_owner", "canceled"), (None, None)])
def test_only_paid_owner_plans_may_ask(on, plan, status):
    _, _, client = setup(plan=plan, status=status)
    assert client.get(ROOT + "/offered").status_code == 403


def test_an_active_owner_subscription_row_also_counts(on):
    db, _, client = setup(plan=None, status=None)
    db.subscriptions.rows = [{"owner_user_id": "owner-a", "plan_tier_code": "private_owner_plus", "status": "active",
                              "updated_at": RECENT}]
    assert client.get(ROOT + "/offered").json()["offered"] is True


@pytest.mark.parametrize("tier", ["starter_barn", "advanced_barn", "elite_barn", "enterprise", "community_program"])
def test_a_free_owner_at_a_paid_barn_may_ask(on, tier):
    """Founder B26c: any paid coverage, the owner's own plan or the horse's barn plan."""
    db, _, client = setup(plan="free", status="active")
    db.barns.rows[0]["subscription_id"] = "sub-barn"
    db.subscriptions.rows = [{"id": "sub-barn", "barn_id": "barn", "plan_tier_code": tier, "status": "active"}]
    assert client.get(ROOT + "/offered").json()["offered"] is True
    assert client.get(ROOT + "/context?subject=h1").status_code == 200


@pytest.mark.parametrize("tier", ["trainer_no_lesson", "trainer_lesson_15", "trainer_lesson_50"])
def test_a_free_owner_hosted_in_a_paying_trainers_workspace_may_ask(on, tier):
    """Founder B26d. Since #708 a trainer plan is billed to the trainer's private workspace
    (core/billing_workspace.personal_workspace_id); an owner the trainer hosts there is covered."""
    db, _, client = setup(plan="free", status="active")
    db.barns.rows[0].update({"id": "barn", "billing_scope": "standalone_individual_owner", "subscription_id": "sub-trainer"})
    db.subscriptions.rows = [{"id": "sub-trainer", "barn_id": "barn", "owner_user_id": "trainer-t", "plan_tier_code": tier,
                              "status": "active"}]
    assert client.get(ROOT + "/offered").json()["offered"] is True


@pytest.mark.parametrize("tier,status", [("starter_barn", "canceled"), ("free", "active"), ("trainer_lesson_15", "canceled"),
                                         ("service_provider_premium", "active"), ("service_provider_free", "active")])
def test_a_free_owner_at_a_barn_without_a_paid_barn_plan_may_not(on, tier, status):
    db, _, client = setup(plan="free", status="active")
    db.barns.rows[0]["subscription_id"] = "sub-barn"
    db.subscriptions.rows = [{"id": "sub-barn", "barn_id": "barn", "plan_tier_code": tier, "status": status}]
    assert client.get(ROOT + "/offered").status_code == 403


def _second_barn(db, *, home_tier=None, second_tier=None):
    """Home barn "barn" and a second barn "b2" where owner-a is a horse-owner member and owns h3."""
    db.barns.rows.append({"id": "b2", "status": "active", "timezone": "UTC"})
    db.account_memberships.rows = [{"id": "m2", "user_id": "owner-a", "barn_id": "b2", "account_type": "facility",
                                    "membership_status": "active", "role": "horse_owner"}]
    db.horses.rows.append({"id": "h3", "barn_id": "b2", "name": "Second barn horse", "owner_id": "owner-a"})
    for barn, tier in (("barn", home_tier), ("b2", second_tier)):
        if tier:
            next(b for b in db.barns.rows if b["id"] == barn)["subscription_id"] = "sub-" + barn
            db.subscriptions.rows.append({"id": "sub-" + barn, "barn_id": barn, "plan_tier_code": tier, "status": "active"})


def test_a_paid_second_barn_covers_the_owner_while_working_there(on):
    db, _, client = setup(plan="free", status="active", active_barn="b2")
    _second_barn(db, second_tier="advanced_barn")
    assert client.get(ROOT + "/offered").json()["offered"] is True
    assert client.get(ROOT + "/context?subject=h3").status_code == 200
    assert client.get(ROOT + "/context?subject=h1").status_code == 404  # the home barn's horse is not in this barn


def test_a_paid_home_barn_does_not_cover_a_free_second_barn(on):
    db, _, client = setup(plan="free", status="active", active_barn="b2")
    _second_barn(db, home_tier="elite_barn")
    assert client.get(ROOT + "/offered").status_code == 403


def test_any_active_owner_plan_row_counts_not_only_the_newest(on):
    db, _, client = setup(plan=None, status=None)
    db.subscriptions.rows = [
        {"owner_user_id": "owner-a", "plan_tier_code": "private_owner_plus", "status": "active", "updated_at": "2026-10-01T00:00:00+00:00"},
        {"owner_user_id": "owner-a", "plan_tier_code": "individual_owner", "status": "canceled", "updated_at": "2026-10-20T00:00:00+00:00"},
    ]
    assert client.get(ROOT + "/offered").json()["offered"] is True


def test_another_barns_paid_plan_does_not_count(on):
    db, _, client = setup(plan="free", status="active")
    db.barns.rows.append({"id": "other-barn", "status": "active", "subscription_id": "sub-other"})
    db.subscriptions.rows = [{"id": "sub-other", "barn_id": "other-barn", "plan_tier_code": "elite_barn", "status": "active"}]
    assert client.get(ROOT + "/offered").status_code == 403


def test_only_the_owners_own_horse(on):
    _, _, client = setup()
    assert client.get(ROOT + "/context?subject=h2").status_code == 404


def test_the_week_reads_only_what_the_owner_sees_and_no_young_riders_name(on):
    _, _, client = setup()
    ctx = client.get(ROOT + "/context?subject=h1").json()
    ids = [s["id"] for s in ctx["sources"]]
    assert ids == ["training:t1", "update:u1", "vet:v1", "medication:m1", "injury:i1", "wellness:w1", "document:d1"]
    text = json.dumps(ctx)
    for hidden in ("Mia", "internal staff note", "not shared", "last month", "draft text", "private clinical note",
                   "Healed cut", '"score"', "secret/key", "Dr. Typed Name"):
        assert hidden not in text, hidden
    assert ctx["notice"].startswith("This summary only restates") and "not medical advice" in ctx["notice"]
    assert ctx["scope"]["horse"] == "June" and ctx["scope"]["days"] == 7


def test_points_from_health_records_are_marked_and_nothing_changes(on):
    db, extractor, client = setup()
    before = deepcopy([db.training.rows, db.vet_records.rows, db.owner_updates.rows])
    ctx = client.get(ROOT + "/context?subject=h1").json()
    made = client.post(ROOT + "/prepare", json={"request_id": "week-request-1", "source_version": ctx["source_version"], "subject": "h1"})
    assert made.status_code == 201, made.text
    view = client.get(ROOT + "/create-receipts/week-request-1").json()
    points = view["summary"]["points"]
    assert [(p["text"], p["health_record"]) for p in points] == [
        ("June did flatwork this week.", False), ("The vet's record is titled Lameness check.", True)]
    assert view["summary"]["dropped_uncited_points"] == 1 and "Not medical advice" not in view["notice"]
    assert "Mia" not in extractor.calls[0]["text"]
    assert [db.training.rows, db.vet_records.rows, db.owner_updates.rows] == before


def test_the_removed_list_never_fences_an_owner_and_a_name_off_the_owner_fields_is_refused(on):
    db, _, client = setup()
    db.horses.rows[0]["removed_custodian_user_ids"] = ["owner-a"]
    assert client.get(ROOT + "/context?subject=h1").status_code == 200   # FD-27: the list never fences an owner
    db.horses.rows[0].pop("removed_custodian_user_ids")
    db.horses.rows[0]["owner_id"] = "someone-else"
    db.horses.rows[0]["trainer_id"] = "owner-a"
    assert client.get(ROOT + "/context?subject=h1").status_code == 404
    db.horses.rows[0]["owner_user_id"] = "owner-a"   # founder C91: any field naming an owner
    assert client.get(ROOT + "/context?subject=h1").status_code == 200


def test_future_dated_records_are_not_this_week(on):
    db, _, client = setup()
    soon = (NOW + timedelta(days=3)).date().isoformat()
    db.training.rows.append({"id": "t-future", "barn_id": "barn", "horse_id": "h1", "owner_visible": True, "date": soon})
    db.vet_records.rows.append({"id": "v-booked", "horse_id": "h1", "date": soon, "title": "Booked dental"})
    ids = [s["id"] for s in client.get(ROOT + "/context?subject=h1").json()["sources"]]
    assert "training:t-future" not in ids and "vet:v-booked" not in ids


# ---------------- C47 row 13 (lead, 3 Nov): a stored summary not built under a minor's filter is stale for them

@pytest.fixture
def minor_later(monkeypatch):
    """A helper for the switch-on moment: the reader is treated as a minor from this call on (C47 on), by both reader
    lookups in core/owner_update_readers.py. Their row names no student profile, so no contact restriction applies."""
    from core import owner_update_readers as readers

    def turn_on():
        monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")

        async def minor(_db, _user):
            return True

        async def row(_db, user):
            return {"user_id": user.get("id"), "guardian_user_ids": []}
        monkeypatch.setattr(readers, "is_minor_reader", minor)
        monkeypatch.setattr(readers, "minor_row", row, raising=False)
    return turn_on


def _prepare(client, request_id):
    ctx = client.get(ROOT + "/context?subject=h1").json()
    made = client.post(ROOT + "/prepare", json={"request_id": request_id, "source_version": ctx["source_version"], "subject": "h1"})
    assert made.status_code == 201, made.text
    return made.json()["job"]["id"]


def test_a_summary_built_before_the_filter_is_stale_for_a_minor_and_the_next_ask_rebuilds(on, minor_later):
    db, _extractor, client = setup()
    db.owner_updates.rows[0].update({"author_user_id": "mgr", "author_may_reach_minors": True})
    old = _prepare(client, "week-request-old")
    assert client.get(f"{ROOT}/jobs/{old}").status_code == 200            # adult reader, switch off
    minor_later()
    refused = client.get(f"{ROOT}/jobs/{old}")
    assert refused.status_code == 409 and "June was a star" not in refused.text
    assert client.get(ROOT + "/create-receipts/week-request-old").status_code == 409
    assert client.get(ROOT + "/jobs?subject=h1").json()["jobs"] == []
    new = _prepare(client, "week-request-new")                        # the next ask rebuilds it, stamped
    assert client.get(f"{ROOT}/jobs/{new}").status_code == 200
    assert [j["id"] for j in client.get(ROOT + "/jobs?subject=h1").json()["jobs"]] == [new]


def test_the_original_source_route_does_not_serve_a_stale_summary(on, minor_later):
    db, _extractor, client = setup()
    db.owner_updates.rows[0].update({"author_user_id": "mgr", "author_may_reach_minors": False})
    old = _prepare(client, "week-request-old")
    url = f"/api/ai/draft-jobs/{old}/original-source"
    assert "June was a star" in client.get(url).text                  # its own reader, before the filter
    minor_later()
    refused = client.get(url)
    assert refused.status_code == 409 and "June was a star" not in refused.text
    assert refused.headers.get("cache-control", "").startswith("private")
    new = _prepare(client, "week-request-new")                         # rebuilt under the filter: served, without it
    fresh = client.get(f"/api/ai/draft-jobs/{new}/original-source")
    assert fresh.status_code == 200 and "June was a star" not in fresh.text


def test_a_replayed_request_does_not_bring_a_stale_summary_back(on, minor_later):
    _db, _extractor, client = setup()
    ctx = client.get(ROOT + "/context?subject=h1").json()
    body = {"request_id": "week-request-old", "source_version": ctx["source_version"], "subject": "h1"}
    assert client.post(ROOT + "/prepare", json=body).status_code == 201
    minor_later()
    assert client.post(ROOT + "/prepare", json=body).status_code == 409


def test_a_stale_summary_stays_for_an_adult_and_nothing_is_swept(on, monkeypatch):
    db, _extractor, client = setup()
    old = _prepare(client, "week-request-old")
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")   # C47 on; this reader is an adult
    from core import owner_update_readers as readers

    async def adult(_db, _user):
        return False
    monkeypatch.setattr(readers, "is_minor_reader", adult)
    assert client.get(f"{ROOT}/jobs/{old}").status_code == 200
    assert [j["id"] for j in client.get(ROOT + "/jobs?subject=h1").json()["jobs"]] == [old]
    assert len([j for j in db.ai_draft_jobs.rows if not j.get("deleted_at")]) == 1


# ---------------- FF-11-R005 A, from CodeRabbit's review (d4ea9ecf, 7 Dec 2026): a summary stored under the old rule
# for which updates a reader gets holds updates that were never published to them, so it is stale for everyone.

def _built_before_updates_were_limited_to_their_readers(db, job_id):
    """A stored summary as built before FF-11-R005 A: with no mark of the rule that picked its updates."""
    from core.ai_cited_summaries import CONTEXT_KEY
    for row in db.ai_draft_jobs.rows:
        if row.get("id") == job_id:
            (row.get(CONTEXT_KEY) or {}).pop("source_rule", None)


def test_a_summary_built_before_updates_were_limited_to_their_readers_is_stale_and_the_next_ask_rebuilds(on):
    db, _extractor, client = setup()
    old = _prepare(client, "week-request-old")
    assert client.get(f"{ROOT}/jobs/{old}").status_code == 200   # built under the rule: served
    _built_before_updates_were_limited_to_their_readers(db, old)
    refused = client.get(f"{ROOT}/jobs/{old}")
    assert refused.status_code == 409 and "June was a star" not in refused.text
    assert client.get(ROOT + "/create-receipts/week-request-old").status_code == 409
    source = client.get(f"/api/ai/draft-jobs/{old}/original-source")
    assert source.status_code == 409 and "June was a star" not in source.text
    assert client.get(ROOT + "/jobs?subject=h1").json()["jobs"] == []
    new = _prepare(client, "week-request-new")
    assert client.get(f"{ROOT}/jobs/{new}").status_code == 200
    assert [j["id"] for j in client.get(ROOT + "/jobs?subject=h1").json()["jobs"]] == [new]


def test_a_summary_built_before_shared_vet_visits_were_held_is_stale_and_the_next_ask_rebuilds(on):
    """G-071: a week built under FF-11-R005's rule, before a vet visit for several horses read "Vet visit" for a
    reader who may not read every horse on it, may hold the whole visit's title in its sources and its points."""
    from core.ai_cited_summaries import CONTEXT_KEY
    db, _extractor, client = setup()
    old = _prepare(client, "week-request-old")
    for row in db.ai_draft_jobs.rows:
        if row.get("id") == old:
            row[CONTEXT_KEY]["source_rule"] = "ff11-r005-published-audience"
    refused = client.get(f"{ROOT}/jobs/{old}")
    assert refused.status_code == 409 and "June was a star" not in refused.text
    assert client.get(f"/api/ai/draft-jobs/{old}/original-source").status_code == 409
    assert client.get(ROOT + "/jobs?subject=h1").json()["jobs"] == []
    new = _prepare(client, "week-request-new")
    assert client.get(f"{ROOT}/jobs/{new}").status_code == 200


def test_a_replay_does_not_bring_back_a_summary_built_before_updates_were_limited_to_their_readers(on):
    db, _extractor, client = setup()
    ctx = client.get(ROOT + "/context?subject=h1").json()
    body = {"request_id": "week-request-old", "source_version": ctx["source_version"], "subject": "h1"}
    made = client.post(ROOT + "/prepare", json=body)
    assert made.status_code == 201, made.text
    _built_before_updates_were_limited_to_their_readers(db, made.json()["job"]["id"])
    assert client.post(ROOT + "/prepare", json=body).status_code == 409
