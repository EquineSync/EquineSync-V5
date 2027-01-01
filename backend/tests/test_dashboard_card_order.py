"""FF-01-R006 clause 4: a person's own order for a dashboard's cards. PUT /api/account/dashboard-order keeps it on the
person's account, /auth/me gives it back on every device, and it is display only: it never changes what a role may do.

The route tests use an in-memory users store; the /auth/me, export and deletion tests use the real app and MongoDB, as
test_app_look.py does for the Look. Synthetic people only."""
from __future__ import annotations

import re
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from core import permissions
from core.account_lifecycle import _ACCOUNT_EXPORT_FIELDS, _account_export_row
from core.auth import create_token
from core.helpers import _user_safe
from typing import get_args

from routes.account import DASHBOARD_CARDS, DASHBOARD_ORDER_KINDS, DashboardOrderBody, build_router

BACKEND = Path(__file__).resolve().parents[1]
ROLES = ("admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student", "horse_owner", "parent",
         "rider", "service_provider")


class _Users:
    """A users collection that applies $set and $unset to dotted fields, as MongoDB does."""

    def __init__(self, rows: List[Dict[str, Any]]):
        self.rows = rows
        self.updates: List[Dict[str, Any]] = []

    async def update_one(self, query, update):
        self.updates.append(deepcopy(update))
        row = next(r for r in self.rows if all(r.get(k) == v for k, v in query.items()))
        for path, value in update.get("$set", {}).items():
            *parents, last = path.split(".")
            node = row
            for part in parents:
                node = node.setdefault(part, {})
            node[last] = value
        for path in update.get("$unset", {}):
            *parents, last = path.split(".")
            node = row
            for part in parents:
                node = node.get(part, {})
            node.pop(last, None)


class _DB:
    def __init__(self, rows):
        self.users = _Users(rows)

    def __getitem__(self, name):
        return getattr(self, name)


def _person(uid, role="horse_owner", **extra):
    return {"id": uid, "email": f"{uid}@example.test", "role": role, "barn_id": "order_barn",
            "account_status": "active", **extra}


def _client(db, user):
    async def get_current_user():
        if user is None:
            raise HTTPException(401, "Not signed in")
        return dict(next(r for r in db.users.rows if r["id"] == user["id"]))

    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


def test_the_arrangeable_dashboards_are_the_three_personal_homes_on_both_sides():
    assert DASHBOARD_ORDER_KINDS == ("owner", "guardian", "rider") == tuple(DASHBOARD_CARDS)
    assert get_args(DashboardOrderBody.model_fields["dashboard"].annotation) == DASHBOARD_ORDER_KINDS
    screen = (BACKEND.parent / "frontend" / "src" / "lib" / "cardOrder.js").read_text(encoding="utf-8")
    listed = re.search(r"export const ARRANGEABLE_DASHBOARDS = \[([^\]]*)\];", screen)
    assert listed and tuple(re.findall(r'"([a-z_]+)"', listed.group(1))) == DASHBOARD_ORDER_KINDS


def test_the_servers_cards_are_the_cards_each_dashboard_draws_in_their_starting_order():
    """Q4 (27 Dec 2026): one table of each dashboard's card keys, the cards PersonalDashboard.jsx draws for it."""
    page = (BACKEND.parent / "frontend" / "src" / "features" / "dashboards" / "PersonalDashboard.jsx").read_text(
        encoding="utf-8")
    for kind, cards in DASHBOARD_CARDS.items():
        block = re.search(rf"\n  {kind}: \{{(.*?)\n  \}},", page, re.S)
        assert block, kind
        listed = block.group(1).split("cards: [", 1)[1]
        assert tuple(re.findall(r'\n      \["([a-z_]+)", "', listed)) == cards, kind


@pytest.mark.parametrize("kind", DASHBOARD_ORDER_KINDS)
def test_every_card_of_a_dashboard_may_be_put_in_any_order(kind):
    me = _person("order_all")
    db = _DB([me])
    order = list(reversed(DASHBOARD_CARDS[kind]))
    saved = _client(db, me).put("/api/account/dashboard-order", json={"dashboard": kind, "order": order})
    assert saved.status_code == 200, saved.text
    assert me["dashboard_order"] == {kind: order}


@pytest.mark.parametrize("role", ROLES)
def test_each_role_keeps_its_own_order_and_nobody_elses_changes(role):
    me, other = _person("order_me", role), _person("order_other", role)
    db = _DB([me, other])
    client = _client(db, me)
    saved = client.put("/api/account/dashboard-order", json={"dashboard": "owner", "order": ["messages", "my_horse"]})
    assert saved.status_code == 200, saved.text
    assert saved.json() == {"dashboard": "owner", "order": ["messages", "my_horse"]}
    client.put("/api/account/dashboard-order", json={"dashboard": "rider", "order": ["goals"]})
    assert me["dashboard_order"] == {"owner": ["messages", "my_horse"], "rider": ["goals"]}
    assert "dashboard_order" not in other
    # Each dashboard is written by its own field, so a save on one never overwrites another saved elsewhere.
    assert db.users.updates[-1] == {"$set": {"dashboard_order.rider": ["goals"]}}


