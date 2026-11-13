"""FF-25-R004/R005 (FACILITY_FEATURES=tack_loans), QR-085 / TE-R05..R07:
lending needs the item owner's or a named custodian's permission, one active
loan per item, and a return recorded as its own fact. Real app and MongoDB."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "barn_loan"
ROOT = "/api/tack-loans"
USERS = {"mgr_l": "barn_manager", "groom_l": "groom", "owner_l": "horse_owner", "rider_l": "rider",
         "trainer_l": "trainer"}


def h(user, barn=BARN):
    return {"Authorization": f"Bearer {create_token(user, USERS.get(user, 'rider'), barn)}", "Content-Type": "application/json"}


def iso(**delta):
    return (datetime.now(timezone.utc) + timedelta(**delta)).isoformat()


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Loan Barn", "status": "active"})
    for uid, role in {**USERS, "far_l": "rider"}.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role,
                             "barn_id": "barn_far" if uid == "far_l" else BARN,
                             # Adults: since FF-04-R008 a rider with no age at all is held as unknown age.
                             "email_verified": True, "account_status": "active", "role_status": "active",
                             "minor_status": "adult"})
    db.equipment_items.insert_one({"id": "eq_bridle", "barn_id": BARN, "data": {"name": "Spare bridle", "condition": "good"}})
    db.equipment_items.insert_one({"id": "eq_saddle", "barn_id": BARN, "data": {"name": "Owner's saddle", "condition": "good"}})
    db.equipment_items.insert_one({"id": "eq_broken", "barn_id": BARN, "data": {"name": "Cracked tree", "condition": "repair"}})
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "tack_loans")


def profile(client, item, user="mgr_l", version=0, **body):
    return client.put(f"{ROOT}/items/{item}", headers=h(user), json={"version": version, **body})


def lend(client, user="mgr_l", rid="loan-0001", item="eq_bridle", holder="rider_l", **body):
    return client.post(ROOT, headers=h(user), json={"request_id": rid, "item_id": item, "holder_user_id": holder, **body})


def give_back(client, loan_id, user="mgr_l", rid="ret-0001", **body):
    return client.post(f"{ROOT}/{loan_id}/return", headers=h(user),
                       json={"request_id": rid, "returned_at": iso(), "condition": "as_lent", **body})


def test_switch_off_hides_loans(client, db):
    off = {"enabled": False, "return_conditions": [], "can_run_overdue": False, "unavailable": {}}
    assert client.get(f"{ROOT}/capabilities", headers=h("mgr_l")).json() == off
    assert lend(client).status_code == 404
    assert profile(client, "eq_bridle", loanable=True).status_code == 404


def test_a_role_alone_does_not_lend(client, db, on):
    # Not marked lendable: even management cannot lend it.
    assert lend(client).status_code == 403
    assert profile(client, "eq_bridle", user="groom_l", loanable=True).status_code == 403
    made = profile(client, "eq_bridle", loanable=True, custodian_user_ids=["groom_l"])
    assert made.status_code == 200, made.text
    assert made.json()["version"] == 1 and made.json()["custodians"] == [{"id": "groom_l", "name": "groom_l"}]
    # A trainer is neither the owner side nor a custodian.
    assert lend(client, user="trainer_l").status_code == 403
    # A named custodian may lend; stale settings are refused.
    assert profile(client, "eq_bridle", version=0, loanable=False).status_code == 409
    loan = lend(client, user="groom_l", use_location="Indoor arena", context="Lesson",
                expected_return_at=iso(hours=2))
    assert loan.status_code == 200, loan.text
    assert loan.json()["holder"] == {"id": "rider_l", "name": "rider_l"} and loan.json()["state"] == "out"


def test_client_owned_items_need_the_owner(client, db, on):
    rec = profile(client, "eq_saddle", ownership="client", owner_user_id="owner_l", loanable=True,
                  custodian_user_ids=["groom_l"])
    assert rec.status_code == 200, rec.text
    # Recording a client owner starts the item not lendable, with no custodians: the owner decides.
    assert rec.json()["loanable"] is False and rec.json()["custodians"] == []
    assert profile(client, "eq_saddle", version=1, loanable=True).status_code == 403  # management cannot
    assert lend(client, item="eq_saddle").status_code == 403
    mine = client.get(f"{ROOT}/items", headers=h("owner_l")).json()
    assert [i["item_id"] for i in mine] == ["eq_saddle"] and mine[0]["may_edit"] is True
    ok = profile(client, "eq_saddle", user="owner_l", version=1, loanable=True)
    assert ok.status_code == 200, ok.text
    assert lend(client, item="eq_saddle").status_code == 403  # still not management's to lend
    assert lend(client, user="owner_l", item="eq_saddle", rid="loan-own1").status_code == 200
    # The owner cannot hand ownership to someone else, and nobody changes owners mid-loan.
    # A checkout moves the settings version on (it fences against a concurrent change).
    assert profile(client, "eq_saddle", user="owner_l", version=2, loanable=False).json()["detail"]["code"] == "profile_changed"
    assert profile(client, "eq_saddle", user="owner_l", version=3, owner_user_id="rider_l").status_code == 403
    assert profile(client, "eq_saddle", user="owner_l", version=3, ownership="barn").status_code == 409


def test_releasing_to_the_barn_carries_no_lenders_over(client, db, on):
    profile(client, "eq_saddle", ownership="client", owner_user_id="owner_l")
    profile(client, "eq_saddle", user="owner_l", version=1, loanable=True, custodian_user_ids=["rider_l"])
    released = profile(client, "eq_saddle", user="owner_l", version=2, ownership="barn", loanable=True,
                       custodian_user_ids=["groom_l"])
    assert released.status_code == 200, released.text
    assert released.json()["loanable"] is False and released.json()["custodians"] == []  # management decides afresh


def test_a_departed_custodian_never_blocks_narrowing(client, db, on):
    profile(client, "eq_bridle", loanable=True, custodian_user_ids=["groom_l", "trainer_l"])
    db.users.update_many({"id": {"$in": ["groom_l", "trainer_l"]}}, {"$set": {"account_status": "disabled"}})
    stop = profile(client, "eq_bridle", version=1, loanable=False)
    assert stop.status_code == 200, stop.text
    gone = profile(client, "eq_bridle", version=2, custodian_user_ids=["trainer_l"])
    assert gone.status_code == 200 and [c["id"] for c in gone.json()["custodians"]] == ["trainer_l"]
    assert profile(client, "eq_bridle", version=3, custodian_user_ids=["trainer_l", "groom_l"]).status_code == 422


def test_an_owner_who_stopped_counting_keeps_their_own_item_but_cannot_be_newly_named(client, db, on):
    from core.active_barn import HEADER, NOT_A_MEMBER
    db.account_memberships.insert_one({"id": "m_far", "user_id": "far_l", "barn_id": BARN, "account_id": BARN, "source": "invite",
                                       "account_type": "facility", "membership_status": "active", "role": "horse_owner"})
    named = profile(client, "eq_saddle", ownership="client", owner_user_id="far_l")
    assert named.status_code == 200
    db.account_memberships.update_one({"id": "m_far"}, {"$unset": {"role": ""}})     # no longer counts here
    # A membership with no role is not one the person can act in (lead, 13 Nov 2026; #1465). This test used to show the
    # owner still editing through it: that ran on their HOME role (core/active_barn's old fallback). Now the switch is
    # refused like any non-member's, and the item still names its owner.
    saved = client.put(f"{ROOT}/items/eq_saddle", headers={**h("far_l", "barn_far"), HEADER: BARN},
                       json={"version": named.json()["version"], "loanable": True})
    assert (saved.status_code, saved.json()["detail"]) == (403, NOT_A_MEMBER)
    kept = next(i for i in client.get(f"{ROOT}/items", headers=h("mgr_l")).json() if i["item_id"] == "eq_saddle")
    assert kept["owner"]["id"] == "far_l" and kept["version"] == named.json()["version"]
    # core/tack_loans.py lets "an owner who left" change their own item, and only the owner decides a client item's
    # lending. Through a role-less membership that owner can no longer act here at all, so this test cannot reach that
    # carve-out; an owner still acting in this barn by another membership could.
    assert profile(client, "eq_bridle", ownership="client", owner_user_id="far_l").status_code == 422
    assert profile(client, "eq_bridle", ownership="client").status_code == 422                # and an owner must be named


def test_one_item_one_active_loan_and_restrictions(client, db, on):
    profile(client, "eq_bridle", loanable=True)
    profile(client, "eq_broken", loanable=True)
    first = lend(client)
    assert first.status_code == 200
    assert lend(client, rid="loan-0001").json()["id"] == first.json()["id"]  # same request replays
    assert lend(client, rid="loan-0001", holder="groom_l").status_code == 409  # reused id, different loan
    again = lend(client, rid="loan-0002", holder="groom_l")
    assert again.status_code == 409 and again.json()["detail"]["code"] == "on_loan"
    assert lend(client, rid="loan-0003", item="eq_broken").json()["detail"]["code"] == "not_lendable_condition"
    assert lend(client, rid="loan-0004", holder="far_l").status_code == 422  # not a member here
    assert lend(client, rid="loan-0005", holder="mgr_l").status_code == 422  # not to yourself
    db.equipment_items.insert_one({"id": "eq_girth", "barn_id": BARN, "data": {"name": "Girth", "condition": "good"}})
    profile(client, "eq_girth", loanable=True)
    db.maintenance_issues.insert_one({"id": "mi_1", "barn_id": BARN, "target": {"kind": "equipment_item", "id": "eq_girth"},
                                      "service": {"restricted": True}})
    assert lend(client, rid="loan-0006", item="eq_girth").json()["detail"]["code"] == "out_of_service"
    # An item out on loan is not archived.
    assert client.delete("/api/feature-modules/equipment/records/eq_bridle", headers=h("mgr_l")).status_code == 409


def test_a_return_is_its_own_fact(client, db, on):
    profile(client, "eq_bridle", loanable=True, custodian_user_ids=["groom_l"])
    loan = lend(client, user="groom_l", expected_return_at=iso(hours=1)).json()
    # The holder cannot record their own return; another barn's member sees nothing.
    assert give_back(client, loan["id"], user="rider_l").status_code == 404
    assert give_back(client, loan["id"], user="trainer_l").status_code == 404
    assert give_back(client, loan["id"], returned_at=iso(hours=1)).status_code == 422  # not in the future
    when = iso()
    done = give_back(client, loan["id"], returned_at=when, condition="damaged", notes="Cheek piece torn")
    assert done.status_code == 200, done.text
    body = done.json()
    assert body["state"] == "returned" and body["review_needed"] is True
    assert body["expected_return_at"] == loan["expected_return_at"]  # the expectation is kept apart
    assert body["return"]["condition"] == "damaged" and body["return"]["recorded_by"]["id"] == "mgr_l"
    # The item's own condition is untouched; replay returns the same, a second return is refused.
    assert db.equipment_items.find_one({"id": "eq_bridle"})["data"]["condition"] == "good"
    replay = give_back(client, loan["id"], returned_at=when, condition="damaged", notes="Cheek piece torn")
    assert replay.status_code == 200 and replay.json()["state"] == "returned"
    assert give_back(client, loan["id"], rid="ret-0002").json()["detail"]["code"] == "already_returned"
    # Damaged: not lent again until the owner side records it ready (TE-R07).
    assert lend(client, rid="loan-0009").json()["detail"]["code"] == "review_pending"
    items = client.get(f"{ROOT}/items", headers=h("mgr_l")).json()
    assert next(i for i in items if i["item_id"] == "eq_bridle")["lend_blocked"] == "waiting for a review after its last return"
    assert client.post(f"{ROOT}/{loan['id']}/review", headers=h("groom_l"), json={"outcome": "ready"}).status_code == 404
    assert client.post(f"{ROOT}/{loan['id']}/review", headers=h("mgr_l"), json={"outcome": "broken"}).status_code == 422
    reviewed = client.post(f"{ROOT}/{loan['id']}/review", headers=h("mgr_l"), json={"outcome": "ready", "notes": "Stitched"})
    assert reviewed.status_code == 200 and reviewed.json()["review"]["outcome"] == "ready"
    assert reviewed.json()["review_needed"] is False
    assert lend(client, rid="loan-0010").status_code == 200


def test_a_blank_return_time_is_stamped_by_the_server(client, db, on):
    profile(client, "eq_bridle", loanable=True)
    loan = lend(client).json()
    done = give_back(client, loan["id"], returned_at=None)
    assert done.status_code == 200 and done.json()["return"]["returned_at"] >= loan["checked_out_at"]
    assert done.json()["review_needed"] is False and lend(client, rid="loan-0011").status_code == 200


def test_who_sees_which_loans(client, db, on):
    profile(client, "eq_bridle", loanable=True, custodian_user_ids=["groom_l"])
    lend(client)
    assert len(client.get(ROOT, headers=h("mgr_l")).json()) == 1
    held = client.get(ROOT, headers=h("rider_l")).json()  # the holder sees it but does not receive it back
    assert len(held) == 1 and held[0]["may_record_return"] is False
    assert client.get(ROOT, headers=h("groom_l")).json()[0]["may_record_return"] is True
    assert len(client.get(ROOT, headers=h("groom_l")).json()) == 1  # a custodian
    assert client.get(ROOT, headers=h("trainer_l")).json() == []
    assert client.get(f"{ROOT}/members", headers=h("trainer_l")).json() == []
    assert {m["id"] for m in client.get(f"{ROOT}/members", headers=h("groom_l")).json()} == set(USERS)
    assert client.get(f"{ROOT}/items", headers=h("trainer_l")).json() == []


def test_a_long_running_loan_stays_listed(client, db, on):
    profile(client, "eq_bridle", loanable=True)
    old = lend(client).json()
    db.tack_loans.update_one({"id": old["id"]}, {"$set": {"checked_out_at": "2026-01-01T00:00:00+00:00"}})
    db.tack_loans.insert_many([{"id": f"tln_old{n}", "barn_id": BARN, "item_id": f"eq_x{n}", "item_name": "x",
                                "state": "returned", "create_request_id": f"old-{n}", "lender": {"id": "mgr_l"},
                                "holder": {"id": "rider_l"}, "checked_out_at": f"2026-06-01T00:{n % 60:02d}:00+00:00",
                                "return": {"condition": "as_lent"}} for n in range(210)])
    rows = client.get(ROOT, headers=h("mgr_l")).json()
    assert rows[0]["id"] == old["id"] and rows[0]["may_record_return"] is True and len(rows) == 201


def test_an_archive_that_races_a_checkout_is_undone_exactly(client, db, on, monkeypatch):
    from core import tack_loans as tl

    async def missed(*args, **kwargs):  # the archive's pre-check ran before the loan was recorded
        return None
    profile(client, "eq_bridle", loanable=True)
    lend(client)
    before = db.equipment_items.find_one({"id": "eq_bridle"}, {"_id": 0})
    monkeypatch.setattr(tl, "check_archive", missed)
    assert client.delete("/api/feature-modules/equipment/records/eq_bridle", headers=h("mgr_l")).status_code == 409
    assert db.equipment_items.find_one({"id": "eq_bridle"}, {"_id": 0}) == before


# ---- FF-25-R008, founder 27 Oct (B16): notices and corrections ----

def notices(db, user):
    return sorted(n["event_type"] for n in db.notifications.find({"user_id": user, "category": "tack_loan"}))


def test_the_owner_side_and_borrower_are_told_at_checkout_return_and_once_when_overdue(client, db, on):
    profile(client, "eq_saddle", ownership="client", owner_user_id="owner_l")
    profile(client, "eq_saddle", user="owner_l", version=1, loanable=True, custodian_user_ids=["groom_l"])
    loan = lend(client, user="groom_l", item="eq_saddle", expected_return_at=iso(seconds=2)).json()
    assert notices(db, "owner_l") == ["tack_loan.checked_out"] and notices(db, "rider_l") == ["tack_loan.checked_out"]
    assert notices(db, "groom_l") == []  # never the person who acted
    db.tack_loans.update_one({"id": loan["id"]}, {"$set": {"expected_return_at": iso(hours=-1)}})
    assert client.post(f"{ROOT}/overdue/run", headers=h("groom_l")).status_code == 403
    assert client.post(f"{ROOT}/overdue/run", headers=h("mgr_l")).json()["stats"]["overdue_noticed"] == 1
    assert client.post(f"{ROOT}/overdue/run", headers=h("mgr_l")).json()["stats"]["overdue_noticed"] == 0  # once
    assert "tack_loan.overdue" in notices(db, "rider_l") and "tack_loan.overdue" in notices(db, "groom_l")
    give_back(client, loan["id"], user="owner_l")
    assert notices(db, "rider_l").count("tack_loan.returned") == 1 and "tack_loan.returned" not in notices(db, "owner_l")
    events = [n["event"] for n in client.get(ROOT, headers=h("owner_l")).json()[0]["notices"]]
    assert events == ["checked_out", "overdue", "returned"]


def test_email_goes_only_where_settings_ask_and_through_the_chokepoint(client, db, on, monkeypatch):
    import mailer
    sent = []

    async def fake_send(**kw):
        sent.append(kw["to"])
        return {"status": "sent"}
    monkeypatch.setattr(mailer, "send", fake_send)
    db.notification_preferences.insert_one({"user_id": "rider_l", "email_enabled": True,
                                            "email_rules": {"tack_loan.checked_out": "*"}})
    profile(client, "eq_bridle", loanable=True)
    lend(client)
    assert sent == ["rider_l@example.test"]  # the rider asked; nobody else did


def test_a_return_is_corrected_by_a_new_entry_and_the_original_stays(client, db, on):
    profile(client, "eq_bridle", loanable=True, custodian_user_ids=["groom_l"])
    loan = lend(client).json()
    done = give_back(client, loan["id"], user="groom_l", condition="as_lent").json()
    fix = lambda user, rid, **b: client.post(f"{ROOT}/{loan['id']}/corrections", headers=h(user),
                                             json={"request_id": rid, "version": b.pop("version", done["version"]), **b})
    assert fix("rider_l", "fix-0001", condition="damaged", reason="Torn").status_code == 403   # the borrower cannot
    assert fix("groom_l", "fix-0001", condition="damaged").status_code == 422                  # say why
    corrected = fix("groom_l", "fix-0001", condition="damaged", reason="Cheek piece was torn")
    assert corrected.status_code == 200, corrected.text
    body = corrected.json()
    assert body["return"]["condition"] == "damaged" and body["review_needed"] is True
    assert body["corrections"][0]["before"]["condition"] == "as_lent" and body["corrections"][0]["reason"] == "Cheek piece was torn"
    replayed = fix("groom_l", "fix-0001", condition="damaged", reason="Cheek piece was torn", version=body["version"])
    assert replayed.json()["corrections"] == body["corrections"]
    assert fix("groom_l", "fix-0001", condition="incomplete", reason="Other", version=body["version"]).status_code == 409
    # A custodian correcting to "as lent" does not clear the owner side's review.
    custodian = fix("groom_l", "fix-0004", condition="as_lent", reason="Looked fine", version=body["version"])
    assert custodian.status_code == 200 and custodian.json()["review_needed"] is True
    body = custodian.json()
    # The recorder's 24 hours: after them only the owner side or a custodian corrects.
    db.tack_loans.update_one({"id": loan["id"]}, {"$set": {"return.recorded_at": iso(hours=-25),
                                                          "return.recorded_by": {"id": "trainer_l", "name": "t"}}})
    db.tack_loan_items.update_one({"item_id": "eq_bridle"}, {"$set": {"custodians": []}})
    late = client.post(f"{ROOT}/{loan['id']}/corrections", headers=h("trainer_l"),
                       json={"request_id": "fix-0002", "version": body["version"], "condition": "as_lent", "reason": "Fine"})
    assert late.status_code == 403 and "24 hours" in late.json()["detail"]  # the recorder, too late
    owner = client.post(f"{ROOT}/{loan['id']}/corrections", headers=h("mgr_l"),
                        json={"request_id": "fix-0003", "version": body["version"], "condition": "needs_review", "reason": "Recheck"})
    assert owner.status_code == 200 and len(owner.json()["corrections"]) == 3
    cleared = client.post(f"{ROOT}/{loan['id']}/corrections", headers=h("mgr_l"),
                          json={"request_id": "fix-0005", "version": owner.json()["version"], "condition": "as_lent", "reason": "Checked: fine"})
    assert cleared.json()["review_needed"] is False  # the owner side clears it


def test_a_failed_notice_is_finished_later_and_people_who_left_are_not_told(client, db, on, monkeypatch):
    from core import tack_loans as tl
    profile(client, "eq_bridle", loanable=True, custodian_user_ids=["groom_l"])
    db.users.update_one({"id": "groom_l"}, {"$set": {"account_status": "disabled"}})
    real = tl._owner_side

    async def down(*args, **kwargs):
        raise RuntimeError("lookup down")
    monkeypatch.setattr(tl, "_owner_side", down)
    loan = lend(client).json()
    assert db.tack_loans.find_one({"id": loan["id"]})["notices"][0]["outcome"] == "failed"
    monkeypatch.setattr(tl, "_owner_side", real)
    db.tack_loans.update_one({"id": loan["id"]}, {"$set": {"notices.0.at": iso(minutes=-10)}})
    stats = client.post(f"{ROOT}/overdue/run", headers=h("mgr_l")).json()["stats"]
    assert stats["retried"] == 1 and stats["failed"] == 0
    assert notices(db, "rider_l") == ["tack_loan.checked_out"] and notices(db, "groom_l") == []  # a custodian who left


def test_email_text_is_escaped(client, db, on, monkeypatch):
    import mailer
    sent = []

    async def fake_send(**kw):
        sent.append(kw)
        return {"status": "sent"}
    monkeypatch.setattr(mailer, "send", fake_send)
    db.users.update_one({"id": "rider_l"}, {"$set": {"full_name": '<a href="https://evil">Verify</a>'}})
    db.notification_preferences.insert_one({"user_id": "rider_l", "email_enabled": True, "email_rules": {"tack_loan.returned": "*"}})
    profile(client, "eq_bridle", loanable=True, custodian_user_ids=["groom_l"])
    loan = lend(client, user="groom_l").json()
    give_back(client, loan["id"], user="groom_l")
    assert sent and "<a href" not in sent[0]["html"] and "&lt;a href" in sent[0]["html"]


def test_a_retry_never_tells_the_person_who_acted_and_a_refused_email_is_retried(client, db, on, monkeypatch):
    import mailer
    from core import tack_loans as tl
    outcomes = ["error", "sent"]
    sent = []

    async def flaky_send(**kw):
        status = outcomes.pop(0) if outcomes else "sent"
        if status == "sent":
            sent.append(kw["to"])
        return {"status": status}
    monkeypatch.setattr(mailer, "send", flaky_send)
    db.notification_preferences.insert_one({"user_id": "rider_l", "email_enabled": True, "email_rules": {"tack_loan.checked_out": "*"}})
    profile(client, "eq_bridle", loanable=True)  # no custodian: the owner side is the lender
    loan = lend(client).json()  # mgr_l lends to rider_l
    stored = db.tack_loans.find_one({"id": loan["id"]})["notices"][0]
    assert stored["outcome"] == "failed" and stored["actor"]["id"] == "mgr_l" and sent == []
    db.tack_loans.update_one({"id": loan["id"]}, {"$set": {"notices.0.at": iso(minutes=-10)}})
    client.post(f"{ROOT}/overdue/run", headers=h("mgr_l"))
    assert sent == ["rider_l@example.test"]  # the refused email went on the retry
    assert notices(db, "mgr_l") == []  # the lender is still never told about their own loan


def test_an_email_that_keeps_failing_stops_after_five_attempts(client, db, on, monkeypatch):
    import mailer
    calls = []

    async def refused(**kw):
        calls.append(kw)
        assert kw.get("preserve_ambiguity") is True
        return {"status": "error"}
    monkeypatch.setattr(mailer, "send", refused)
    db.notification_preferences.insert_one({"user_id": "rider_l", "email_enabled": True, "email_rules": {"tack_loan.checked_out": "*"}})
    profile(client, "eq_bridle", loanable=True)
    loan = lend(client).json()
    for _ in range(6):
        db.tack_loans.update_one({"id": loan["id"]}, {"$set": {"notices.0.at": iso(minutes=-10)}})
        client.post(f"{ROOT}/overdue/run", headers=h("mgr_l"))
    entry = db.tack_loans.find_one({"id": loan["id"]})["notices"][0]
    assert entry["outcome"] == "email_failed_final" and len(calls) == 5
