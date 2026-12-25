"""FF-36-R001: an estimate shared for planning and left unanswered expires 30 days after it was shared. The family
member who sent it is told once in the app and by email, and may send it again; no money moves and no invoice changes.
The fixtures are test_event_estimate_review's: the real app on a real database. Only the mailer is a stand-in."""
import asyncio
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from core import event_estimate_reviews as reviews, in_app_notices, training_events as te
from test_event_estimate_review import (  # noqa: F401
    STUDENT, accept, accepted_personal_review, add_adult, nominate, nomination_path, planning_records, post_with_retry,
    response_body, show, two_guardians,
)
from test_training_event_costs import ITEMS, db, event, h, ok, on, set_items  # noqa: F401

KEYS = {"estimate_version", "state", "lines", "total_cents", "shared_at", "responded_at"}
NOTICE = "event_estimate.expired"
ONLY_EXPIRED = "The estimate for Ada at Show expired after 30 days with no answer."
WORDS = ONLY_EXPIRED + " You can send it again."


@pytest.fixture(autouse=True)
def mail(monkeypatch):
    """What the mailer was given. It answers "sent" unless a test sets another status or a ``during`` step."""
    import mailer
    box = SimpleNamespace(sent=[], status="sent", during=None)

    async def send(**given):
        box.sent.append(given)
        if box.during:
            await box.during()
        return {"status": box.status}
    monkeypatch.setattr(mailer, "send", send)
    box.to = lambda: [given["to"] for given in box.sent]
    return box


def run(db, call):
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await call(client[db.name])
        finally:
            client.close()
    return asyncio.run(go())


def sweep(db):
    return run(db, reviews.expire_unanswered)


def counted(db):
    """What a pass counted, or the failure that stopped it."""
    try:
        return sweep(db)
    except RuntimeError as stopped:
        return str(stopped)


def current_id(db):
    row, = db.event_estimate_designations.find({})
    return row["current"]


def age(db, by, share_id=None):
    """The share was made ``by`` ago: time passing, nothing else."""
    sid = share_id or current_id(db)
    shared = datetime.now(timezone.utc) - by
    db.event_estimate_shares.update_one({"_id": sid}, {"$set": {"shared_at": shared.isoformat()}})
    return sid, (shared + timedelta(days=30)).isoformat()


def review(client, path):
    return ok(client.get(path, headers=h("sam_tc")))


def choices(client, show):
    return ok(client.get(nomination_path(show, "r_adult") + "/choices", headers=h("ada_tc")))


def claims(db):
    return {row["_id"]: row for row in db.event_estimate_expiry_emails.find({})}


def notices(db):
    return list(db.notifications.find({"event_type": NOTICE}))


def each_reader(db, mail):
    """Everyone told of an expiry, by account: how many notices they have and how many emails they were sent."""
    told, emailed = [n["user_id"] for n in notices(db)], [to.split("@")[0] for to in mail.to()]
    return {uid: (told.count(uid), emailed.count(uid)) for uid in {*told, *emailed}}


@pytest.fixture
def two_senders(client, show, db, monkeypatch):
    """Robin and Pat, two of Tia's guardians, each named Lee as the payer, and 30 days passed. The share's id."""
    two_guardians(client, show, db, monkeypatch)
    add_adult(db, monkeypatch, "pat_tc", "parent", "Pat")
    ok(client.post(STUDENT + "/guardian-links", headers=h(), json={"guardian_user_id": "pat_tc", "is_primary": False}))
    ok(client.post(STUDENT + "/guardian-consents", headers=h(), json={
        "guardian_user_id": "pat_tc", "workflow": "event_signup",
        "scope_reference": f"training_event:{show['id']}", "policy_version": "event-signup-v1"}))
    _, version = accept(client, db, nominate(client, db, show, "r_teen", "robin_tc", "Lee"), "guardian_tc", "Tia")
    path = nomination_path(show, "r_teen")
    lee, = ok(client.get(path + "/choices", headers=h("pat_tc"), params={"q": "Lee"}))["items"]
    named = ok(client.post(path, headers=h("pat_tc"), json={"choice_id": lee["choice_id"], "request_id": "pat-names-lee"}))
    assert (named["status"], named["version"]) == ("active", version)
    return age(db, timedelta(days=31))[0]


ONE_EACH = {"robin_tc": (1, 1), "pat_tc": (1, 1)}


