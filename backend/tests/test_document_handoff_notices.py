"""FF-26-R006: each person a provider names on a document handoff is told, in the app and by email
(core/document_handoff_notices.py), behind PROVIDER_FEATURES=document_handoff. Real application, normal JWT, test
DB, with test_provider_document_handoffs' seed; the mailer is a stub that keeps what it was handed."""
import asyncio

import pytest

import mailer
from core import document_handoff_notices as notices
from core.notification_links import link_for
from test_provider_document_handoffs import (  # noqa: F401  (enabled and storage are fixtures)
    MANAGER, OUTSIDER, OWNER, TRAINER, VET, enabled, handoff, headers, received, seed, storage)

TITLE = "New documents from Pdh-Vet"


@pytest.fixture
def sent(monkeypatch):
    out = []

    async def send(**kw):
        out.append(kw)
        return {"status": "sent", "id": f"em-{len(out)}"}

    monkeypatch.setattr(mailer, "send", send)
    return out


def bells(db):
    return {row["user_id"]: row for row in db.notifications.find({"event_type": notices.EVENT_TYPE}, {"_id": 0})}


def stored_notice(db, hid):
    row = db.provider_document_handoffs.find_one({"id": hid}, {"_id": 0, "notice": 1})
    assert row and "notice" in row, row   # the outcome is kept on the handoff
    return row["notice"]


def bell_link(client, uid, role):
    r = client.get("/api/notifications", headers=headers(uid, role))
    assert r.status_code == 200, r.text
    [item] = [i for i in r.json()["items"] if i.get("event_type") == notices.EVENT_TYPE]
    return item["link"], item["link_label"]


def test_each_named_recipient_is_told_in_the_app_and_by_email(client, isolated_app_database, enabled, sent):
    db = seed(isolated_app_database)
    r = handoff(client)
    assert r.status_code == 201, r.text
    hid = r.json()["id"]
    told = bells(db)
    # The two it names, and nobody else: not the trainer it could have named, not the outsider, not the provider.
    assert sorted(told) == sorted([OWNER, MANAGER])
    for uid in (OWNER, MANAGER):
        row = told[uid]
        assert (row["title"], row["summary"]) == (TITLE, "Visit results · Bella")
        assert (row["event_id"], row["subject_horse_ids"], row["category"]) == (hid, ["pdh-horse"], "document_handoff")
        assert row["read_at"] is None
    assert sorted(m["to"] for m in sent) == sorted([OWNER + "@example.invalid", MANAGER + "@example.invalid"])
    for m in sent:
        assert m["subject"] == "EquineSync · " + TITLE
        assert m["text"].startswith("Pdh-Vet sent you documents for Bella (Visit results).")
        assert "Pdh-Vet sent you documents for Bella (Visit results)." in m["html"]
    # The bell opens the page where each of them reads the documents.
    assert bell_link(client, OWNER, "horse_owner") == ("/owner/horses/pdh-horse", "Open Documents")
    assert bell_link(client, MANAGER, "barn_manager") == ("/horses/pdh-horse?tab=care", "Open Documents")
    note = stored_notice(db, hid)
    assert (note["told"], note["in_app"], note["in_app_failed"], note["email"]) == (2, 2, 0, {"sent": 2})
    # The provider's answer is the shape it was: the outcome is kept on the handoff, not sent back.
    assert "notice" not in r.json()
    assert received(client, TRAINER, "trainer") == []


def test_nothing_is_told_while_the_switch_is_off(client, isolated_app_database, monkeypatch, sent):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    db = seed(isolated_app_database)
    assert handoff(client).status_code == 404
    assert bells(db) == {} and sent == []
    # And the notices themselves do nothing while it is off, whoever calls them.
    assert asyncio.run(notices.tell(None, {"id": "pdh-x", "recipient_user_ids": [OWNER]}, {"id": VET})) is None


@pytest.mark.parametrize("answer,kept", [("raise", "failed"), ({"status": "error"}, "error")])
def test_a_failed_email_leaves_the_handoff_and_the_bell(client, isolated_app_database, enabled, monkeypatch, answer,
                                                        kept):
    async def send(**kw):
        if answer == "raise":
            raise RuntimeError("mail service down")
        return answer

    monkeypatch.setattr(mailer, "send", send)
    db = seed(isolated_app_database)
    r = handoff(client)
    assert r.status_code == 201, r.text
    hid = r.json()["id"]
    assert [x["id"] for x in received(client, OWNER, "horse_owner")] == [hid]
    assert sorted(bells(db)) == sorted([OWNER, MANAGER])
    assert stored_notice(db, hid)["email"] == {kept: 2}


