"""G-096 (decided 25 Dec 2026), COMMS_FEATURES=provider_replies: an owner, or a guardian the provider wrote to in a minor
owner's place, replies in the inbox to a service provider's message about their horse (core/provider_replies). The reply
stays in that conversation and reaches only the provider, while the provider still holds Premium messaging and may still
write to this reader about this horse. Off, a provider's message stays read only, as before. Real MongoDB through the real
app: the provider's message is sent by the provider's own route."""
import pytest

from core import message_notices
from core import participant_replies as replies
from core import provider_replies
from core.auth import create_token
from test_participant_inbox_reads import BARN, guardian_record, headers, membership, seed
from test_participant_inbox_reads import row as member_message
from test_participant_replies import open_draft, payload, private_file, url

SWITCH = "provider_replies"
OWNER = ("owner", "horse_owner")
GUARDIAN = ("guardian", "parent")
RIDER = ("rider", "rider")
HELD = "A reply is unavailable in this conversation. Keep the private draft and review current access."


def provider_headers():
    return {"Authorization": "Bearer " + create_token("vet", "veterinarian", "other-barn")}


# Where a provider's grant for a horse is kept: a barn's provider assignment, or an owner's ledger grant (FD-27).
GRANTS = {"assignment": ("horse_provider_assignments", "hpa-vet"), "ledger": ("horse_access_grants", "g-vet")}


def world(db, owner="owner", grant="assignment"):
    seed(db)
    db.users.insert_one({"id": "vet", "barn_id": "other-barn", "role": "veterinarian", "full_name": "Val Vet",
                         "email": "vet@example.invalid", "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult",
                         "subscription_plan_code": "service_provider_premium", "subscription_status": "active"})
    db.horses.insert_one({"id": "h1", "barn_id": BARN, "name": "Comet", "status": "active", "owner_id": owner,
                          "secondary_owner_ids": ["peer"]})
    if grant == "assignment":
        db.horse_provider_assignments.insert_one({"id": "hpa-vet", "status": "active", "provider_user_id": "vet",
                                                  "horse_id": "h1", "barn_id": BARN, "category": "vet"})
    else:
        db.horse_access_grants.insert_one({"id": "g-vet", "grant_type": "ledger_view", "category": "provider",
                                           "grantee_user_id": "vet", "horse_id": "h1", "barn_id": BARN, "status": "active"})
    return db


def end_grant(db, grant="assignment"):
    collection, identity = GRANTS[grant]
    db[collection].update_one({"id": identity}, {"$set": {"status": "revoked"}})


def from_provider(client, to="owner"):
    sent = client.post("/api/service-provider/messages", headers=provider_headers(),
                       json={"horse_id": "h1", "to_user_id": to, "subject": "Trim notes", "body": "Front feet done today."})
    assert sent.status_code == 201, sent.text
    return sent.json()["id"]


def reply(client, root, actor=OWNER, request_id="provider-reply-20261227"):
    body = payload(client, actor, root, request_id)
    return body, client.post(url(root) + "/replies", headers=headers(*actor), json=body)


def opened(client, root, actor=OWNER):
    response = client.get(url(root), headers=headers(*actor))
    assert response.status_code == 200, response.text
    return response.json()


def provider_list(client, **params):
    response = client.get("/api/service-provider/messages", headers=provider_headers(), params=params)
    assert response.status_code == 200, response.text
    return response.json()["items"]


def stored(db):
    return db.messages.count_documents({replies.MARKER: True})


def raced(client, monkeypatch, root, actor, request_id, change):
    """A reply with ``change`` made after the transaction's own checks, before its fences."""
    body = payload(client, actor, root, request_id)
    original, changed = replies.attachment_rows, []

    async def interleave(*args, **kwargs):
        result = await original(*args, **kwargs)
        if not changed:
            changed.append(True)
            change()
        return result
    monkeypatch.setattr(replies, "attachment_rows", interleave)
    response = client.post(url(root) + "/replies", headers=headers(*actor), json=body)
    monkeypatch.setattr(replies, "attachment_rows", original)
    assert changed, "the change was never made"
    return response


def premium_on_a_plan_row(db):
    db.users.update_one({"id": "vet"}, {"$unset": {"subscription_plan_code": "", "subscription_status": ""}})
    db.subscriptions.insert_one({"id": "sub-vet", "owner_user_id": "vet", "plan_tier_code": "service_provider_premium",
                                 "status": "active", "billing_provider": "stripe", "updated_at": "2026-12-01T00:00:00+00:00"})


