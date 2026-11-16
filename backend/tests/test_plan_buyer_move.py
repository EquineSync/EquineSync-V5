"""Support moves the buyer of a barn's plan to a living manager (21g-a PR B).

Founder, 14 Nov 2026: "21g Keep Barn Plan". A barn's plan whose buyer has deleted their account stays with the barn
and keeps billing, and support is told by an alert that ends only when the buyer on record is a living account
(tests/test_barn_plan_buyer_deleted.py). Lead's ruling, 15 Nov 2026, point 4: an alert nobody can clear is not
acceptable, so a billing platform role makes a named, current manager of that barn the plan's buyer. Audited; nothing
is written at Stripe; anyone else is refused.

The real app over a real MongoDB; Stripe is test_checkout_after_deletion's fake, so a call to it would be seen.
"""
from __future__ import annotations

import uuid

import pytest

from core.auth import hash_pwd
from privileged_session_support import establish_privileged_session
from test_barn_plan_buyer_deleted import _barn, _delete, _me, _member, _support
from test_checkout_after_deletion import stripe  # noqa: F401  (the fixture)

REASON = "The buyer left; the barn asked for its manager to hold the plan."


def _platform(db, role="billing_admin"):
    admin_id = f"plat_{uuid.uuid4().hex[:8]}"
    db.users.insert_one({"id": admin_id, "email": f"{admin_id}@example.com", "full_name": "Platform", "role": "admin",
                         "platform_role": role, "barn_id": None, "password_hash": hash_pwd("securepass1"),
                         "email_verified": True})
    return {"Authorization": f"Bearer {establish_privileged_session(db, admin_id)}"}


def _plan_of(db, barn_id, buyer, **over):
    """A paid Stripe plan in force, stored on the barn and pointed at by it, bought by this person."""
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    db.subscriptions.insert_one({"id": sid, "stripe_subscription_id": sid, "barn_id": barn_id, "owner_user_id": buyer,
                                 "status": "active", "billing_provider": "stripe", "plan_tier_code": "starter_barn",
                                 "stripe_customer_id": "cus_barn", "created_at": "2026-10-01T00:00:00+00:00", **over})
    db.barns.update_one({"id": barn_id}, {"$set": {"subscription_id": sid}})
    return sid


def _ref(db, sid):
    return f"as_{db.subscriptions.find_one({'id': sid})['_id']}"


def _user_ref(db, uid):
    return f"au_{db.users.find_one({'id': uid})['_id']}"


def _detail(client, headers, ref):
    answer = client.get(f"/api/admin/portal/subscriptions/{ref}", headers=headers)
    assert answer.status_code == 200, answer.text
    return answer.json()


def _move(client, headers, ref, manager_ref, reason=REASON):
    return client.post(f"/api/admin/billing/subscriptions/by-ref/{ref}/buyer", headers=headers,
                       json={"manager_ref": manager_ref, "reason": reason})


def _deleted_buyers_barn(db):
    """A barn whose plan was bought by a manager who has since deleted their account, with two managers left."""
    barn_id = _barn(db)
    buyer, _ = _member(db, barn_id, "barn_manager")
    sid = _plan_of(db, barn_id, buyer, owner_deleted_at="2026-11-10T00:00:00+00:00")
    _delete(db, buyer)
    first, first_headers = _member(db, barn_id, "barn_manager")
    second, _ = _member(db, barn_id, "barn_owner")
    return barn_id, buyer, sid, first, first_headers, second


def test_support_makes_a_living_manager_the_plans_buyer_and_the_alert_ends(client, isolated_app_database, stripe):  # noqa: F811
    db = isolated_app_database
    barn_id, buyer, sid, first, first_headers, second = _deleted_buyers_barn(db)
    groom, _ = _member(db, barn_id, "groom")
    gone, _ = _member(db, barn_id, "barn_manager")
    _delete(db, gone)
    billing = _platform(db)
    assert [a["facility_id"] for a in _support(client, db)] == [barn_id]
    # The drawer is told the buyer has gone, and who the buyer could be: the barn's current managers, by an opaque
    # reference, and nobody else (not staff, not a deleted manager, not the departed buyer).
    ref = _ref(db, sid)
    block = _detail(client, billing, ref)["buyer"]
    assert block["deleted"] is True
    assert {(m["manager_ref"], m["role"]) for m in block["managers"]} == {
        (_user_ref(db, first), "barn_manager"), (_user_ref(db, second), "barn_owner")}
    assert all(set(m) == {"manager_ref", "full_name", "email", "role"} for m in block["managers"])
    for raw in (first, second, buyer, groom, gone, sid):
        assert raw not in str(block)
    # The move: the buyer on the row is the manager now, and the row says who it was moved from, when and by whom.
    moved = _move(client, billing, ref, _user_ref(db, first))
    assert moved.status_code == 200, moved.text
    assert moved.json()["ok"] is True and sid not in moved.text and first not in moved.text
    row = db.subscriptions.find_one({"id": sid}, {"_id": 0})
    assert (row["owner_user_id"], row["buyer_moved_from"]) == (first, buyer)
    assert row["buyer_moved_at"] and row["buyer_moved_by"] and "owner_deleted_at" not in row
    assert (row["status"], row["barn_id"], row["plan_tier_code"]) == ("active", barn_id, "starter_barn")
    # Nothing was asked of Stripe: the card and the customer's email there are changed by the manager and in Stripe.
    assert stripe.calls == []
    # It is recorded, for the audit trail and the billing actions list, with the reason given.
    audited = db.audit_log.find_one({"action": "admin.billing.subscription.buyer_move", "resource_id": sid})
    assert audited["metadata"]["previous_owner_user_id"] == buyer and audited["metadata"]["owner_user_id"] == first
    assert audited["metadata"]["reason"] == REASON and audited["metadata"]["stripe_write"] is False
    logged = db.billing_actions.find_one({"action": "subscription.buyer_move", "subscription_id": sid})
    assert (logged["owner_user_id"], logged["previous_owner_user_id"], logged["reason"]) == (first, buyer, REASON)
    # The alert has ended by itself, the page's sentence has gone, and the drawer offers nothing more.
    assert _support(client, db) == []
    assert _me(client, first_headers)["account"] == {"scope": "barn"}
    assert _detail(client, billing, ref)["buyer"] is None
    # A second move finds a living buyer: refused, and nothing changes.
    again = _move(client, billing, ref, _user_ref(db, second))
    assert again.status_code == 409 and again.json()["detail"]["code"] == "plan_buyer_not_deleted"
    assert db.subscriptions.find_one({"id": sid})["owner_user_id"] == first


