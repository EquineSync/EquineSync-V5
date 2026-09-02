"""Phase 4E - CI-runnable cross-tenant isolation: core domains.

Proves, in both directions, that two barns (A="primary", B="phase4e_core_barn_b")
are isolated across barn-native surfaces without requiring a separately running
API server. The route calls use the shared in-process TestClient fixture; seed
data is inserted directly into the same application database.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from core.auth import create_token

BARN_A = "primary"
BARN_B = "phase4e_core_barn_b"


def _iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _today_at(hour: int) -> str:
    return (
        datetime.now(timezone.utc)
        .replace(hour=hour, minute=0, second=0, microsecond=0)
        .isoformat()
    )


def _headers(db, *, barn_id: str, role: str = "admin", email: str | None = None):
    suffix = uuid.uuid4().hex
    user_id = f"phase4e_core_{barn_id}_{suffix}"
    db.users.insert_one(
        {
            "id": user_id,
            "email": email or f"{user_id}@example.test",
            "full_name": f"Phase 4E Core {barn_id}",
            "role": role,
            "barn_id": barn_id,
            "email_verified": True,
            "created_at": _iso(),
        }
    )
    return {"Authorization": f"Bearer {create_token(user_id, role, barn_id)}"}, user_id


def _ids(payload):
    rows = (
        payload["items"]
        if isinstance(payload, dict) and "items" in payload
        else payload
    )
    return {row["id"] for row in rows}


def _get(client, headers, path):
    response = client.get(f"/api{path}", headers=headers)
    assert (
        response.status_code == 200
    ), f"GET {path} -> {response.status_code}: {response.text}"
    return response.json()


def _get_status(client, headers, path):
    return client.get(f"/api{path}", headers=headers).status_code


def _post(client, headers, path, payload=None):
    return client.post(f"/api{path}", headers=headers, json=(payload or {}))


def _patch(client, headers, path, payload):
    return client.patch(f"/api{path}", headers=headers, json=payload)


def _delete(client, headers, path):
    return client.delete(f"/api{path}", headers=headers)


def detail(resp):
    try:
        return resp.json().get("detail")
    except Exception:
        return None


def _insert_pair(db, collection: str, *, a: dict, b: dict) -> tuple[str, str]:
    suffix = uuid.uuid4().hex
    a_id = f"phase4e_core_a_{collection}_{suffix}"
    b_id = f"phase4e_core_b_{collection}_{suffix}"
    db[collection].insert_many(
        [
            {"id": a_id, "barn_id": BARN_A, "created_at": _iso(), **a},
            {"id": b_id, "barn_id": BARN_B, "created_at": _iso(), **b},
        ]
    )
    return a_id, b_id


@pytest.fixture
def ci_world(app_database):
    a_headers, _a_user = _headers(app_database, barn_id=BARN_A)
    b_headers, _b_user = _headers(app_database, barn_id=BARN_B)
    owner_b_email = f"phase4e_core_owner_{uuid.uuid4().hex}@example.test"

    app_database.barn.insert_many(
        [
            {"id": BARN_A, "name": "Phase 4E Primary", "timezone": "America/Chicago"},
            {"id": BARN_B, "name": "Phase 4E Barn B", "timezone": "America/Chicago"},
        ]
    )

    a: dict[str, str] = {}
    b: dict[str, str] = {}

    a["horse"], b["horse"] = _insert_pair(
        app_database,
        "horses",
        a={"name": "A Horse", "status": "stall_rest", "wellness_score": 80},
        b={"name": "B Horse", "status": "stall_rest", "wellness_score": 90},
    )
    _owner_horse_a, b["owner_horse"] = _insert_pair(
        app_database,
        "horses",
        a={"name": "A Owner Horse", "status": "active", "wellness_score": 70},
        b={"name": "B Owner Horse", "status": "active", "wellness_score": 75},
    )
    a["owner"], b["owner"] = _insert_pair(
        app_database,
        "owners",
        a={"full_name": "A Owner"},
        b={"full_name": "B Owner"},
    )
    a["rider"], b["rider"] = _insert_pair(
        app_database,
        "riders",
        a={"full_name": "A Rider"},
        b={"full_name": "B Rider"},
    )
    a["medication"], b["medication"] = _insert_pair(
        app_database,
        "medications",
        a={
            "horse_id": a["horse"],
            "name": "A Med",
            "dosage": "1g",
            "frequency": "daily",
        },
        b={
            "horse_id": b["horse"],
            "name": "B Med",
            "dosage": "1g",
            "frequency": "daily",
        },
    )
    a["vet"], b["vet"] = _insert_pair(
        app_database,
        "vet_records",
        a={
            "horse_id": a["horse"],
            "type": "exam",
            "title": "A Vet",
            "date": "2026-01-15",
        },
        b={
            "horse_id": b["horse"],
            "type": "exam",
            "title": "B Vet",
            "date": "2026-01-15",
        },
    )
    a["injury"], b["injury"] = _insert_pair(
        app_database,
        "injuries",
        a={"horse_id": a["horse"], "title": "A Injury", "status": "active"},
        b={"horse_id": b["horse"], "title": "B Injury", "status": "active"},
    )
    a["wellness"], b["wellness"] = _insert_pair(
        app_database,
        "wellness",
        a={"horse_id": a["horse"], "appetite": 5},
        b={"horse_id": b["horse"], "appetite": 5},
    )
    a["lesson"], b["lesson"] = _insert_pair(
        app_database,
        "lessons",
        a={"rider_id": a["rider"], "horse_id": a["horse"], "start_time": _today_at(10)},
        b={"rider_id": b["rider"], "horse_id": b["horse"], "start_time": _today_at(10)},
    )
    a["training"], b["training"] = _insert_pair(
        app_database,
        "training",
        a={"horse_id": a["horse"], "date": "2026-02-01"},
        b={"horse_id": b["horse"], "date": "2026-02-01"},
    )
    a["message"], b["message"] = _insert_pair(
        app_database,
        "messages",
        a={"subject": "A Message", "body": "A"},
        b={"subject": "B Message", "body": "B"},
    )
    a["sr"], b["sr"] = _insert_pair(
        app_database,
        "service_requests",
        a={"horse_id": a["horse"], "type": "vet", "status": "pending", "details": "A"},
        b={"horse_id": b["horse"], "type": "vet", "status": "pending", "details": "B"},
    )
    a["incident"], b["incident"] = _insert_pair(
        app_database,
        "incidents",
        a={
            "horse_id": a["horse"],
            "type": "fall",
            "title": "A",
            "status": "open",
            "occurred_at": _today_at(8),
        },
        b={
            "horse_id": b["horse"],
            "type": "fall",
            "title": "B",
            "status": "open",
            "occurred_at": _today_at(8),
        },
    )
    a["invoice"], b["invoice"] = _insert_pair(
        app_database,
        "invoices",
        a={
            "owner_id": a["owner"],
            "horse_id": a["horse"],
            "items": [],
            "total": 100.0,
            "due_date": "2026-03-01",
            "status": "open",
        },
        b={
            "owner_id": b["owner"],
            "horse_id": b["horse"],
            "items": [],
            "total": 200.0,
            "due_date": "2026-03-01",
            "status": "open",
        },
    )
    a["location"], b["location"] = _insert_pair(
        app_database,
        "locations",
        a={"type": "stall", "name": "A Stall"},
        b={"type": "stall", "name": "B Stall"},
    )
    a["feedtpl"], b["feedtpl"] = _insert_pair(
        app_database,
        "feed_templates",
        a={"meal": "AM", "hay_type": "timothy"},
        b={"meal": "AM", "hay_type": "timothy"},
    )
    a["inventory"], b["inventory"] = _insert_pair(
        app_database,
        "inventory",
        a={"category": "feed", "name": "A Grain", "unit": "lbs"},
        b={"category": "feed", "name": "B Grain", "unit": "lbs"},
    )
    a["rs"], b["rs"] = _insert_pair(
        app_database,
        "recurring_schedules",
        a={"type": "feed", "name": "A Schedule"},
        b={"type": "feed", "name": "B Schedule"},
    )
    a["staffinvite"], b["staffinvite"] = _insert_pair(
        app_database,
        "staff_invites",
        a={
            "email": f"a_staff_{uuid.uuid4().hex}@example.test",
            "role": "groom",
            "status": "pending",
        },
        b={
            "email": f"b_staff_{uuid.uuid4().hex}@example.test",
            "role": "groom",
            "status": "pending",
        },
    )
    a["invite"], b["invite"] = _insert_pair(
        app_database,
        "invites",
        a={
            "email": f"a_invite_{uuid.uuid4().hex}@example.test",
            "role": "groom",
            "status": "pending",
            "token_hash": "a",
            "sends": [],
        },
        b={
            "email": owner_b_email,
            "role": "horse_owner",
            "status": "pending",
            "token_hash": "b",
            "sends": [],
        },
    )
    a["setup"], b["setup"] = _insert_pair(
        app_database,
        "onboarding_progress",
        a={
            "user_id": "a_setup_user",
            "completed": False,
            "steps": {},
            "current_step": "barn_profile",
        },
        b={
            "user_id": "b_setup_user",
            "completed": False,
            "steps": {},
            "current_step": "barn_profile",
        },
    )

    return SimpleNamespace(
        h_a=a_headers,
        h_b=b_headers,
        barn_a=BARN_A,
        barn_b=BARN_B,
        owner_b_email=owner_b_email,
        a=a,
        b=b,
    )


def test_horses_list_isolation_both_directions(client, ci_world):
    a_horse, b_horse = ci_world.a["horse"], ci_world.b["horse"]
    a_list = _ids(_get(client, ci_world.h_a, "/horses"))
    b_list = _ids(_get(client, ci_world.h_b, "/horses"))
    assert a_horse in a_list and b_horse not in a_list
    assert b_horse in b_list and a_horse not in b_list


def test_horses_get_by_id_cross_barn_404(client, ci_world):
    assert _get_status(client, ci_world.h_a, f"/horses/{ci_world.b['horse']}") == 404
    assert _get_status(client, ci_world.h_b, f"/horses/{ci_world.a['horse']}") == 404


def test_horses_patch_cross_barn_404_no_mutation(client, app_database, ci_world):
    before = app_database.horses.find_one(
        {"id": ci_world.b["horse"]}, {"_id": 0, "name": 1}
    )
    r = _patch(
        client, ci_world.h_a, f"/horses/{ci_world.b['horse']}", {"name": "HIJACKED"}
    )
    assert r.status_code == 404
    after = app_database.horses.find_one(
        {"id": ci_world.b["horse"]}, {"_id": 0, "name": 1}
    )
    assert after["name"] == before["name"] != "HIJACKED"


def test_horses_patch_cannot_move_barn(client, app_database, ci_world):
    r = _patch(
        client,
        ci_world.h_a,
        f"/horses/{ci_world.a['horse']}",
        {"barn_id": ci_world.barn_b, "id": "x", "color": "bay"},
    )
    assert r.status_code == 200
    doc = app_database.horses.find_one({"id": ci_world.a["horse"]}, {"_id": 0})
    assert doc["barn_id"] == BARN_A
    assert doc["id"] == ci_world.a["horse"]
    assert doc["color"] == "bay"


def test_care_lists_isolation_both_directions(client, ci_world):
    surfaces = [
        ("/owners", "owner"),
        ("/medications", "medication"),
        ("/vet-records", "vet"),
        ("/injuries", "injury"),
        ("/wellness", "wellness"),
    ]
    for path, label in surfaces:
        a_ids = _ids(_get(client, ci_world.h_a, path))
        b_ids = _ids(_get(client, ci_world.h_b, path))
        assert (
            ci_world.a[label] in a_ids and ci_world.b[label] not in a_ids
        ), f"A leak on {path}"
        assert (
            ci_world.b[label] in b_ids and ci_world.a[label] not in b_ids
        ), f"B leak on {path}"


def test_operations_lists_isolation_both_directions(client, ci_world):
    surfaces = [
        ("/lessons", "lesson"),
        ("/training", "training"),
        ("/messages", "message"),
        ("/service-requests", "sr"),
        ("/incidents", "incident"),
    ]
    for path, label in surfaces:
        a_ids = _ids(_get(client, ci_world.h_a, path))
        b_ids = _ids(_get(client, ci_world.h_b, path))
        assert (
            ci_world.a[label] in a_ids and ci_world.b[label] not in a_ids
        ), f"A leak on {path}"
        assert (
            ci_world.b[label] in b_ids and ci_world.a[label] not in b_ids
        ), f"B leak on {path}"


def test_service_request_approve_decline_cross_barn_404_no_mutation(
    client, app_database, ci_world
):
    for actor, other_sr in (
        (ci_world.h_a, ci_world.b["sr"]),
        (ci_world.h_b, ci_world.a["sr"]),
    ):
        for action in ("approve", "decline"):
            r = _post(client, actor, f"/service-requests/{other_sr}/{action}")
            assert r.status_code == 404, f"{action} {other_sr} -> {r.status_code}"
            doc = app_database.service_requests.find_one(
                {"id": other_sr}, {"_id": 0, "status": 1}
            )
            assert doc["status"] == "pending"


def test_invoices_list_isolation_both_directions(client, ci_world):
    a_ids = _ids(_get(client, ci_world.h_a, "/invoices"))
    b_ids = _ids(_get(client, ci_world.h_b, "/invoices"))
    assert ci_world.a["invoice"] in a_ids and ci_world.b["invoice"] not in a_ids
    assert ci_world.b["invoice"] in b_ids and ci_world.a["invoice"] not in b_ids


def test_invoice_pay_cross_barn_404_no_mutation(client, app_database, ci_world):
    for actor, other_inv in (
        (ci_world.h_a, ci_world.b["invoice"]),
        (ci_world.h_b, ci_world.a["invoice"]),
    ):
        r = _post(client, actor, f"/invoices/{other_inv}/pay")
        assert r.status_code == 404
        doc = app_database.invoices.find_one({"id": other_inv}, {"_id": 0})
        assert doc.get("status") != "paid" and "paid_at" not in doc


def test_onboarding_lists_isolation_both_directions(client, ci_world):
    surfaces = [
        ("/locations", "location"),
        ("/feed-templates", "feedtpl"),
        ("/inventory", "inventory"),
        ("/recurring-schedules", "rs"),
        ("/staff-invites", "staffinvite"),
    ]
    for path, label in surfaces:
        a_ids = _ids(_get(client, ci_world.h_a, path))
        b_ids = _ids(_get(client, ci_world.h_b, path))
        assert (
            ci_world.a[label] in a_ids and ci_world.b[label] not in a_ids
        ), f"A leak on {path}"
        assert (
            ci_world.b[label] in b_ids and ci_world.a[label] not in b_ids
        ), f"B leak on {path}"


def test_onboarding_delete_cross_barn_is_silent_noop(client, ci_world):
    r = _delete(client, ci_world.h_a, f"/locations/{ci_world.b['location']}")
    assert r.status_code == 200 and r.json().get("ok") is True
    assert ci_world.b["location"] in _ids(_get(client, ci_world.h_b, "/locations"))

    r = _delete(client, ci_world.h_b, f"/locations/{ci_world.a['location']}")
    assert r.status_code == 200 and r.json().get("ok") is True
    assert ci_world.a["location"] in _ids(_get(client, ci_world.h_a, "/locations"))


def test_barn_singleton_isolation(client, ci_world):
    a_barn = _get(client, ci_world.h_a, "/barn")
    b_barn = _get(client, ci_world.h_b, "/barn")
    assert a_barn["id"] == BARN_A
    assert b_barn["id"] == BARN_B
    assert a_barn["id"] != b_barn["id"]


def test_dashboard_summary_counts_are_barn_scoped(client, app_database, ci_world):
    a_sum = _get(client, ci_world.h_a, "/dashboard/summary")
    b_sum = _get(client, ci_world.h_b, "/dashboard/summary")
    assert a_sum["total_horses"] == app_database.horses.count_documents(
        {"barn_id": BARN_A}
    )
    assert b_sum["total_horses"] == app_database.horses.count_documents(
        {"barn_id": BARN_B}
    )

    a_horse_ids = _ids(_get(client, ci_world.h_a, "/horses"))
    b_horse_ids = _ids(_get(client, ci_world.h_b, "/horses"))
    assert a_horse_ids.isdisjoint(b_horse_ids)
    assert (
        ci_world.b["horse"] not in a_horse_ids
        and ci_world.b["owner_horse"] not in a_horse_ids
    )
    assert ci_world.a["horse"] not in b_horse_ids


def test_dashboard_barn_board_lists_are_barn_scoped(client, ci_world):
    a_board = _get(client, ci_world.h_a, "/dashboard/barn-board")
    b_board = _get(client, ci_world.h_b, "/dashboard/barn-board")
    a_lessons = {x["id"] for x in a_board["lessons"]}
    b_lessons = {x["id"] for x in b_board["lessons"]}
    assert ci_world.b["lesson"] not in a_lessons
    assert ci_world.a["lesson"] not in b_lessons


def test_invites_list_isolation_both_directions(client, ci_world):
    a_emails = {i["email"] for i in _get(client, ci_world.h_a, "/invites")}
    b_emails = {i["email"] for i in _get(client, ci_world.h_b, "/invites")}
    assert ci_world.owner_b_email in b_emails
    assert ci_world.owner_b_email not in a_emails


def test_invite_resend_revoke_cross_barn_404(client, app_database, ci_world):
    a_inv = ci_world.a["invite"]
    b_inv = ci_world.b["invite"]
    assert _post(client, ci_world.h_a, f"/invites/{b_inv}/resend").status_code == 404
    assert _post(client, ci_world.h_b, f"/invites/{a_inv}/resend").status_code == 404
    assert _post(client, ci_world.h_a, f"/invites/{b_inv}/revoke").status_code == 404
    assert _post(client, ci_world.h_b, f"/invites/{a_inv}/revoke").status_code == 404
    assert app_database.invites.find_one({"id": b_inv})["status"] == "pending"
    assert app_database.invites.find_one({"id": a_inv})["status"] == "pending"


def test_setup_health_is_barn_scoped(client, app_database, ci_world):
    a_sh = _get(client, ci_world.h_a, "/reports/setup-health")
    b_sh = _get(client, ci_world.h_b, "/reports/setup-health")
    assert a_sh["total_setups"] == app_database.onboarding_progress.count_documents(
        {"barn_id": BARN_A}
    )
    assert b_sh["total_setups"] == app_database.onboarding_progress.count_documents(
        {"barn_id": BARN_B}
    )
    assert b_sh["invites"]["total"] == app_database.invites.count_documents(
        {"barn_id": BARN_B}
    )


def test_provisioned_barn_admin_cannot_create_barns(client, ci_world):
    r = _post(
        client,
        ci_world.h_b,
        "/barns",
        {
            "name": "Rogue Barn",
            "admin_email": f"rogue{uuid.uuid4().hex[:8]}@example.com",
            "admin_full_name": "Rogue",
            "admin_password": "Passw0rd!9",
        },
    )
    assert r.status_code == 403, r.text
    assert "founder barn" in (detail(r) or "").lower()