def test_switch_off_a_providers_message_stays_read_only(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    db = world(isolated_app_database)
    root = from_provider(client)
    assert opened(client, root)["capabilities"]["reply"] is False
    _, response = reply(client, root)
    assert response.status_code == 409 and response.json()["detail"] == HELD, response.text
    assert stored(db) == 0


@pytest.mark.parametrize("grant", sorted(GRANTS))
def test_the_named_owner_replies_in_the_conversation_and_the_provider_reads_it_about_the_horse(client, isolated_app_database, monkeypatch, grant):
    monkeypatch.setenv("COMMS_FEATURES", SWITCH)
    db = world(isolated_app_database, grant=grant)
    root = from_provider(client)
    assert opened(client, root)["capabilities"]["reply"] is True
    _, response = reply(client, root)
    assert response.status_code == 201, response.text
    receipt = response.json()
    assert receipt["state"] == "completed" and receipt["outcome"] == "stored_in_app"
    child = db.messages.find_one({"id": receipt["result"]["id"]}, {"_id": 0})
    assert child["from_user_id"] == "owner" and child["to_user_id"] == "vet"
    assert child["participant_user_ids"] == ["owner", "vet"]
    assert child["inbox_root_id"] == child["inbox_parent_id"] == root
    assert child["horse_id"] == "h1" and child["horse_name"] == "Comet"
    assert child["visibility"] == "direct" and "provider_message" not in child and "provider_user_id" not in child
    # It stays in the conversation, after the provider's message.
    assert [m["id"] for m in opened(client, root)["messages"]] == [root, child["id"]]
    # The provider reads it in their messages list, and under the horse.
    items = {m["id"]: m for m in provider_list(client)}
    assert root in items and items[child["id"]]["horse_name"] == "Comet"
    assert {m["id"] for m in provider_list(client, horse_id="h1")} == {root, child["id"]}
    # The rows the reply relied on were fenced in its transaction: the provider's account, their grant and the horse.
    # The grant and the horse were put back as they were, so what a share of the horse's ledger shows is unchanged.
    collection, identity = GRANTS[grant]
    assert db.users.find_one({"id": "vet"})[replies.SERIAL] == 1
    assert replies.SERIAL not in db[collection].find_one({"id": identity})
    assert replies.SERIAL not in db.horses.find_one({"id": "h1"})
    # A co-owner the provider didn't write to never reads it, so can't reply.
    assert client.get(url(root), headers=headers("peer", "horse_owner")).status_code == 404


def test_a_repeated_reply_is_stored_once(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", SWITCH)
    db = world(isolated_app_database)
    root = from_provider(client)
    body, first = reply(client, root)
    assert first.status_code == 201, first.text
    again = client.post(url(root) + "/replies", headers=headers(*OWNER), json=body)
    assert again.status_code == 201 and again.json()["replayed"] is True, again.text
    assert again.json()["result"]["id"] == first.json()["result"]["id"]
    assert stored(db) == 1


def test_the_provider_is_told_of_the_reply_in_the_app(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", f"{SWITCH},participant_reply_notices")
    db = world(isolated_app_database)
    root = from_provider(client)
    _, response = reply(client, root)
    assert response.status_code == 201, response.text
    assert response.json()["notification"] == {"status": "emitted"}
    event = db.task_events.find_one({"id": message_notices.event_id(response.json()["result"]["id"])}, {"_id": 0})
    assert event["recipient_user_ids"] == ["vet"] and event["payload_snapshot"]["conversation_id"] == root
    told = list(db.notifications.find({"event_type": "message.received", "user_id": "vet"}, {"_id": 0}))
    assert [b["conversation_id"] for b in told] == [root]


@pytest.mark.parametrize("change", [
    "grant_ended", "premium_lapsed", "no_longer_owner", "provider_age_unknown", "provider_inactive", "provider_suspended"])
def test_a_reply_is_held_once_the_provider_may_no_longer_write_to_this_reader(client, isolated_app_database, monkeypatch, change):
    monkeypatch.setenv("COMMS_FEATURES", SWITCH)
    db = world(isolated_app_database)
    root = from_provider(client)
    if change == "grant_ended":
        end_grant(db)
    elif change == "premium_lapsed":
        db.users.update_one({"id": "vet"}, {"$set": {"subscription_status": "canceled"}})
    elif change == "no_longer_owner":
        db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "peer", "secondary_owner_ids": []}})
    elif change == "provider_age_unknown":
        db.users.update_one({"id": "vet"}, {"$unset": {"minor_status": ""}})
    elif change == "provider_inactive":
        # Only the reply's own check of each person's role reads this: the provider's grant, plan and recipient
        # checks don't.
        db.users.update_one({"id": "vet"}, {"$set": {"role_status": "inactive"}})
    else:
        # The reply's own check of each person's account; for the provider it answers the held sentence too.
        db.users.update_one({"id": "vet"}, {"$set": {"account_status": "suspended"}})
    # The owner still reads what was sent to them; only the reply is held.
    assert opened(client, root)["capabilities"]["reply"] is False
    _, response = reply(client, root)
    assert response.status_code == 409 and response.json()["detail"] == HELD, response.text
    assert stored(db) == 0