@pytest.mark.parametrize("who", ["support_admin", "auditor", "the_barns_manager"])
def test_only_a_billing_platform_role_moves_a_plans_buyer(client, isolated_app_database, stripe, who):  # noqa: F811
    db = isolated_app_database
    _, buyer, sid, first, first_headers, _ = _deleted_buyers_barn(db)
    headers = first_headers if who == "the_barns_manager" else _platform(db, who)
    refused = _move(client, headers, _ref(db, sid), _user_ref(db, first))
    assert refused.status_code == 403, refused.text
    assert db.subscriptions.find_one({"id": sid})["owner_user_id"] == buyer
    assert db.billing_actions.count_documents({"action": "subscription.buyer_move"}) == 0


@pytest.mark.parametrize("target", ["staff_of_the_barn", "a_manager_of_another_barn", "the_departed_buyer",
                                    "a_deleted_manager", "nobody_by_that_reference"])
def test_the_buyer_can_only_become_a_current_manager_of_that_barn(client, isolated_app_database, stripe, target):  # noqa: F811
    db = isolated_app_database
    barn_id, buyer, sid, _, _, _ = _deleted_buyers_barn(db)
    if target == "staff_of_the_barn":
        uid, _ = _member(db, barn_id, "groom")
    elif target == "a_manager_of_another_barn":
        uid, _ = _member(db, _barn(db, "Elsewhere"), "barn_manager")
    elif target == "a_deleted_manager":
        uid, _ = _member(db, barn_id, "barn_manager")
        _delete(db, uid)
    else:
        uid = buyer
    manager_ref = "au_" + "0" * 24 if target == "nobody_by_that_reference" else _user_ref(db, uid)
    refused = _move(client, _platform(db), _ref(db, sid), manager_ref)
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"] == {"code": "plan_buyer_not_a_manager",
                                        "message": "That person is not a current manager of this barn. Nothing was changed."}
    row = db.subscriptions.find_one({"id": sid})
    assert row["owner_user_id"] == buyer and "buyer_moved_at" not in row
    assert db.audit_log.count_documents({"action": "admin.billing.subscription.buyer_move"}) == 0


@pytest.mark.parametrize("plan", ["its_buyer_is_a_living_account", "it_has_ended", "it_is_a_persons_own_plan", "it_is_a_comp"])
def test_a_plan_the_alert_would_not_list_offers_no_move_and_refuses_one(client, isolated_app_database, stripe, plan):  # noqa: F811
    db = isolated_app_database
    barn_id = _barn(db)
    buyer, _ = _member(db, barn_id, "barn_manager")
    other, _ = _member(db, barn_id, "barn_manager")
    sid = _plan_of(db, barn_id, buyer)
    if plan != "its_buyer_is_a_living_account":
        _delete(db, buyer)
    if plan == "it_has_ended":
        db.subscriptions.update_one({"id": sid}, {"$set": {"status": "canceled"}})
    elif plan == "it_is_a_persons_own_plan":
        db.barns.update_one({"id": barn_id}, {"$set": {"account_type": "individual_owner", "owner_user_id": buyer}})
    elif plan == "it_is_a_comp":
        db.subscriptions.update_one({"id": sid}, {"$set": {"billing_provider": "comped"}})
    billing, ref = _platform(db), _ref(db, sid)
    assert _detail(client, billing, ref)["buyer"] is None
    refused = _move(client, billing, ref, _user_ref(db, other))
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "plan_buyer_not_deleted", refused.text
    assert db.subscriptions.find_one({"id": sid})["owner_user_id"] == buyer


def test_a_reason_is_required_and_a_reference_that_is_not_one_is_not_found(client, isolated_app_database, stripe):  # noqa: F811
    db = isolated_app_database
    _, buyer, sid, first, _, _ = _deleted_buyers_barn(db)
    billing, ref = _platform(db), _ref(db, sid)
    assert _move(client, billing, ref, _user_ref(db, first), reason="short").status_code == 422
    # The raw ids are never an address: only the portal's opaque references are.
    assert _move(client, billing, sid, _user_ref(db, first)).status_code == 404
    assert _move(client, billing, ref, first).status_code == 404
    assert _move(client, billing, "as_" + "0" * 24, _user_ref(db, first)).status_code == 404
    assert db.subscriptions.find_one({"id": sid})["owner_user_id"] == buyer