def test_an_estimate_left_unanswered_expires_30_days_after_it_was_shared(client, show, db, accepted_personal_review):
    row, path, version = accepted_personal_review
    shared = review(client, path)["current"]
    age(db, timedelta(days=30) - timedelta(minutes=1))
    view = review(client, path)
    assert view["current"]["estimate_version"] == shared["estimate_version"] and set(view["current"]) == KEYS
    assert "estimate_expired_at" not in choices(client, show)

    sid, due = age(db, timedelta(days=30, minutes=1))
    view = review(client, path)
    assert (view["current"], len(view["history"]), view.get("can_send_again")) == (None, 1, True)
    expired = view["history"][0]
    assert set(expired) == KEYS | {"expired_at"}, "older screens read the same keys and the same three states"
    assert (expired["estimate_version"], expired["state"], expired["responded_at"], expired["expired_at"]) == (
        sid, "shared", None, due)
    assert choices(client, show)["estimate_expired_at"] == due
    assert db.event_estimate_shares.find_one({"_id": sid}).get("expired_at") is None, "worked out at the read"

    stored = planning_records(db)
    late = client.post(path, headers=h("sam_tc"), json=response_body(version, shared, "reviewed_for_planning", "late-after-expiry"))
    assert (late.status_code, late.json().get("detail")) == (409, "This estimate expired. The family can send it again.")
    assert planning_records(db) == stored
    assert notices(db) == []


def test_the_sweep_records_it_once_and_tells_the_family_member_who_sent_it_once(
        client, show, db, accepted_personal_review):
    _, path, _ = accepted_personal_review
    sid, due = age(db, timedelta(days=31))
    assert sweep(db) == {"expired": 1}
    share = db.event_estimate_shares.find_one({"_id": sid})
    assert (share["expired_at"], share["expiry_notices_owed"], share["state"], share["responded_at"]) == (
        due, [], "shared", None)
    found = list(notices(db))
    assert len(found) == 1, found
    notice = found[0]
    assert (notice["_id"], notice["user_id"], notice["barn_id"]) == (f"event-estimate-expired-{sid}-ada_tc", "ada_tc", "barn_tc")
    assert (notice["title"], notice["summary"], notice["link"]) == (
        "Estimate Expired", "The estimate for Ada at Show expired after 30 days with no answer. You can send it again.",
        "/estimate-reviews")
    assert notice["occurred_at"] == due
    assert sweep(db) == {} and len(notices(db)) == 1
    assert review(client, path)["history"][-1]["expired_at"] == due
    # The payer sees it expired but is not told.
    assert db.notifications.count_documents({"user_id": "sam_tc", "event_type": NOTICE}) == 0


def test_a_notice_that_was_not_written_is_written_by_the_next_pass(
        client, show, db, monkeypatch, mail, accepted_personal_review):
    sid, _ = age(db, timedelta(days=31))
    written = in_app_notices.update_one

    async def down(*args, **kwargs):
        raise RuntimeError("notice store unavailable")
    monkeypatch.setattr(in_app_notices, "update_one", down)
    assert sweep(db) == {"expired": 1, "notice_pending": 1}
    found = list(db.event_estimate_shares.find_one({"_id": sid})["expiry_notices_owed"])
    assert len(found) == 1, found
    owed = found[0]
    assert owed["user_id"] == "ada_tc" and notices(db) == [] and mail.sent == []
    monkeypatch.setattr(in_app_notices, "update_one", written)
    assert sweep(db) == {}
    assert db.event_estimate_shares.find_one({"_id": sid})["expiry_notices_owed"] == []
    assert [n["user_id"] for n in notices(db)] == ["ada_tc"] and mail.to() == ["ada_tc@example.test"]


def test_the_email_says_what_the_notice_says_and_goes_once_to_the_sender_never_the_payer(
        client, show, db, mail, monkeypatch, accepted_personal_review):
    monkeypatch.setenv("APP_BASE_URL", "https://app.example.test/")
    sid, _ = age(db, timedelta(days=31))
    assert sweep(db) == {"expired": 1}
    assert mail.to() == ["ada_tc@example.test"], "one email, to the sender"
    given = mail.sent[0]
    link = "https://app.example.test/estimate-reviews"
    notice, = notices(db)
    assert notice["summary"] == WORDS
    assert (given["subject"], given["text"]) == (
        "EquineSync · Estimate Expired", f"{WORDS}\n\nOpen Estimate Reviews: {link}\n\n— EquineSync")
    assert WORDS in given["html"] and f'href="{link}"' in given["html"] and given["preserve_ambiguity"] is True
    for told in (given["text"], given["html"]):
        assert "$" not in told and "Sam" not in told and "sam_tc" not in told, "no amount and nothing about the payer"
    row, = claims(db).values()
    assert (row["_id"], row["outcome"], row["attempts"]) == (f"event-estimate-expired-{sid}-ada_tc", "sent", 1)
    assert sweep(db) == {} and len(mail.sent) == 1


def test_a_sender_whose_home_barn_is_another_reads_which_barn_in_the_notice_and_the_email(client, show, db, mail, monkeypatch):
    add_adult(db, monkeypatch, "sam_tc", "barn_owner", "Sam")
    db.barns.insert_one({"id": "second_tc", "name": "Second Barn", "status": "active"})
    db.account_memberships.insert_many([{
        "id": f"ada-{barn}", "user_id": "ada_tc", "account_type": "facility", "account_id": barn, "barn_id": barn,
        "role": "rider", "membership_status": "active", "role_status": "active"} for barn in ("barn_tc", "second_tc")])
    accept(client, db, nominate(client, db, show, "r_adult", "ada_tc", "Sam", email="sam_tc@example.test"), "sam_tc", "Ada")
    age(db, timedelta(days=31))
    db.users.update_one({"id": "ada_tc"}, {"$set": {"barn_id": "second_tc"}})  # a member of both; this is now home
    assert sweep(db) == {"expired": 1}
    notice, = notices(db)
    assert notice["summary"] != WORDS and "The estimate for Ada at Show expired" in notice["summary"]
    assert mail.sent[0]["text"].split("\n")[0] == notice["summary"] and notice["title"] in mail.sent[0]["subject"]