# Each change lands after the transaction's own checks, before its fences: (the grant the world has, the change).
RACES = {
    "assignment_ended": ("assignment", lambda db: end_grant(db, "assignment")),
    "ledger_ended": ("ledger", lambda db: end_grant(db, "ledger")),
    "premium_lapsed": ("assignment", lambda db: db.users.update_one({"id": "vet"}, {"$set": {"subscription_status": "canceled"}})),
    "owner_changed": ("assignment", lambda db: db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "peer", "secondary_owner_ids": []}})),
}


@pytest.mark.parametrize("race", list(RACES))
def test_a_provider_change_while_the_reply_is_stored_holds_it(client, isolated_app_database, monkeypatch, race):
    monkeypatch.setenv("COMMS_FEATURES", SWITCH)
    grant, change = RACES[race]
    db = world(isolated_app_database, grant=grant)
    root = from_provider(client)
    response = raced(client, monkeypatch, root, OWNER, "provider-reply-race", lambda: change(db))
    assert response.status_code == 409 and response.json()["detail"] == HELD, response.text
    assert stored(db) == 0
    assert db[GRANTS[grant][0]].count_documents({replies.SERIAL: {"$exists": True}}) == 0
    assert db.horses.count_documents({replies.SERIAL: {"$exists": True}}) == 0


def guardian_world(db, grant="assignment"):
    """A teen owns the horse. With the minor sender rule on (C47), the provider writes to the teen's guardians in their
    place, never to the teen."""
    world(db, owner="teen", grant=grant)
    guardian_record(db)
    return db


@pytest.mark.parametrize("grant", sorted(GRANTS))
def test_a_guardian_the_provider_wrote_to_in_a_minors_place_replies_and_the_provider_reads_it(
        client, isolated_app_database, monkeypatch, grant):
    monkeypatch.setenv("COMMS_FEATURES", f"{SWITCH},minor_sender_policy")
    db = guardian_world(isolated_app_database, grant)
    root = from_provider(client, to="guardian")
    assert opened(client, root, GUARDIAN)["capabilities"]["reply"] is True
    _, response = reply(client, root, GUARDIAN, "provider-reply-guardian")
    assert response.status_code == 201, response.text
    child = db.messages.find_one({"id": response.json()["result"]["id"]}, {"_id": 0})
    assert child["from_user_id"] == "guardian" and child["to_user_id"] == "vet"
    assert child["participant_user_ids"] == ["guardian", "vet"] and child["horse_id"] == "h1"
    assert {m["id"] for m in provider_list(client, horse_id="h1")} == {root, child["id"]}
    # The teen never reads it, and nor does the teen's other guardian, whom the provider didn't write to.
    for actor in (("teen", "rider"), ("other-guardian", "parent")):
        assert client.get(url(root), headers=headers(*actor)).status_code in {403, 404}


async def file_a_report(mongo_db):
    """A protected report naming the guardian and the teen, filed by the report route's own writer."""
    from core import safeguarding
    reporter = await mongo_db.users.find_one({"id": "trainer"})
    report = await safeguarding.create_report(
        mongo_db, reporter, details="Synthetic protected report", about_user_id="guardian", about_description=None,
        student_profile_id="student-teen", anonymous=True, evidence_urls=[])
    return report["id"]


def held_guardian(db, change):
    if change == "rule_off":
        # The provider may now write to the teen directly, so the guardian is no longer in the teen's place. They are
        # still the horse's trainer, whom the provider may write to, but a trainer doesn't reply here.
        db.horses.update_one({"id": "h1"}, {"$set": {"trainer_id": "guardian"}})
    elif change == "withheld_by_a_report":
        import asyncio
        import os
        import motor.motor_asyncio

        async def file():
            mongo = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
            try:
                return await file_a_report(mongo[db.name])
            finally:
                mongo.close()
        report = asyncio.run(file())
        assert db.safeguarding_reports.find_one({"id": report})["guardian_notice_exception"] is True
    elif change == "link_revoked":
        db.guardian_links.update_one({"guardian_user_id": "guardian"}, {"$set": {"status": "revoked"}})
    elif change == "link_restricted":
        # As a lead's restriction of the link writes it (routes/student_guardians.py): the link stays active, and the
        # provider's recipients still offer the guardian, but it no longer stands for messaging.
        db.guardian_links.update_one({"guardian_user_id": "guardian"}, {"$set": {
            "restricted_scopes": [], "restricted_workflows": ["messaging"], "disputed": False}})
    elif change == "link_expired":
        # A link made with an end date (routes/student_guardians.py) that has passed; it stays active.
        db.guardian_links.update_one({"guardian_user_id": "guardian"}, {"$set": {"expires_at": "2026-01-01T00:00:00+00:00"}})
    else:   # turned_18: the barn records the teen as an adult on every record
        db.users.update_one({"id": "teen"}, {"$set": {"minor_status": "adult"}})
        db.student_profiles.update_one({"id": "student-teen"}, {"$set": {"minor_status": "adult"}})


