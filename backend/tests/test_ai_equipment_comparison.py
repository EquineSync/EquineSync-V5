"""FF-25-R007 (QR-113): the optional AI equipment comparison while building a setup
(FACILITY_FEATURES=equipment_comparison,tack_setups). Actual routes and parser with the
in-memory DB used by the care checklist tests."""
from copy import deepcopy
import json

import pytest
from fastapi.testclient import TestClient

from services.ai_draft_extractor import normalize_draft_payload
from test_ai_care_checklists import DB, environment  # noqa: F401  (shared in-memory DB and key setup)
from test_ai_draft_pipeline import app_for

ROOT = "/api/ai/equipment-comparison"


class Extractor:
    def __init__(self):
        self.calls = []

    async def extract(self, **kwargs):
        self.calls.append(deepcopy(kwargs))
        points = [
            {"source_ids": ["item:eq_jump", "item:eq_gp"], "text": "The jump saddle is in good condition and on rack 3; the GP saddle is out on loan.",
             "fit_checks": ["Check the tree width on the horse"]},
            {"source_ids": ["item:eq_other_client"], "text": "A point citing an item that was not offered."},
            {"source_ids": [], "text": "Uncited."},
        ]
        return normalize_draft_payload({"equipment_comparison": {"points": points, "reserved": True, "ordered": True,
                                                                 "setup_changed": True}}, source_type="equipment_comparison")


def setup(role="barn_manager", uid="manager"):
    db = DB()
    actor = {"id": uid, "barn_id": "barn", "role": role, "email_verified": True}
    db.users.rows = [deepcopy(actor)]
    db.barns.rows = [{"id": "barn", "status": "active", "timezone": "UTC"}]
    db.horses.rows = [{"id": "h1", "barn_id": "barn", "name": "Comet", "owner_user_id": "owner1"},
                      {"id": "h-far", "barn_id": "elsewhere", "name": "Far"}]
    db.equipment_items.rows = [
        {"id": "eq_jump", "barn_id": "barn", "data": {"name": "Jump saddle", "category": "tack", "condition": "good", "location": "Rack 3"}},
        {"id": "eq_gp", "barn_id": "barn", "data": {"name": "GP saddle", "category": "tack", "condition": "fair", "location": "Rack 4"}},
        {"id": "eq_mine", "barn_id": "barn", "data": {"name": "My own saddle", "category": "tack", "condition": "good"}},
        {"id": "eq_other_client", "barn_id": "barn", "data": {"name": "Someone else's saddle", "category": "tack"}},
        {"id": "eq_retired", "barn_id": "barn", "data": {"name": "Cracked tree", "condition": "retired"}},
        {"id": "eq_archived", "barn_id": "barn", "archived_at": "2026-10-01T00:00:00+00:00", "data": {"name": "Gone"}},
        {"id": "eq_far", "barn_id": "elsewhere", "data": {"name": "Far saddle"}},
    ]
    db.tack_loan_items.rows = [
        {"barn_id": "barn", "item_id": "eq_mine", "ownership": "client", "owner": {"id": "owner1", "name": "Owner One"}, "loanable": False},
        {"barn_id": "barn", "item_id": "eq_other_client", "ownership": "client", "owner": {"id": "owner2", "name": "Owner Two"}, "loanable": True},
        {"barn_id": "barn", "item_id": "eq_gp", "ownership": "barn", "owner": None, "loanable": True},
    ]
    db.tack_loans.rows = [{"id": "l1", "barn_id": "barn", "item_id": "eq_gp", "state": "out",
                           "expected_return_at": "2026-11-01T12:00:00+00:00", "holder": {"id": "rider9", "name": "Rae Holder"}}]
    db.maintenance_issues.rows = []
    extractor = Extractor()
    return db, actor, extractor, TestClient(app_for(db, actor, extractor=extractor))


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "equipment_comparison,tack_setups")


def prepare(client, **changes):
    ctx = client.get(ROOT + "/context", params={"horse_id": "h1"})
    assert ctx.status_code == 200, ctx.text
    body = {"request_id": "compare-request-one", "horse_id": "h1", "source_version": ctx.json()["source_version"],
            "source_ids": ["item:eq_jump", "item:eq_gp"], "need": "A jumping saddle for Saturday's lesson", **changes}
    made = client.post(ROOT + "/prepare", json=body)
    assert made.status_code == 201, made.text
    view = client.get(ROOT + "/create-receipts/" + body["request_id"])
    assert view.status_code == 200, view.text
    return made.json()["job"], view.json()