# ---------------- Who is told, and whether they can send it again ----------------

def _link_ended(client, show, db):
    db.guardian_links.update_one({"guardian_user_id": "pat_tc"}, {"$set": {"status": "revoked"}})


def _consent_ended(client, show, db):
    db.guardian_workflow_consents.update_one({"guardian_user_id": "pat_tc"}, {"$set": {"status": "revoked"}})


def _account_ended(client, show, db):
    db.users.update_one({"id": "pat_tc"}, {"$set": {"status": "disabled"}})


@pytest.mark.parametrize("change", [_link_ended, _consent_ended, _account_ended], ids=["link", "consent", "account"])
@pytest.mark.parametrize("when", ["before_the_expiry", "before_the_retry"])
def test_a_sender_whose_own_place_ended_is_not_told_and_the_other_reads_only_that_it_expired(
        client, show, db, mail, two_senders, change, when):
    """An assignment waits for review when any nomination behind it ends, and nobody can send its estimate again then.
    Robin still acts for the rider, so is told it expired. Pat no longer does."""
    path, only_expired = nomination_path(show, "r_teen"), ONLY_EXPIRED.replace("Ada", "Tia")
    before = 0
    if when == "before_the_retry":
        mail.status = "error"
        assert sweep(db) == {"expired": 1, "notice_pending": 1}
        assert {n["summary"] for n in notices(db)} == {only_expired + " You can send it again."}, "true when it was written"
        mail.status, before = "sent", len(mail.sent)
        assert before == 2
    change(client, show, db)
    robin = ok(client.get(path + "/choices", headers=h("robin_tc")))
    assert (robin["status"], robin.get("estimate_expired_at")) == ("unavailable", None), "Robin can't send it again either"
    assert sweep(db) == ({} if before else {"expired": 1})
    told = [(given["to"].split("@")[0], given["text"].split("\n")[0], "send it again" in given["html"]) for given in mail.sent[before:]]
    assert told == [("robin_tc", only_expired, False)]
    if not before:
        assert [(n["user_id"], n["summary"]) for n in notices(db)] == [("robin_tc", only_expired)]
    assert db.event_estimate_shares.find_one({"_id": two_senders})["expiry_notices_owed"] == []


def _notices_stop(db):
    """Tia's notices no longer go to Pat, whose link and consent stay as they were."""
    from core.safeguarding import REPORT_OPEN, REPORTS_COLLECTION
    db[REPORTS_COLLECTION].insert_one({"id": "about-pat", "student_profile_id": STUDENT.rsplit("/", 1)[-1], "status": REPORT_OPEN,
                                       "guardian_notice_exception": True, "about_user_id": "pat_tc"})


@pytest.mark.parametrize("when", ["before_the_expiry", "before_the_retry"])
def test_a_sender_the_riders_notices_do_not_go_to_is_not_told_and_the_other_is_told_as_ever(
        client, show, db, mail, two_senders, when):
    words, before = WORDS.replace("Ada", "Tia"), 0
    if when == "before_the_retry":
        mail.status = "error"
        assert sweep(db) == {"expired": 1, "notice_pending": 1}
        mail.status, before = "sent", len(mail.sent)
        assert before == 2, "both emails were refused, so both are owed"
    _notices_stop(db)
    assert sweep(db) == ({} if before else {"expired": 1})
    assert [(given["to"].split("@")[0], given["text"].split("\n")[0]) for given in mail.sent[before:]] == [("robin_tc", words)]
    if not before:
        assert [(n["user_id"], n["summary"]) for n in notices(db)] == [("robin_tc", words)]
    assert db.event_estimate_shares.find_one({"_id": two_senders})["expiry_notices_owed"] == []


def test_a_notice_stays_owed_while_who_the_riders_notices_go_to_cannot_be_read(client, show, db, mail, monkeypatch, two_senders):
    from core import safeguarding
    reads = safeguarding.guardian_notice_exceptions

    async def down(*args, **kwargs):
        raise RuntimeError("who gets the notices could not be read")
    monkeypatch.setattr(safeguarding, "guardian_notice_exceptions", down)
    assert sweep(db) == {"expired": 1, "notice_pending": 1} and (mail.sent, notices(db)) == ([], [])
    monkeypatch.setattr(safeguarding, "guardian_notice_exceptions", reads)
    assert sweep(db) == {} and each_reader(db, mail) == ONE_EACH