@pytest.mark.parametrize("change", [
    "rule_off", "withheld_by_a_report", "link_revoked", "link_restricted", "link_expired", "turned_18"])
def test_a_guardian_is_held_once_they_no_longer_stand_in_for_the_minor_owner(client, isolated_app_database, monkeypatch, change):
    monkeypatch.setenv("COMMS_FEATURES", f"{SWITCH},minor_sender_policy")
    db = guardian_world(isolated_app_database)
    root = from_provider(client, to="guardian")
    held_guardian(db, change)
    if change == "rule_off":
        monkeypatch.setenv("COMMS_FEATURES", SWITCH)
    assert opened(client, root, GUARDIAN)["capabilities"]["reply"] is False
    _, response = reply(client, root, GUARDIAN, "provider-reply-guardian-held")
    assert response.status_code == 409 and response.json()["detail"] == HELD, response.text
    assert stored(db) == 0


DUPLICATE_LINKS = {
    # A second row for the guardian and the teen beside the clean link, judged with it per guardian and student
    # (core/care_item_instructions._link_blocks). The link route adds a row only while no other but a revoked one stands
    # (routes/student_guardians.py), and no route writes a link's suspension, so these two live rows are seeded directly.
    "suspended": ({"status": "active", "suspended_at": "2026-12-01T00:00:00+00:00"}, True),
    "disputed": ({"status": "active", "disputed": True}, True),
    # Disputed and restricted (the restriction route), then revoked, before the guardian was linked again: the old row
    # keeps its markers and blocks nothing.
    "revoked": ({"status": "revoked", "disputed": True, "restricted_workflows": ["messaging"]}, False),
}


@pytest.mark.parametrize("duplicate", sorted(DUPLICATE_LINKS))
def test_a_guardians_link_row_that_blocks_outweighs_a_clean_one(client, isolated_app_database, monkeypatch, duplicate):
    monkeypatch.setenv("COMMS_FEATURES", f"{SWITCH},minor_sender_policy")
    db = guardian_world(isolated_app_database)
    root = from_provider(client, to="guardian")
    marks, blocks = DUPLICATE_LINKS[duplicate]
    db.guardian_links.insert_one({"id": "link-guardian-" + duplicate, "barn_id": BARN, "student_profile_id": "student-teen",
                                  "guardian_user_id": "guardian", "authority_scopes": ["COMMUNICATION"], "version": 1,
                                  **marks})
    assert opened(client, root, GUARDIAN)["capabilities"]["reply"] is not blocks
    _, response = reply(client, root, GUARDIAN, "provider-reply-guardian-" + duplicate)
    if blocks:
        assert response.status_code == 409 and response.json()["detail"] == HELD, response.text
        assert stored(db) == 0
    else:
        assert response.status_code == 201, response.text
        assert stored(db) == 1


def age_on_a_rider_row(db):
    """The barn records the teen's age on their rider row (PUT /riders/{id}/age), stricter than the profile, which says
    adult; the teen's account holds no age of its own. Only the rider row makes the teen a minor."""
    db.users.update_one({"id": "teen"}, {"$unset": {"minor_status": ""}})
    db.student_profiles.update_one({"id": "student-teen"}, {"$set": {"minor_status": "adult"}})
    db.riders.insert_one({"id": "rider-teen", "barn_id": BARN, "user_id": "teen", "student_profile_id": "student-teen",
                          "status": "active", "minor_status": "minor_13_to_17"})


GUARDIAN_RACES = {
    # The rider row's age is corrected to adult: the teen is no longer a minor, so the guardian isn't in their place.
    "age_corrected": (age_on_a_rider_row,
                      lambda db: db.riders.update_one({"id": "rider-teen"}, {"$set": {"minor_status": "adult"}})),
    "link_revoked": (lambda db: None,
                     lambda db: db.guardian_links.update_one({"guardian_user_id": "guardian"}, {"$set": {"status": "revoked"}})),
}