def test_a_failed_bell_leaves_the_handoff_and_the_emails(client, isolated_app_database, enabled, monkeypatch, sent):
    async def broken(*a, **kw):
        raise RuntimeError("notifications unavailable")

    monkeypatch.setattr("core.in_app_notices.update_one", broken)
    db = seed(isolated_app_database)
    r = handoff(client)
    assert r.status_code == 201, r.text
    assert [x["id"] for x in received(client, MANAGER, "barn_manager")] == [r.json()["id"]]
    assert len(sent) == 2
    note = stored_notice(db, r.json()["id"])
    assert (note["in_app"], note["in_app_failed"], note["email"]) == (0, 2, {"sent": 2})


def test_the_providers_words_are_the_received_lists_and_escaped_in_the_email(client, isolated_app_database, enabled,
                                                                             sent):
    db = seed(isolated_app_database)
    db.users.update_one({"id": VET}, {"$set": {"full_name": "Dr <i>Vale</i>\nBcc: x@example.invalid"}})
    r = handoff(client, purpose="other", purpose_note="<b>Coggins</b> & form", recipient_user_ids=[OWNER])
    assert r.status_code == 201, r.text
    row = bells(db)[OWNER]
    # As the received list shows it ("Other: <note>"); the bell renders it as text.
    assert row["title"] == "New documents from Dr <i>Vale</i> Bcc: x@example.invalid"
    assert row["summary"] == "Other: <b>Coggins</b> & form · Bella"
    [m] = sent
    assert "\n" not in m["subject"] and m["subject"] == "EquineSync · " + row["title"]
    assert "(Other: <b>Coggins</b> & form)" in m["text"]
    assert "Dr &lt;i&gt;Vale&lt;/i&gt; Bcc: x@example.invalid sent you documents" in m["html"]
    assert "(Other: &lt;b&gt;Coggins&lt;/b&gt; &amp; form)" in m["html"]
    assert "<b>Coggins" not in m["html"] and "<i>Vale" not in m["html"]


def test_no_email_without_an_address_or_with_email_turned_off_and_the_bell_still_goes(
        client, isolated_app_database, enabled, sent):
    db = seed(isolated_app_database)
    db.users.update_one({"id": OWNER}, {"$unset": {"email": ""}})
    db.notification_preferences.insert_one({"user_id": MANAGER, "email_enabled": False, "inbox_enabled": True})
    r = handoff(client)
    assert r.status_code == 201, r.text
    assert sorted(bells(db)) == sorted([OWNER, MANAGER])
    assert sent == []
    assert stored_notice(db, r.json()["id"])["email"] == {"held_no_address": 1, "held_switched_off": 1}


def test_someone_named_whom_the_read_path_refuses_is_not_told(client, isolated_app_database, enabled, sent):
    """The owner removed the manager from the horse (FD-27): the provider may still name them, as messaging does, but
    the read path shows them nothing, so they are not told of it."""
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "pdh-horse"}, {"$set": {"removed_custodian_user_ids": [MANAGER]}})
    r = handoff(client)
    assert r.status_code == 201, r.text
    assert received(client, MANAGER, "barn_manager") == []
    assert sorted(bells(db)) == [OWNER]
    assert [m["to"] for m in sent] == [OWNER + "@example.invalid"]
    assert stored_notice(db, r.json()["id"])["told"] == 1


@pytest.mark.parametrize("role,expected", [
    ("horse_owner", ("/owner/horses/h1", "Open Documents")),
    ("parent", ("/owner/horses/h1", "Open Documents")),
    ("rider", ("/owner/horses/h1", "Open Documents")),
    ("trainer", ("/horses/h1?tab=care", "Open Documents")),
    ("admin", ("/horses/h1?tab=care", "Open Documents")),
    ("barn_owner", ("/horses/h1?tab=care", "Open Documents")),
    ("veterinarian", None),
])
def test_the_bell_opens_the_page_each_reader_reads_handoffs_on(role, expected):
    row = {"event_type": notices.EVENT_TYPE, "subject_horse_ids": ["h1"]}
    assert link_for(row, {"role": role}) == expected
    assert link_for({**row, "subject_horse_ids": []}, {"role": role}) is None