def _withdrawn(client, show, db, path, version):
    ok(client.post(nomination_path(show, "r_adult") + "/withdraw", headers=h("ada_tc"),
                   json={"version": version, "request_id": "ada-withdraws"}))


def _declined_by_the_payer(client, show, db, path, version):
    ok(client.post(path.removesuffix("/review") + "/end", headers=h("sam_tc"), json={"version": version, "request_id": "sam-ends"}))


def _sent_again(client, show, db, path, version):
    ok(client.post(nomination_path(show, "r_adult") + "/send-again", headers=h("ada_tc"),
                   json={"version": version, "request_id": "ada-sends-again"}))


def _lines_removed(client, show, db, path, version):
    ok(set_items(client, show, rid="no-lines-left", items=[]))


@pytest.mark.parametrize("change,told", [(_withdrawn, [ONLY_EXPIRED]), (_declined_by_the_payer, [ONLY_EXPIRED]),
                                         (_lines_removed, [ONLY_EXPIRED]), (_sent_again, [])],
                         ids=["withdrawn", "ended", "lines_removed", "sent_again"])
def test_a_refused_email_sent_later_says_only_what_is_still_true(
        client, show, db, mail, accepted_personal_review, change, told):
    """The notice said they could send it again, and then they couldn't: the email that follows doesn't repeat it. Once a
    new estimate took its place there is nothing to say about the old one."""
    _, path, version = accepted_personal_review
    sid, _ = age(db, timedelta(days=31))
    mail.status = "error"
    assert sweep(db) == {"expired": 1, "notice_pending": 1} and [n["summary"] for n in notices(db)] == [WORDS]
    refused = len(mail.sent)
    change(client, show, db, path, version)
    mail.status = "sent"
    assert sweep(db) == {}
    assert [given["text"].split("\n")[0] for given in mail.sent[refused:]] == told
    assert db.event_estimate_shares.find_one({"_id": sid})["expiry_notices_owed"] == [], "nothing is left owed"


def test_lines_removed_while_estimate_review_was_off_leave_nothing_to_send_again(
        client, show, db, mail, monkeypatch, accepted_personal_review):
    """Only an estimate shared while it is on replaces the last one, so this one is still the assignment's current."""
    sid, _ = age(db, timedelta(days=31))
    monkeypatch.delenv("FINANCE_FEATURES")
    ok(set_items(client, show, rid="no-lines-left", items=[]))
    monkeypatch.setenv("FINANCE_FEATURES", "estimate_review")
    assert current_id(db) == sid and "estimate_expired_at" not in choices(client, show)
    assert sweep(db) == {"expired": 1}
    assert ([n["summary"] for n in notices(db)], [given["text"].split("\n")[0] for given in mail.sent]) == ([ONLY_EXPIRED], [ONLY_EXPIRED])


def test_a_notice_stays_owed_while_who_may_send_it_again_cannot_be_read(
        client, show, db, mail, monkeypatch, accepted_personal_review):
    sid, _ = age(db, timedelta(days=31))
    reads = reviews.may_send_again

    async def down(*args, **kwargs):
        raise RuntimeError("the assignment could not be read")
    monkeypatch.setattr(reviews, "may_send_again", down)
    assert sweep(db) == {"expired": 1, "notice_pending": 1} and (mail.sent, notices(db)) == ([], [])
    monkeypatch.setattr(reviews, "may_send_again", reads)
    assert sweep(db) == {} and each_reader(db, mail) == {"ada_tc": (1, 1)}


def test_the_payer_is_told_the_family_can_send_it_again_only_while_it_can(client, show, db, accepted_personal_review):
    _, path, version = accepted_personal_review
    assert "can_send_again" not in review(client, path), "still open"
    sid, due = age(db, timedelta(days=31))
    assert sweep(db) == {"expired": 1} and review(client, path)["can_send_again"] is True
    ok(set_items(client, show, rid="no-lines-left", items=[]))
    view = review(client, path)
    assert (view["current"], view["history"][-1]["expired_at"], view.get("can_send_again")) == (None, due, None)
    refused = client.post(nomination_path(show, "r_adult") + "/send-again", headers=h("ada_tc"),
                          json={"version": version, "request_id": "nothing-to-send"})
    assert refused.status_code == 409


# ---------------- The sweep itself ----------------