@pytest.mark.parametrize("race", sorted(GUARDIAN_RACES))
def test_a_change_to_a_guardians_standing_while_the_reply_is_stored_holds_it(client, isolated_app_database, monkeypatch, race):
    monkeypatch.setenv("COMMS_FEATURES", f"{SWITCH},minor_sender_policy")
    db = guardian_world(isolated_app_database)
    before, change = GUARDIAN_RACES[race]
    before(db)
    root = from_provider(client, to="guardian")
    response = raced(client, monkeypatch, root, GUARDIAN, "provider-reply-guardian-race", lambda: change(db))
    assert response.status_code == 409 and response.json()["detail"] == HELD, response.text
    assert stored(db) == 0


def test_a_protected_report_filed_while_a_guardians_reply_is_stored_holds_it(client, isolated_app_database, monkeypatch):
    # The report names the guardian and the teen, and is filed by its own route's writer after the reply's own checks,
    # before its fences. A report is a new row: the reply writes the fence the report writes for the teen, so it tries
    # again, and the guardian is then withheld.
    monkeypatch.setenv("COMMS_FEATURES", f"{SWITCH},minor_sender_policy")
    db = guardian_world(isolated_app_database)
    root = from_provider(client, to="guardian")
    body = payload(client, GUARDIAN, root, "provider-reply-guardian-report")
    original, filed = replies.attachment_rows, []

    async def interleave(store, *args, **kwargs):
        result = await original(store, *args, **kwargs)
        if not filed:
            filed.append(await file_a_report(store.db))
        return result
    monkeypatch.setattr(replies, "attachment_rows", interleave)
    response = client.post(url(root) + "/replies", headers=headers(*GUARDIAN), json=body)
    assert filed, "the report was never filed"
    assert db.safeguarding_reports.find_one({"id": filed[0]})["guardian_notice_exception"] is True
    assert response.status_code == 409 and response.json()["detail"] == HELD, response.text
    assert stored(db) == 0


@pytest.mark.parametrize("owner", ["adult", "minor"])
def test_the_guardian_of_the_horses_minor_trainer_may_not_reply_here(client, isolated_app_database, monkeypatch, owner):
    # The provider writes to the minor trainer's guardian in the trainer's place, but only a minor owner's guardian
    # replies, also when an owner is a minor with guardians of their own.
    monkeypatch.setenv("COMMS_FEATURES", f"{SWITCH},minor_sender_policy")
    if owner == "adult":
        db = world(isolated_app_database)
        guardian_record(db)
        trainer, reader = "teen", GUARDIAN
    else:
        db = guardian_world(isolated_app_database)
        for uid, role, age in (("teen-trainer", "rider", "minor_13_to_17"), ("trainer-guardian", "parent", "adult")):
            db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(),
                                 "email": uid + "@example.invalid", "email_verified": True, "account_status": "active",
                                 "role_status": "active", "minor_status": age})
            membership(db, uid, role)
        db.student_profiles.insert_one({"id": "student-teen-trainer", "barn_id": BARN, "user_id": "teen-trainer",
                                        "minor_status": "minor_13_to_17"})
        db.guardian_links.insert_one({"id": "link-trainer-guardian", "barn_id": BARN,
                                      "student_profile_id": "student-teen-trainer", "guardian_user_id": "trainer-guardian",
                                      "status": "active", "authority_scopes": ["COMMUNICATION"], "version": 1})
        trainer, reader = "teen-trainer", ("trainer-guardian", "parent")
    db.horses.update_one({"id": "h1"}, {"$set": {"trainer_id": trainer}})
    root = from_provider(client, to=reader[0])
    assert opened(client, root, reader)["capabilities"]["reply"] is False
    _, response = reply(client, root, reader, "provider-reply-trainer-guardian")
    assert response.status_code == 409 and response.json()["detail"] == HELD, response.text
    assert stored(db) == 0


def test_the_horses_trainer_the_provider_wrote_to_may_not_reply_here(client, isolated_app_database, monkeypatch):
    # The provider may write to the horse's trainer and the barn's staff as well as its owners; a reply here is only an
    # owner's, or a guardian's in a minor owner's place.
    monkeypatch.setenv("COMMS_FEATURES", SWITCH)
    db = world(isolated_app_database)
    db.horses.update_one({"id": "h1"}, {"$set": {"trainer_id": "rider"}})
    root = from_provider(client, to="rider")
    assert opened(client, root, RIDER)["capabilities"]["reply"] is False
    _, response = reply(client, root, RIDER, "provider-reply-trainer")
    assert response.status_code == 409 and response.json()["detail"] == HELD, response.text
    assert stored(db) == 0


