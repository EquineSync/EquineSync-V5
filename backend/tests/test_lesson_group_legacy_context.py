"""Current family authority follows auth's supported legacy-primary home rule.

Real app/MongoDB. The fixture changes its barn before any test data is seeded;
all authority changes use existing records, after authentication where stated.
"""
import pytest

from core.tenancy import PRIMARY_BARN_ID
import test_lesson_group_openings as gt

db = gt.db
_dates_now = gt._dates_now


@pytest.fixture(autouse=True)
def _primary_scope(monkeypatch):
    monkeypatch.setattr(gt, "BARN", PRIMARY_BARN_ID)


def _join(client, opening, rid, *, active=False):
    headers = gt.h()
    if active:
        headers["X-Active-Barn"] = PRIMARY_BARN_ID
    return client.post("/api/my-lessons/group-lessons/join", headers=headers, json={
        "request_id": rid, "opening_id": opening["id"], "date": gt.DAY3.isoformat(), "rider_id": "r_a"})


def _artifacts(db, expected, rid=None):
    assert db.lessons.count_documents({}) == expected
    assert db.lesson_group_join_receipts.count_documents({}) == expected
    assert db.audit_log.count_documents({"action": "lesson_group.joined"}) == expected
    if expected:
        receipt = db.lesson_group_join_receipts.find_one({"request_id": rid})
        assert receipt and receipt["barn_id"] == PRIMARY_BARN_ID
        assert db.lessons.find_one({"id": receipt["lesson_id"], "barn_id": PRIMARY_BARN_ID})


@pytest.mark.parametrize("home", ["missing", "null", "empty"])
@pytest.mark.parametrize("phase", ["join", "replay"])
def test_primary_family_join_and_receipt_replay_accept_auth_supported_legacy_homes(client, db, home, phase):
    opening = gt.ok(gt.make_group(client))
    rid = "legacy-primary-" + home + "-" + phase
    winner = gt.ok(_join(client, opening, rid)) if phase == "replay" else None
    change = {"$unset": {"barn_id": ""}} if home == "missing" else {"$set": {"barn_id": None if home == "null" else ""}}
    db.users.update_one({"id": "rider_a"}, change)
    answer = _join(client, opening, rid)
    assert answer.status_code == 200, answer.text
    # The same canonical fresh reader also keeps advisory discovery consistent.
    shown = gt.dates(client)
    assert any(row["opening_id"] == opening["id"] and row["date"] == gt.DAY3.isoformat() for row in shown)
    if winner is not None:
        assert answer.json() == winner
    _artifacts(db, 1, rid)
    raw = db.users.find_one({"id": "rider_a"})
    if home == "missing":
        assert "barn_id" not in raw
    else:
        assert raw["barn_id"] == (None if home == "null" else "")


def _second_barn_actor(db, *, membership=True):
    db.barns.insert_one({"id": "other_home", "status": "active", "timezone": "UTC"})
    db.users.update_one({"id": "rider_a"}, {"$set": {"barn_id": "other_home", "role": "barn_manager"}})
    if membership:
        db.account_memberships.insert_one({
            "id": "legacy_primary_member", "compatibility_key": "legacy-primary-member",
            "user_id": "rider_a", "source": "invite", "account_type": "facility",
            "account_id": PRIMARY_BARN_ID, "barn_id": PRIMARY_BARN_ID,
            "membership_status": "active", "role_status": "active", "role": "rider"})


def test_explicit_other_home_uses_current_primary_membership_role_for_join_and_replay(client, db):
    opening = gt.ok(gt.make_group(client))
    _second_barn_actor(db)
    rid = "legacy-explicit-valid"
    first = gt.ok(_join(client, opening, rid, active=True))
    assert gt.ok(_join(client, opening, rid, active=True)) == first
    _artifacts(db, 1, rid)
    raw = db.users.find_one({"id": "rider_a"})
    assert raw["barn_id"] == "other_home" and raw["role"] == "barn_manager"


@pytest.mark.parametrize("membership", ["missing", "inactive"])
def test_explicit_other_home_never_inherits_primary_without_a_current_membership(client, db, membership):
    opening = gt.ok(gt.make_group(client))
    _second_barn_actor(db, membership=membership != "missing")
    if membership == "inactive":
        db.account_memberships.update_one({"id": "legacy_primary_member"}, {"$set": {"membership_status": "inactive"}})
    answer = _join(client, opening, "legacy-explicit-" + membership, active=True)
    assert answer.status_code == 403 and answer.json().get("detail") == "You are not a member of that barn", answer.text
    _artifacts(db, 0)


@pytest.mark.parametrize("changed", ["membership_revoked", "membership_role_changed"])
def test_primary_membership_is_rechecked_after_auth_before_group_admission(client, db, monkeypatch, changed):
    from core import lesson_booking_writer
    opening = gt.ok(gt.make_group(client))
    _second_barn_actor(db)
    original = lesson_booking_writer.book
    calls = []

    async def changed_after_auth(router, fields, request, user, also, **options):
        calls.append(user["role"])
        assert user["role"] == "rider" and user["barn_id"] == PRIMARY_BARN_ID
        fields_changed = {"membership_status": "inactive"} if changed == "membership_revoked" else {"role": "parent"}
        db.account_memberships.update_one({"id": "legacy_primary_member"}, {"$set": fields_changed})
        return await original(router, fields, request, user, also, **options)

    monkeypatch.setattr(lesson_booking_writer, "book", changed_after_auth)
    answer = _join(client, opening, "legacy-current-" + changed, active=True)
    expected = (409, "The account is unavailable in this facility") if changed == "membership_revoked" else (403, "Your lesson workspace is unavailable in this context")
    assert (answer.status_code, answer.json().get("detail")) == expected, answer.text
    assert calls == ["rider"], "the authority change must follow successful request authentication"
    _artifacts(db, 0)


@pytest.mark.parametrize("changed", ["account_unavailable", "role_changed", "session_changed", "actor_deleted"])
def test_legacy_home_normalization_keeps_fresh_actor_guards(client, db, monkeypatch, changed):
    from core import lesson_booking_writer
    opening = gt.ok(gt.make_group(client))
    original = lesson_booking_writer.book
    calls = []

    async def changed_after_auth(router, fields, request, user, also, **options):
        calls.append(user["role"])
        if changed == "actor_deleted":
            db.users.delete_one({"id": "rider_a"})
        else:
            updates = {"account_unavailable": {"account_status": "suspended"}, "role_changed": {"role": "parent"},
                       "session_changed": {"session_version": 1}}[changed]
            db.users.update_one({"id": "rider_a"}, {"$set": updates})
        return await original(router, fields, request, user, also, **options)

    monkeypatch.setattr(lesson_booking_writer, "book", changed_after_auth)
    answer = _join(client, opening, "legacy-actor-" + changed)
    detail = {"account_unavailable": "The account is unavailable in this facility", "actor_deleted": "The account is unavailable in this facility",
              "role_changed": "Your lesson workspace is unavailable in this context", "session_changed": "This lesson session changed; sign in again"}[changed]
    status = 409 if changed in {"account_unavailable", "actor_deleted"} else 403
    assert (answer.status_code, answer.json().get("detail")) == (status, detail), answer.text
    assert calls == ["rider"], "the authority change must follow successful request authentication"
    _artifacts(db, 0)