def test_an_empty_order_puts_that_dashboard_back_to_its_starting_order():
    me = _person("order_reset", dashboard_order={"owner": ["messages"], "guardian": ["requests"]})
    db = _DB([me])
    reset = _client(db, me).put("/api/account/dashboard-order", json={"dashboard": "owner", "order": []})
    assert reset.status_code == 200, reset.text
    assert db.users.updates == [{"$unset": {"dashboard_order.owner": ""}}]
    assert me["dashboard_order"] == {"guardian": ["requests"]}


@pytest.mark.parametrize("body", [
    {"dashboard": "facility", "order": ["alerts"]},           # a dashboard this PR doesn't arrange
    {"dashboard": "owner.role", "order": ["a"]},              # a dashboard name is never a field path
    {"dashboard": "$where", "order": ["a"]},
    {"dashboard": "owner", "order": ["messages", "messages"]},   # each card once
    {"dashboard": "owner", "order": ["role"] * 2},
    {"dashboard": "owner", "order": ["my.horse"]},
    {"dashboard": "owner", "order": ["$set"]},
    {"dashboard": "owner", "order": ["My_Horse"]},
    {"dashboard": "owner", "order": ["_hidden"]},
    {"dashboard": "owner", "order": ["x" * 41]},
    {"dashboard": "owner", "order": [f"card_{n}" for n in range(31)]},
    {"dashboard": "owner", "order": ["lessons"]},                 # a card of another dashboard (Q4: only its own)
    {"dashboard": "rider", "order": ["rider_overview"]},
    {"dashboard": "guardian", "order": ["messages", "requests"]},
    {"dashboard": "owner", "order": ["unknown_card"]},
    {"dashboard": "owner", "order": [*DASHBOARD_CARDS["owner"], "lessons"]},   # more than the dashboard's cards
    {"dashboard": "owner", "order": [{"$ne": 1}]},
    {"dashboard": "owner", "order": [7]},
    {"dashboard": "owner", "order": "messages"},
    {"dashboard": "owner"},
    {"order": ["messages"]},
    {},
])
def test_anything_else_is_refused_and_nothing_is_stored(body):
    me = _person("order_refused")
    db = _DB([me])
    assert _client(db, me).put("/api/account/dashboard-order", json=body).status_code == 422
    assert db.users.updates == [] and "dashboard_order" not in me


def test_a_card_that_is_not_that_dashboards_is_refused_in_words():
    me = _person("order_words")
    db = _DB([me])
    answer = _client(db, me).put("/api/account/dashboard-order", json={"dashboard": "owner", "order": ["goals"]})
    assert answer.status_code == 422
    assert [e["msg"] for e in answer.json()["detail"]] == ["Value error, Name only this dashboard's cards."]
    assert db.users.updates == []


def test_only_the_order_is_stored_and_a_field_an_old_server_does_not_know_is_ignored():
    me = _person("order_extra")
    db = _DB([me])
    body = {"dashboard": "rider", "order": ["goals"], "pinned": ["lessons"], "role": "admin"}
    saved = _client(db, me).put("/api/account/dashboard-order", json=body)
    assert saved.status_code == 200, saved.text
    assert db.users.updates == [{"$set": {"dashboard_order.rider": ["goals"]}}]
    assert me["role"] == "horse_owner"


def test_signed_out_is_refused_and_nothing_is_stored():
    db = _DB([_person("order_nobody")])
    answer = _client(db, None).put("/api/account/dashboard-order", json={"dashboard": "owner", "order": ["messages"]})
    assert answer.status_code == 401
    assert db.users.updates == []


def test_the_route_names_no_person_so_one_can_only_arrange_their_own():
    me, other = _person("order_self"), _person("order_target")
    db = _DB([me, other])
    answer = _client(db, me).put("/api/account/dashboard-order",
                                 json={"dashboard": "owner", "order": ["messages"], "user_id": "order_target"})
    assert answer.status_code == 200
    assert "dashboard_order" in me and "dashboard_order" not in other


# ---------------------------------------------------------------- display only

@pytest.mark.parametrize("role", ROLES)
def test_a_saved_order_changes_no_capability_of_any_role(role):
    before = _person("order_caps", role)
    db = _DB([before])
    client = _client(db, before)
    for kind in DASHBOARD_ORDER_KINDS:
        # A name that reads like a role or a capability is not a card, so it is refused and stores nothing (Q4).
        assert client.put("/api/account/dashboard-order", json={
            "dashboard": kind, "order": ["admin", "barn_manage", "billing", "platform_admin", "super_admin"]}).status_code == 422
        assert client.put("/api/account/dashboard-order", json={
            "dashboard": kind, "order": list(reversed(DASHBOARD_CARDS[kind]))}).status_code == 200
    after = db.users.rows[0]
    assert set(after["dashboard_order"]) == set(DASHBOARD_ORDER_KINDS)
    plain = {k: v for k, v in after.items() if k != "dashboard_order"}
    assert plain == _person("order_caps", role)     # the save wrote nothing but the order
    for capability in permissions.CAPABILITIES:
        assert permissions.can(after, capability) == permissions.can(plain, capability), capability
    assert permissions.platform_role(after) == permissions.platform_role(plain)
    assert not permissions.is_platform_admin(after)