def test_premium_on_a_plan_row_is_fenced_and_left_as_it_was(client, isolated_app_database, monkeypatch):
    # A provider's Premium may be on a plan row rather than their account (core/provider_entitlements).
    monkeypatch.setenv("COMMS_FEATURES", SWITCH)
    db = world(isolated_app_database)
    premium_on_a_plan_row(db)
    root = from_provider(client)
    _, response = reply(client, root)
    assert response.status_code == 201, response.text
    assert replies.SERIAL not in db.subscriptions.find_one({"id": "sub-vet"})
    # Canceled while a second reply is stored, the plan makes it try again, and it is held.
    response = raced(client, monkeypatch, root, OWNER, "provider-reply-plan-race",
                     lambda: db.subscriptions.update_one({"id": "sub-vet"}, {"$set": {"status": "canceled"}}))
    assert response.status_code == 409 and response.json()["detail"] == HELD, response.text
    assert stored(db) == 1
    assert replies.SERIAL not in db.subscriptions.find_one({"id": "sub-vet"})


def test_a_reply_to_a_provider_with_a_file_is_held_and_the_file_stays_unsent(client, isolated_app_database, monkeypatch):
    # A provider opens a message's files only in their own barn, so a file on this reply would never reach them.
    monkeypatch.setenv("COMMS_FEATURES", SWITCH)
    db = world(isolated_app_database)
    root = from_provider(client)
    body = payload(client, OWNER, root, "provider-reply-file")
    identity, _ = private_file(client, open_draft(client, body, root))
    response = client.post(url(root) + "/replies", headers=headers(*OWNER), json={**body, "attachment_ids": [identity]})
    assert response.status_code == 409 and response.json()["detail"] == HELD, response.text
    assert stored(db) == 0 and db.message_attachments.find_one({"id": identity})["message_id"] is None
    # The same reply without the file is stored.
    _, plain = reply(client, root, request_id="provider-reply-no-file")
    assert plain.status_code == 201, plain.text
    assert stored(db) == 1


@pytest.mark.parametrize("grant", sorted(GRANTS))
def test_a_grant_with_no_barn_of_its_own_still_lets_the_owner_reply(client, isolated_app_database, monkeypatch, grant):
    # It reaches the horse wherever the horse is, as every provider read takes it, and this horse is in this barn.
    monkeypatch.setenv("COMMS_FEATURES", SWITCH)
    db = world(isolated_app_database, grant=grant)
    root = from_provider(client)
    collection, identity = GRANTS[grant]
    db[collection].update_one({"id": identity}, {"$unset": {"barn_id": ""}})
    assert opened(client, root)["capabilities"]["reply"] is True
    _, response = reply(client, root)
    assert response.status_code == 201, response.text
    assert stored(db) == 1


def test_a_grant_with_no_barn_is_held_once_its_horse_is_in_another_barn(client, isolated_app_database, monkeypatch):
    # A move (core/horse_moves) leaves provider assignments as they are, so a grant with no barn still finds the horse
    # in its new barn. The horse's own barn is what holds a reply here about it.
    monkeypatch.setenv("COMMS_FEATURES", SWITCH)
    db = world(isolated_app_database)
    root = from_provider(client)
    db.horse_provider_assignments.update_one({"id": "hpa-vet"}, {"$unset": {"barn_id": ""}})
    db.horses.update_one({"id": "h1"}, {"$set": {"barn_id": "barn-moved-to"}})
    assert opened(client, root)["capabilities"]["reply"] is False
    _, response = reply(client, root)
    assert response.status_code == 409 and response.json()["detail"] == HELD, response.text
    assert stored(db) == 0