def test_switch_off_answers_not_found(monkeypatch):
    _, _, _, client = setup()
    assert client.get(ROOT + "/capabilities").json() == {"enabled": False, "configured": False, "effect": None}
    assert client.get(ROOT + "/context", params={"horse_id": "h1"}).status_code == 404
    monkeypatch.setenv("FACILITY_FEATURES", "equipment_comparison")  # it is used while building a setup
    assert client.get(ROOT + "/context", params={"horse_id": "h1"}).status_code == 404


def test_only_equipment_the_person_may_use_is_offered(on):
    _, _, _, client = setup()
    ctx = client.get(ROOT + "/context", params={"horse_id": "h1"}).json()
    # Barn property only for management: no client's tack, nothing retired, archived or from another barn.
    assert [s["item_id"] for s in ctx["sources"]] == ["eq_gp", "eq_jump"]
    gp = ctx["sources"][0]
    assert gp["loan_status"]["on_loan"] is True and gp["loan_status"]["due_back"] == "2026-11-01T12:00:00+00:00"
    assert gp["values"]["location"] == "Rack 4" and gp["owner"] == "barn"
    assert "Rae Holder" not in json.dumps(ctx) and "rider9" not in json.dumps(ctx)  # never who holds it
    assert ctx["effect"] == "private_review_only"


def test_an_owner_sees_their_own_client_item_and_not_anothers(on):
    _, _, _, client = setup(role="horse_owner", uid="owner1")
    ids = [s["item_id"] for s in client.get(ROOT + "/context", params={"horse_id": "h1"}).json()["sources"]]
    assert ids == ["eq_gp", "eq_jump", "eq_mine"]


def test_only_the_people_who_keep_the_horses_setups_compare(on):
    _, _, _, client = setup(role="horse_owner", uid="owner2")  # not this horse's owner
    assert client.get(ROOT + "/context", params={"horse_id": "h1"}).status_code == 403
    _, _, _, groom = setup(role="groom", uid="groom1")
    assert groom.get(ROOT + "/context", params={"horse_id": "h1"}).status_code == 403
    _, _, _, client = setup()
    assert client.get(ROOT + "/context", params={"horse_id": "h-far"}).status_code == 404


def test_a_comparison_cites_items_shows_current_facts_and_reserves_nothing(on):
    db, _, extractor, client = setup()
    before = deepcopy(db.equipment_items.rows + db.tack_loans.rows + db.tack_loan_items.rows)
    job, view = prepare(client)
    assert extractor.calls[0]["source_type"] == "equipment_comparison"
    original = json.loads(extractor.calls[0]["text"])
    assert [s["id"] for s in original["sources"]] == ["item:eq_jump", "item:eq_gp"]
    assert original["need"] == "A jumping saddle for Saturday's lesson"
    comparison = view["comparison"]
    assert comparison["dropped_uncited_points"] == 2  # an unoffered item and an uncited point are dropped
    [point] = comparison["points"]
    assert point["fit_checks"] == ["Check the tree width on the horse"]
    facts = {i["item_id"]: i for i in point["items"]}
    assert facts["eq_jump"]["location"] == "Rack 3" and facts["eq_gp"]["loan_status"]["on_loan"] is True
    assert comparison["reserved"] is False and comparison["ordered"] is False and comparison["setup_changed"] is False
    assert view["effect"] == "private_review_only" and "draft_result" not in view["job"]
    assert db.equipment_items.rows + db.tack_loans.rows + db.tack_loan_items.rows == before


def test_a_stale_or_unoffered_selection_is_refused(on):
    _, _, _, client = setup()
    ctx = client.get(ROOT + "/context", params={"horse_id": "h1"}).json()
    base = {"request_id": "compare-request-two", "horse_id": "h1", "need": "Something for flatwork"}
    stale = client.post(ROOT + "/prepare", json={**base, "source_version": "0" * 64, "source_ids": ["item:eq_jump"]})
    assert stale.status_code == 409
    other = client.post(ROOT + "/prepare", json={**base, "source_version": ctx["source_version"], "source_ids": ["item:eq_other_client"]})
    assert other.status_code == 422


def test_a_resend_returns_the_same_comparison(on):
    _, _, extractor, client = setup()
    job, _ = prepare(client)
    again, _ = prepare(client)
    assert again["id"] == job["id"] and len(extractor.calls) == 1