def test_no_server_module_but_the_route_and_the_account_lifecycle_reads_the_order():
    readers = sorted(
        str(path.relative_to(BACKEND)) for path in BACKEND.rglob("*.py")
        if "tests" not in path.relative_to(BACKEND).parts and "dashboard_order" in path.read_text(encoding="utf-8"))
    assert readers == ["core/account_lifecycle.py", "routes/account.py"]


def test_the_account_lifecycle_only_exports_and_deletes_the_order():
    text = (BACKEND / "core" / "account_lifecycle.py").read_text(encoding="utf-8")
    uses = [line.strip() for line in text.splitlines() if "dashboard_order" in line]
    assert len(uses) == 3   # the export's read and its checked copy, and the deletion's $unset
    # A mapping: the scalar field list would drop it, so the export makes its own checked copy.
    assert "dashboard_order" not in _ACCOUNT_EXPORT_FIELDS
    stored = {"owner": ["messages", "my_horse"], "rider": "goals", 3: ["schedule"], "guardian": ["requests", 7]}
    assert _account_export_row({"id": "u1", "dashboard_order": stored}).get("dashboard_order") == {
        "owner": ["messages", "my_horse"]}
    assert "dashboard_order" not in _account_export_row({"id": "u2"})
    assert "dashboard_order" not in _account_export_row({"id": "u3", "dashboard_order": ["owner"]})
    assert re.search(r'"\$unset": \{[^}]*"dashboard_order": ""', text)


def test_the_account_answer_carries_the_order_back():
    row = _person("order_me_answer", dashboard_order={"guardian": ["schedule", "requests"]})
    assert _user_safe(row)["dashboard_order"] == {"guardian": ["schedule", "requests"]}


# ---------------------------------------------------------------- the real app and MongoDB

BARN = "order_barn_db"


def _db_person(db, uid, role="horse_owner"):
    if not db.barns.find_one({"id": BARN}):
        db.barns.insert_one({"id": BARN, "name": "Order Barn", "status": "active", "owner_user_id": "order_owner"})
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                         "email_verified": True, "account_status": "active", "role_status": "active"})
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


@pytest.mark.parametrize("role", ["barn_manager", "horse_owner", "parent", "rider"])
def test_every_device_gets_the_order_back_and_the_role_answer_is_unchanged(app_client, isolated_app_database, role):
    headers = _db_person(isolated_app_database, f"order_db_{role}", role)
    other = _db_person(isolated_app_database, f"order_db_other_{role}", role)
    before = app_client.get("/api/auth/me", headers=headers).json()
    assert "dashboard_order" not in before
    saved = app_client.put("/api/account/dashboard-order", json={"dashboard": "owner", "order": ["messages", "my_horse"]},
                           headers=headers)
    assert saved.status_code == 200, saved.text
    after = app_client.get("/api/auth/me", headers=headers).json()
    assert after["dashboard_order"] == {"owner": ["messages", "my_horse"]}
    for key in ("role", "barn_id", "platform_role", "billing_capabilities", "purchase_orders", "barns"):
        assert after.get(key) == before.get(key), key
    assert "dashboard_order" not in app_client.get("/api/auth/me", headers=other).json()


def test_the_order_is_in_the_persons_own_export(app_client, isolated_app_database):
    headers = _db_person(isolated_app_database, "order_db_export")
    saved = app_client.put("/api/account/dashboard-order", json={"dashboard": "rider", "order": ["goals"]},
                           headers=headers)
    assert saved.status_code == 200, saved.text
    exported = app_client.get("/api/account/export", headers=headers)
    assert exported.status_code == 200, exported.text
    assert exported.json()["account"].get("dashboard_order") == {"rider": ["goals"]}


def test_deleting_the_account_removes_the_order(app_client, isolated_app_database):
    headers = _db_person(isolated_app_database, "order_db_deleted")
    app_client.put("/api/account/dashboard-order", json={"dashboard": "owner", "order": ["documents"]}, headers=headers)
    assert isolated_app_database.users.find_one({"id": "order_db_deleted"})["dashboard_order"] == {"owner": ["documents"]}
    gone = app_client.post("/api/account/delete", json={"confirm": True}, headers=headers)
    assert gone.status_code == 200, gone.text
    row = isolated_app_database.users.find_one({"id": "order_db_deleted"})
    assert row["account_status"] == "deleted" and "dashboard_order" not in row