def test_a_reply_between_a_shares_review_and_its_issue_leaves_the_review_good(client, isolated_app_database, monkeypatch):
    # FF-07-R003: a share is issued only at the version its issuer reviewed, hashed over the horse's ledger as the
    # recipient would see it, the provider's assignment row included. A reply in between changes nothing there.
    monkeypatch.setenv("COMMS_FEATURES", SWITCH)
    db = world(isolated_app_database)
    db.users.insert_one({"id": "fay", "barn_id": "other-barn", "role": "farrier", "full_name": "Fay Farrier",
                         "email": "fay@example.invalid", "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    root = from_provider(client)
    share = {"category": "provider", "purpose": "Second opinion on the front feet", "user_id": "fay"}
    reviewed = client.post("/api/horses/h1/ledger-access/review", headers=headers(*OWNER), json=share)
    assert reviewed.status_code == 200, reviewed.text
    version = reviewed.json()["projection_version"]
    _, response = reply(client, root)
    assert response.status_code == 201, response.text
    again = client.post("/api/horses/h1/ledger-access/review", headers=headers(*OWNER), json=share)
    assert again.status_code == 200 and again.json()["projection_version"] == version, again.text
    issued = client.post("/api/horses/h1/ledger-access", headers=headers(*OWNER), json={**share, "projection_version": version})
    assert issued.status_code == 200, issued.text


def test_an_owner_who_blocked_the_provider_is_held_and_the_block_still_stops_the_provider(
        client, isolated_app_database, monkeypatch):
    # FF-28-R008 (COMMS_FEATURES=contact_blocks): a block between the reader and the provider holds the reply, either
    # way round (decided 27 Dec 2026). The owner's block also stops the provider's messages to them.
    monkeypatch.setenv("COMMS_FEATURES", f"{SWITCH},contact_blocks")
    db = world(isolated_app_database)
    root = from_provider(client)
    made = client.post("/api/contact-blocks", headers=headers(*OWNER), json={"conversation_id": root, "message_id": root})
    assert made.status_code == 200, made.text
    assert opened(client, root)["capabilities"]["reply"] is False
    _, response = reply(client, root)
    assert response.status_code == 409 and response.json()["detail"] == HELD, response.text
    assert stored(db) == 0
    again = client.post("/api/service-provider/messages", headers=provider_headers(),
                        json={"horse_id": "h1", "to_user_id": "owner", "subject": "Follow-up", "body": "Recheck in two weeks."})
    assert again.status_code == 422 and again.json()["detail"]["code"] == "NO_ELIGIBLE_RECIPIENT", again.text


def test_a_provider_who_blocked_the_reader_is_held(client, isolated_app_database, monkeypatch):
    # Either way round (decided 27 Dec 2026). A provider can't make a block today (the block route needs a participant
    # role), so the block is made with the tests' own writer, which goes through the gate as the route does.
    import asyncio
    import os
    import motor.motor_asyncio
    from core import contact_blocks
    monkeypatch.setenv("COMMS_FEATURES", f"{SWITCH},contact_blocks")
    db = world(isolated_app_database)
    root = from_provider(client)

    async def block():
        mongo = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await contact_blocks.ensure_indexes(mongo[db.name])
            await contact_blocks.record_block(mongo[db.name], barn_id=BARN, blocker_user_id="vet", blocked_user_id="owner")
        finally:
            mongo.close()
    asyncio.run(block())
    assert opened(client, root)["capabilities"]["reply"] is False
    _, response = reply(client, root)
    assert response.status_code == 409 and response.json()["detail"] == HELD, response.text
    assert stored(db) == 0


def test_an_owners_block_committed_after_the_reply_began_holds_it(client, isolated_app_database, monkeypatch):
    # The block commits after the reply's own checks, before its fences. It writes both people's contact gates, which
    # the reply then writes too, so the reply tries again and is held.
    from core import contact_blocks
    monkeypatch.setenv("COMMS_FEATURES", f"{SWITCH},contact_blocks")
    db = world(isolated_app_database)
    root = from_provider(client)
    body = payload(client, OWNER, root, "provider-reply-block-race")
    original, made = replies.attachment_rows, []

    async def interleave(store, *args, **kwargs):
        result = await original(store, *args, **kwargs)
        if not made:
            made.append(True)
            await contact_blocks.record_block(store.db, barn_id=BARN, blocker_user_id="owner", blocked_user_id="vet")
        return result
    monkeypatch.setattr(replies, "attachment_rows", interleave)
    response = client.post(url(root) + "/replies", headers=headers(*OWNER), json=body)
    assert made, "the block was never made"
    assert response.status_code == 409 and response.json()["detail"] == HELD, response.text
    assert stored(db) == 0


def test_the_grant_rows_put_back_are_where_every_provider_grant_is_kept():
    from core import horse_ledger_grants as hlg
    assert provider_replies.GRANTS == {provider_replies.ASSIGNMENTS, hlg.COLLECTION}
    assert provider_replies.GRANTS == {collection for collection, _ in GRANTS.values()}


@pytest.mark.parametrize("grant", sorted(GRANTS))
def test_every_row_of_the_providers_side_the_reply_fences_is_put_back(client, isolated_app_database, monkeypatch, grant):
    # Whatever the provider's side hands the reply to fence (core/provider_replies.standing) is put back as it was.
    monkeypatch.setenv("COMMS_FEATURES", SWITCH)
    db = world(isolated_app_database, grant=grant)
    premium_on_a_plan_row(db)
    root = from_provider(client)
    real, fenced = provider_replies.standing, set()

    async def watched(*args, **kwargs):
        rows, token = await real(*args, **kwargs)
        assert all(isinstance(entry, provider_replies.PutBack) for entry in rows)
        fenced.update((collection, row["_id"]) for collection, row in rows)
        return rows, token
    monkeypatch.setattr(provider_replies, "standing", watched)
    _, response = reply(client, root)
    assert response.status_code == 201, response.text
    assert {collection for collection, _ in fenced} == {GRANTS[grant][0], "horses", provider_replies.PLANS}
    for collection, identity in sorted(fenced, key=str):
        assert replies.SERIAL not in db[collection].find_one({"_id": identity}), collection


def test_every_row_a_guardians_reply_fences_is_put_back_as_it_was(client, isolated_app_database, monkeypatch):
    # For a guardian the reply also fences the teen's age records, their student profile and the guardian's link, and
    # writes the teen's protected-report fence. Each row is put back as the reply's snapshot read it: the teen's account
    # keeps the reply revision it already carried.
    monkeypatch.setenv("COMMS_FEATURES", f"{SWITCH},minor_sender_policy")
    db = guardian_world(isolated_app_database)
    # The revision comes from the teen's own reply in their inbox before a barn recorded them as a minor: a reply fences
    # each person's account and leaves the count on it, and needs everyone in it to read as an adult
    # (core/participant_replies.authority), so the teen reads as one until then.
    db.users.update_one({"id": "teen"}, {"$set": {"minor_status": "adult"}})
    db.student_profiles.update_one({"id": "student-teen"}, {"$set": {"minor_status": "adult"}})
    db.messages.insert_one(member_message("incoming-teen", "teen"))
    earlier = client.post(url("incoming-teen") + "/replies", headers=headers("teen", "rider"),
                          json=payload(client, ("teen", "rider"), "incoming-teen", "teen-reply-before-minor-record"))
    assert earlier.status_code == 201, earlier.text
    carried = db.users.find_one({"id": "teen"})[replies.SERIAL]
    db.users.update_one({"id": "teen"}, {"$set": {"minor_status": "minor_13_to_17"}})
    db.student_profiles.update_one({"id": "student-teen"}, {"$set": {"minor_status": "minor_13_to_17"}})
    root = from_provider(client, to="guardian")
    real, fenced, reports = provider_replies.standing, [], []

    async def watched(*args, **kwargs):
        rows, token = await real(*args, **kwargs)
        fenced.extend(entry for entry in rows if isinstance(entry, provider_replies.PutBack))
        reports.extend(entry for entry in rows if isinstance(entry, provider_replies.ReportFence))
        assert all(isinstance(entry, (provider_replies.PutBack, provider_replies.ReportFence)) for entry in rows)
        return rows, token
    monkeypatch.setattr(provider_replies, "standing", watched)
    _, response = reply(client, root, GUARDIAN, "provider-reply-guardian-put-back")
    assert response.status_code == 201, response.text
    rows = {(collection, row["id"]) for collection, row in fenced}
    assert {("users", "teen"), ("student_profiles", "student-teen"), ("guardian_links", "link-guardian")} <= rows
    assert not {("users", "guardian"), ("guardian_links", "link-other-guardian")} & rows
    for collection, row in fenced:
        if (collection, row["id"]) != ("users", "teen"):
            assert replies.SERIAL not in db[collection].find_one({"_id": row["_id"]}), collection
    assert db.users.find_one({"id": "teen"})[replies.SERIAL] == carried
    assert [row for _, row in reports] and all(row == {"barn_id": BARN, "student_profile_id": "student-teen"}
                                               for _, row in reports)
    assert db.student_guardian_admission_fences.find_one({"_id": {"barn_id": BARN, "student_profile_id": "student-teen"}})


# The rule for which message may be answered, on stored shapes, with no database.
SENT = {"id": "m1", "visibility": "provider", "provider_message": True, "provider_user_id": "vet",
        "from_user_id": "vet", "to_user_id": "owner", "horse_id": "h1", "participant_user_ids": ["owner", "vet"]}


@pytest.mark.parametrize("shape,expected", [
    ({}, "vet"),
    ({"guardian_user_ids": ["mom"]}, None),                       # a guardian was copied: replies aren't opened to minors
    ({"participant_user_ids": ["owner", "vet", "peer"]}, None),   # anyone else on it
    ({"horse_id": None}, None),
    ({"provider_message": None}, None),                           # not the provider's own send
    ({"provider_message": None, "provider_visit_id": "v1", "from_user_id": "owner", "to_user_id": "vet"}, None),
    ({"from_user_id": "owner"}, None),
    ({"to_user_id": "peer", "participant_user_ids": ["peer", "vet"]}, None),   # sent to someone else
], ids=["sent_to_reader", "guardian_copy", "third_person", "no_horse", "not_provider_sent", "visit_question",
        "not_from_provider", "to_someone_else"])
def test_only_a_providers_own_message_to_this_reader_alone_may_be_answered(monkeypatch, shape, expected):
    from core import participant_inbox as inbox
    monkeypatch.setenv("COMMS_FEATURES", SWITCH)
    row = {**SENT, **shape}
    assert provider_replies.provider_of({"id": "owner"}, row, inbox.audience(row)) == expected
    monkeypatch.delenv("COMMS_FEATURES")
    assert provider_replies.provider_of({"id": "owner"}, row, inbox.audience(row)) is None