def test_one_estimate_that_cannot_be_read_never_stops_the_others(client, show, db, mail, monkeypatch, accepted_personal_review):
    """The first due estimate can't be written: it is counted, logged and retried, and the next one is still settled."""
    sid, _ = age(db, timedelta(days=31))
    first = {**db.event_estimate_shares.find_one({"_id": sid}), "_id": "share-first", "estimate_version": "share-first",
             "designation": "another", "shared_at": (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()}
    db.event_estimate_shares.insert_one(first)  # superseded on an assignment that has moved on
    from motor.motor_asyncio import AsyncIOMotorCollection
    works = AsyncIOMotorCollection.update_one

    async def fails(self, query, *args, **kwargs):
        if query.get("_id") == "share-first":
            raise RuntimeError("this share could not be written")
        return await works(self, query, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", fails)
    assert counted(db) == {"error": 1, "expired": 1}
    assert each_reader(db, mail) == {"ada_tc": (1, 1)}
    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", works)
    assert sweep(db) == {} and "expiry_not_current_at" in db.event_estimate_shares.find_one({"_id": "share-first"})


def test_one_estimate_whose_owed_notices_cannot_be_read_never_stops_the_others(
        client, show, db, mail, monkeypatch, accepted_personal_review):
    sid, _ = age(db, timedelta(days=31))
    db.event_estimate_shares.insert_one({
        **db.event_estimate_shares.find_one({"_id": sid}), "_id": "share-first", "estimate_version": "share-first",
        "designation": "another", "expired_at": "2026-11-01T00:00:00+00:00", "expiry_notices_owed": [{"user_id": "robin_tc"}]})
    from motor.motor_asyncio import AsyncIOMotorCollection
    works = AsyncIOMotorCollection.find_one

    async def fails(self, query=None, *args, **kwargs):
        if (query or {}).get("_id") == "share-first":
            raise RuntimeError("this share could not be read")
        return await works(self, query, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "find_one", fails)
    assert counted(db) == {"notice_pending": 1, "expired": 1}
    assert each_reader(db, mail) == {"ada_tc": (1, 1)}


def test_an_expiry_is_written_with_the_event_as_every_change_to_an_estimate_is(client, show, db, accepted_personal_review):
    """Both write the event, so a new estimate and the old one's expiry never land side by side."""
    age(db, timedelta(days=31))
    before = db[te.EVENTS].find_one({"id": show["id"]}).get("estimate_review_revision", 0)
    assert sweep(db) == {"expired": 1}
    assert db[te.EVENTS].find_one({"id": show["id"]})["estimate_review_revision"] == before + 1


def test_a_pass_reads_only_the_estimates_that_are_due(client, show, db, accepted_personal_review):
    sid, due = age(db, timedelta(days=31))
    share = db.event_estimate_shares.find_one({"_id": sid})
    old = [{**share, "_id": f"old-{n}", "estimate_version": f"old-{n}", "designation": f"party-{n}",
            **({"expired_at": due} if n % 2 else {"expiry_not_current_at": due})} for n in range(60)]
    db.event_estimate_shares.insert_many(old)
    db.event_estimate_shares.drop_indexes()  # tests clear rows, not indexes: only what this code builds may serve the read
    run(db, reviews.indexes)
    found = db.event_estimate_shares.find(reviews.due(datetime.now(timezone.utc))).sort("shared_at", 1).explain()
    assert (found["executionStats"]["nReturned"], found["executionStats"]["totalDocsExamined"]) == (1, 1)


def test_a_sender_with_email_off_gets_the_notice_only(client, show, db, mail, accepted_personal_review):
    db.notification_preferences.insert_one({"user_id": "ada_tc", "email_enabled": False})
    sid, _ = age(db, timedelta(days=31))
    assert sweep(db) == {"expired": 1}
    assert mail.sent == [] and [n["user_id"] for n in notices(db)] == ["ada_tc"]
    assert db.event_estimate_shares.find_one({"_id": sid})["expiry_notices_owed"] == [], "nothing is left owed"


def test_a_sender_who_saved_other_email_settings_is_still_emailed(client, show, db, mail, accepted_personal_review):
    # The settings page lists task events only, so its rules can't be what decides this email.
    db.notification_preferences.insert_one({"user_id": "ada_tc", "email_enabled": True, "email_rules": {"task.skipped": ["vet"]}})
    age(db, timedelta(days=31))
    assert sweep(db) == {"expired": 1} and mail.to() == ["ada_tc@example.test"]


def test_a_sender_whose_account_ended_before_the_email_is_not_emailed(
        client, show, db, mail, monkeypatch, accepted_personal_review):
    sid, _ = age(db, timedelta(days=31))
    mail.status = "error"
    assert sweep(db) == {"expired": 1, "notice_pending": 1} and len(mail.sent) == 1
    db.users.update_one({"id": "ada_tc"}, {"$set": {"status": "disabled"}})
    mail.status = "sent"
    assert sweep(db) == {} and len(mail.sent) == 1
    assert db.event_estimate_shares.find_one({"_id": sid})["expiry_notices_owed"] == []


def test_a_second_pass_leaves_each_sender_with_one_notice_and_one_email(db, mail, two_senders):
    owed = []

    async def keep():  # what the share owes while its first email is being sent
        if len(mail.sent) == 1:
            owed.extend(db.event_estimate_shares.find_one({"_id": two_senders})["expiry_notices_owed"])
    mail.during = keep
    first = sweep(db)
    assert each_reader(db, mail) == ONE_EACH, "each sender once, and never the payer"
    again = sweep(db)
    assert each_reader(db, mail) == ONE_EACH
    # The writes that take the entries off were lost, so the next pass finds both still owed.
    db.event_estimate_shares.update_one({"_id": two_senders}, {"$set": {"expiry_notices_owed": owed}})
    after_loss = sweep(db)
    assert each_reader(db, mail) == ONE_EACH
    assert {entry["user_id"] for entry in owed} == set(ONE_EACH)
    assert (first, again, after_loss) == ({"expired": 1}, {}, {})
    assert db.event_estimate_shares.find_one({"_id": two_senders})["expiry_notices_owed"] == []


def test_two_passes_at_once_leave_each_sender_with_one_notice_and_one_email(db, mail, two_senders):
    second = []

    async def another_pass():  # a whole second pass while the first pass's first email is being sent
        if len(mail.sent) == 1:
            client_ = AsyncIOMotorClient(os.environ["MONGO_URL"])
            second.append(await reviews.expire_unanswered(client_[db.name]))
            client_.close()
    mail.during = another_pass
    first = sweep(db)
    assert each_reader(db, mail) == ONE_EACH, "each sender once, and never the payer"
    # The second pass emailed the other sender, and left the one being emailed to the first pass.
    assert (first, second) == ({"expired": 1}, [{"notice_pending": 1}])
    assert db.event_estimate_shares.find_one({"_id": two_senders})["expiry_notices_owed"] == []


def test_a_refused_email_is_tried_again_up_to_five_times_and_then_left(client, show, db, mail, accepted_personal_review):
    sid, _ = age(db, timedelta(days=31))
    mail.status = "error"
    assert sweep(db) == {"expired": 1, "notice_pending": 1}
    for _ in range(4):
        assert sweep(db) == {"notice_pending": 1}
    assert len(mail.sent) == 5
    assert sweep(db) == {} and sweep(db) == {} and len(mail.sent) == 5, "left alone, and no longer owed"
    assert db.event_estimate_shares.find_one({"_id": sid})["expiry_notices_owed"] == [] and len(notices(db)) == 1


def test_a_refused_email_that_the_next_pass_sends_is_sent_once(client, show, db, mail, accepted_personal_review):
    age(db, timedelta(days=31))
    mail.status = "error"
    assert sweep(db) == {"expired": 1, "notice_pending": 1}
    mail.status = "sent"
    assert sweep(db) == {} and sweep(db) == {} and len(mail.sent) == 2
    row, = claims(db).values()
    assert (row["outcome"], row["attempts"]) == ("sent", 2)


def test_an_email_that_may_have_gone_out_is_never_sent_again(client, show, db, mail, accepted_personal_review):
    sid, _ = age(db, timedelta(days=31))
    mail.status = "unknown"
    assert sweep(db) == {"expired": 1}
    mail.status = "sent"
    assert sweep(db) == {} and len(mail.sent) == 1
    assert db.event_estimate_shares.find_one({"_id": sid})["expiry_notices_owed"] == []


@pytest.mark.parametrize("claimed_ago,answer,left", [(timedelta(hours=1, minutes=1), {}, 0),
                                                     (timedelta(minutes=10), {"notice_pending": 1}, 1)], ids=["died", "sending"])
def test_a_pass_that_claimed_the_email_and_recorded_nothing_is_never_followed_by_another_email(
        client, show, db, mail, accepted_personal_review, claimed_ago, answer, left):
    sid, _ = age(db, timedelta(days=31))

    async def dies():
        raise asyncio.CancelledError()  # the server stopped while the email was being sent
    mail.during = dies
    with pytest.raises(asyncio.CancelledError):
        sweep(db)
    mail.during = None
    row, = claims(db).values()
    assert row["outcome"] is None and len(mail.sent) == 1
    db.event_estimate_expiry_emails.update_one(
        {"_id": row["_id"]}, {"$set": {"claimed_at": (datetime.now(timezone.utc) - claimed_ago).isoformat()}})
    assert sweep(db) == answer and len(mail.sent) == 1
    assert len(db.event_estimate_shares.find_one({"_id": sid})["expiry_notices_owed"]) == left and len(notices(db)) == 1


def test_a_failure_before_the_email_is_handed_over_is_tried_again(
        client, show, db, mail, monkeypatch, accepted_personal_review):
    from core import minor_communication
    age(db, timedelta(days=31))
    works = minor_communication.resolve_delivery_recipients

    async def down(*args, **kwargs):
        raise RuntimeError("the delivery rules could not be read")
    monkeypatch.setattr(minor_communication, "resolve_delivery_recipients", down)
    assert sweep(db) == {"expired": 1, "notice_pending": 1} and mail.sent == []
    monkeypatch.setattr(minor_communication, "resolve_delivery_recipients", works)
    assert sweep(db) == {} and mail.to() == ["ada_tc@example.test"]


def test_an_answer_that_lands_before_the_sweep_writes_is_kept(client, show, db, monkeypatch, accepted_personal_review):
    row, path, version = accepted_personal_review
    shared = review(client, path)["current"]
    ok(client.post(path, headers=h("sam_tc"), json=response_body(version, shared, "declined", "answer-first")))
    sid = current_id(db)
    # The sweep read the estimate as due before the answer landed: only its compare-and-set stands in the way.
    monkeypatch.setattr(reviews, "expired_at", lambda share, now=None, **_: "2026-01-01T00:00:00+00:00")
    outcome = run(db, lambda d: reviews._expire(d, row["id"], sid, datetime.now(timezone.utc)))
    assert outcome == "conflict"
    share = db.event_estimate_shares.find_one({"_id": sid})
    assert (share["state"], "expired_at" in share, "expiry_notices_owed" in share) == ("declined", False, False)
    assert notices(db) == []


def test_an_expiry_that_lands_before_the_answer_writes_keeps_the_answer_out(
        client, show, db, monkeypatch, accepted_personal_review):
    _, path, version = accepted_personal_review
    shared = review(client, path)["current"]
    sid, due = age(db, timedelta(days=31))
    assert sweep(db) == {"expired": 1}
    stored = planning_records(db)
    # The answer read the estimate before the expiry landed: only its compare-and-set stands in the way.
    worked_out = reviews.expired_at
    monkeypatch.setattr(reviews, "expired_at", lambda share, now=None, **_: None)
    late = client.post(path, headers=h("sam_tc"), json=response_body(version, shared, "declined", "late-answer"))
    assert late.status_code == 409
    assert planning_records(db) == stored
    monkeypatch.setattr(reviews, "expired_at", worked_out)
    late = client.post(path, headers=h("sam_tc"), json=response_body(version, shared, "declined", "late-answer"))
    assert (late.status_code, late.json().get("detail")) == (409, "This estimate expired. The family can send it again.")
    share = db.event_estimate_shares.find_one({"_id": sid})
    assert (share["state"], share["responded_at"], share["expired_at"]) == ("shared", None, due)


def test_the_family_member_who_sent_it_sends_it_again_as_a_new_estimate_with_its_own_30_days(
        client, show, db, accepted_personal_review):
    row, path, version = accepted_personal_review
    first = review(client, path)["current"]
    sid, due = age(db, timedelta(days=31))
    nominated = choices(client, show)
    assert nominated["estimate_expired_at"] == due
    again = nomination_path(show, "r_adult") + "/send-again"
    sent = post_with_retry(client, db, again, "ada_tc", {"request_id": "send-again-1", "version": nominated["version"]})
    assert sent == {"id": row["id"], "version": version, "status": "active"}

    view = review(client, path)
    fresh = view["current"]
    assert fresh["estimate_version"] != sid and set(fresh) == KEYS
    assert (fresh["state"], fresh["responded_at"], fresh["lines"], fresh["total_cents"]) == (
        "shared", None, first["lines"], first["total_cents"])
    assert datetime.fromisoformat(fresh["shared_at"]) > datetime.now(timezone.utc) - timedelta(minutes=5)
    assert [(s["estimate_version"], s.get("expired_at")) for s in view["history"]] == [(sid, due)]
    old = db.event_estimate_shares.find_one({"_id": sid})
    assert (old["expired_at"], "expiry_notices_owed" in old) == (due, False), "sending it again tells nobody"
    assert "estimate_expired_at" not in choices(client, show)

    stored = planning_records(db)
    twice = client.post(again, headers=h("ada_tc"), json={"request_id": "send-again-2", "version": nominated["version"]})
    assert twice.status_code == 409 and planning_records(db) == stored
    answered = ok(client.post(path, headers=h("sam_tc"), json=response_body(version, fresh, "reviewed_for_planning", "fresh-answer")))
    assert answered["state"] == "reviewed_for_planning"
    assert sweep(db) == {} and notices(db) == []


@pytest.mark.parametrize("actor", ["sam_tc", "other_tc", "trainer_tc"])
def test_only_a_family_member_whose_nomination_named_the_payer_may_send_it_again(
        client, show, db, actor, accepted_personal_review):
    _, _, version = accepted_personal_review
    age(db, timedelta(days=31))
    stored = planning_records(db)
    refused = client.post(nomination_path(show, "r_adult") + "/send-again", headers=h(actor),
                          json={"request_id": "not-mine", "version": version})
    assert refused.status_code in {403, 404, 409}
    assert planning_records(db) == stored


def test_a_guardian_who_did_not_send_it_is_neither_told_nor_able_to_send_it_again(client, show, db, monkeypatch, mail):
    # Robin named Lee; Lee, a guardian too, is the payer and never nominated anyone.
    two_guardians(client, show, db, monkeypatch)
    row = nominate(client, db, show, "r_teen", "robin_tc", "Lee")
    _, version = accept(client, db, row, "guardian_tc", "Tia")
    sid, due = age(db, timedelta(days=31))
    party = nomination_path(show, "r_teen")
    lee = ok(client.get(party + "/choices", headers=h("guardian_tc")))
    assert lee["status"] == "active" and "estimate_expired_at" not in lee
    stored = planning_records(db)
    refused = client.post(party + "/send-again", headers=h("guardian_tc"), json={"request_id": "lee-send-again", "version": version})
    assert refused.status_code == 404 and planning_records(db) == stored
    assert ok(client.get(party + "/choices", headers=h("robin_tc")))["estimate_expired_at"] == due
    assert sweep(db) == {"expired": 1}
    assert [n["user_id"] for n in notices(db)] == ["robin_tc"] and mail.to() == ["robin_tc@example.test"]
    sent = ok(client.post(party + "/send-again", headers=h("robin_tc"), json={"request_id": "robin-send-again", "version": version}))
    assert sent["status"] == "active" and current_id(db) != sid


def test_an_estimate_superseded_before_it_expired_is_never_expired_or_announced(
        client, show, db, accepted_personal_review):
    _, path, _ = accepted_personal_review
    first = review(client, path)["current"]
    # A cost edit shares the changed estimate at once: the first one is superseded, still unanswered.
    raised = [{**ITEMS[0], "amount_cents": ITEMS[0]["amount_cents"] + 5000}, *ITEMS[1:]]
    ok(set_items(client, show, rid="raise-before-expiry", items=raised))
    second = review(client, path)["current"]
    assert second["estimate_version"] != first["estimate_version"]
    age(db, timedelta(days=31), share_id=first["estimate_version"])
    found = [s for s in review(client, path)["history"] if s["estimate_version"] == first["estimate_version"]]
    assert len(found) == 1, found
    earlier = found[0]
    assert set(earlier) == KEYS and (earlier["state"], earlier["responded_at"]) == ("shared", None), "superseded, never expired"
    assert sweep(db) == {}
    stored = db.event_estimate_shares.find_one({"_id": first["estimate_version"]})
    assert "expired_at" not in stored and "expiry_notices_owed" not in stored
    assert "expiry_not_current_at" in stored, "passed over once, never read again"
    assert sweep(db) == {} and notices(db) == [] and "estimate_expired_at" not in choices(client, show)
    assert review(client, path)["current"] == second


def test_an_adult_who_named_themselves_payer_sees_it_expired_and_is_not_told(client, show, db, mail):
    row = nominate(client, db, show, "r_adult", "ada_tc", "Ada")
    path, version = accept(client, db, row, "ada_tc", "Ada")
    sid, due = age(db, timedelta(days=31))
    assert sweep(db) == {"expired": 1}
    assert db.event_estimate_shares.find_one({"_id": sid})["expiry_notices_owed"] == [] and notices(db) == [] and mail.sent == []
    assert ok(client.get(path, headers=h("ada_tc")))["history"][-1]["expired_at"] == due
    assert choices(client, show)["estimate_expired_at"] == due, "and may send it again"


def test_an_assignment_ended_before_the_expiry_is_written_is_not_expired(client, show, db, accepted_personal_review):
    row, path, version = accepted_personal_review
    sid, _ = age(db, timedelta(days=31))
    ended = post_with_retry(client, db, path.removesuffix("/review") + "/end", "sam_tc",
                            {"version": version, "request_id": "end-before-expiry"})
    assert ended["status"] == "ended"
    # The sweep read the assignment as active; by its write it had ended.
    assert run(db, lambda d: reviews._expire(d, row["id"], sid, datetime.now(timezone.utc))) == "conflict"
    assert sweep(db) == {}
    assert "expired_at" not in db.event_estimate_shares.find_one({"_id": sid}) and notices(db) == []


def test_with_estimate_review_off_nothing_expires_and_the_first_pass_after_records_the_wait(
        client, show, db, monkeypatch, accepted_personal_review):
    _, _, version = accepted_personal_review
    sid, due = age(db, timedelta(days=45))
    monkeypatch.delenv("FINANCE_FEATURES")
    assert sweep(db) == {}
    assert client.post(nomination_path(show, "r_adult") + "/send-again", headers=h("ada_tc"),
                       json={"request_id": "while-off", "version": version}).status_code == 404
    assert "expired_at" not in db.event_estimate_shares.find_one({"_id": sid}) and notices(db) == []
    monkeypatch.setenv("FINANCE_FEATURES", "estimate_review")
    assert sweep(db) == {"expired": 1}
    assert db.event_estimate_shares.find_one({"_id": sid})["expired_at"] == due
    assert [n["user_id"] for n in notices(db)] == ["ada_tc"]


def test_the_sweep_builds_the_indexes_it_reads(client, show, db, accepted_personal_review):
    for collection, name in (("event_estimate_designations", "current_1"), ("event_estimate_shares", "state_1_responded_at_1_expired_at_1_expiry_not_current_at_1_shared_at_1"),
                             ("event_estimate_shares", "expiry_notices_owed.user_id_1")):
        db[collection].drop_index(name)
    sweep(db)
    assert ("current", 1) in [tuple(i["key"].items())[0] for i in db.event_estimate_designations.list_indexes()]
    shares = {i["name"]: i for i in db.event_estimate_shares.list_indexes()}
    assert "state_1_responded_at_1_expired_at_1_expiry_not_current_at_1_shared_at_1" in shares and shares["expiry_notices_owed.user_id_1"].get("sparse") is True