def test_a_create_sent_again_with_its_request_id_tells_nobody_twice(client, isolated_app_database, enabled, sent):
    """The same create with one request id (its answer was lost, say) is answered from the stored handoff: one handoff,
    one bell row and one email per reader, one audit row. The same id on a different handoff is refused, and tells
    nobody; a new id is a new handoff, told again."""
    db = seed(isolated_app_database)
    first = handoff(client, request_id="pdh-request-0001")
    assert first.status_code == 201, first.text
    again = handoff(client, request_id="pdh-request-0001")
    assert again.status_code == 201, again.text
    assert again.json() == first.json()
    assert db.provider_document_handoffs.count_documents({}) == 1
    assert db.notifications.count_documents({"event_type": notices.EVENT_TYPE}) == 2
    assert sorted(m["to"] for m in sent) == sorted([OWNER + "@example.invalid", MANAGER + "@example.invalid"])
    assert db.audit_log.count_documents({"action": "provider.document.handoff_created"}) == 1
    other = handoff(client, request_id="pdh-request-0001", recipient_user_ids=[OWNER])
    assert other.status_code == 409 and other.json()["detail"] == "That request id belongs to a different handoff."
    assert len(sent) == 2 and db.provider_document_handoffs.count_documents({}) == 1
    fresh = handoff(client, request_id="pdh-request-0002")
    assert fresh.status_code == 201 and fresh.json()["id"] != first.json()["id"]
    assert len(sent) == 4 and db.notifications.count_documents({"event_type": notices.EVENT_TYPE}) == 4


def test_a_late_replay_is_answered_with_the_stored_handoff_whatever_has_changed_since(
        client, isolated_app_database, enabled, sent):
    """The first send stored the handoff and told its readers, and its answer was lost; then a recipient's account was
    suspended, so a new handoff naming them is refused. The same send again is still answered from the stored handoff,
    so the provider learns it was saved, and nobody is told again."""
    db = seed(isolated_app_database)
    first = handoff(client, request_id="pdh-request-late")
    assert first.status_code == 201, first.text
    db.users.update_one({"id": MANAGER}, {"$set": {"account_status": "suspended"}})
    assert handoff(client).status_code == 409          # a new handoff naming them is refused now
    again = handoff(client, request_id="pdh-request-late")
    assert again.status_code == 201, again.text
    assert again.json()["id"] == first.json()["id"]
    assert len(sent) == 2 and db.provider_document_handoffs.count_documents({}) == 1


def test_two_sends_of_one_request_meet_at_the_insert_and_only_the_first_tells(
        client, isolated_app_database, enabled, sent, monkeypatch):
    """A second send that looked before the first one stored the handoff finds it at the insert (the key is the row's
    _id), and is answered from it without telling anyone. A duplicate the insert lets out fails this test itself
    (pytest.fail here), not only as an error raised through the client."""
    from pymongo.errors import DuplicateKeyError
    from core import provider_document_handoffs as handoffs
    db = seed(isolated_app_database)
    first = handoff(client, request_id="pdh-request-race")
    assert first.status_code == 201, first.text

    async def looked_too_early(db, key, user):
        looked_too_early.calls += 1
        return None if looked_too_early.calls == 1 else await real(db, key, user)
    looked_too_early.calls, real = 0, handoffs._prior
    monkeypatch.setattr(handoffs, "_prior", looked_too_early)
    try:
        again = handoff(client, request_id="pdh-request-race")
    except DuplicateKeyError as error:
        pytest.fail(f"the second send met the first at the insert and was not answered from it: {error!r}")
    assert again.status_code == 201, again.text
    assert again.json() == first.json() and looked_too_early.calls == 2
    assert db.provider_document_handoffs.count_documents({}) == 1
    assert len(sent) == 2 and db.notifications.count_documents({"event_type": notices.EVENT_TYPE}) == 2


def test_the_bell_names_a_purpose_as_the_received_list_does():
    """notices.PURPOSE_LABEL copies DocumentHandoffsReceived.jsx's PURPOSE_LABEL, so the bell and the screen say the
    same thing; this reads the screen's file and compares the two."""
    import re
    from pathlib import Path
    source = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "components"
              / "DocumentHandoffsReceived.jsx").read_text()
    block = re.search(r"export const PURPOSE_LABEL = \{(.*?)\};", source, re.S)
    assert block, "PURPOSE_LABEL not found in DocumentHandoffsReceived.jsx"
    screen = dict(re.findall(r'(\w+):\s*"([^"]*)"', block.group(1)))
    assert screen == notices.PURPOSE_LABEL
