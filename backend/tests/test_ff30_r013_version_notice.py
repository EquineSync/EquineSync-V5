"""FF-30-R013 PR A (COMMS_FEATURES=signer_copy_version_notice): a signer reading the copy they were sent is also told
the agreement's current version, and whether it is newer than their copy. Their copy stays the one they sign; nothing
is signed or resent for them. When the current version can't be read, that is said, never that the copy is current.

Real Mongo; DocuSign HTTP is faked, through test_signer_copies' harness."""
import requests

from core import agreement_texts as texts
from core import docusign_envelopes as envelopes
from core import document_signing
from core import guardian_envelopes as fanout
from test_docusign_sending import AGREEMENT, ds, minor_setup, on_mongo, request_row, send  # noqa: F401
from test_signer_copies import ON, REQUESTS, as_person, sent_text

NOTICE = ON + ",signer_copy_version_notice"
NEWER = "Boarding agreement\n1. Board is due on the 5th.\n"


async def newer_version(db):
    template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
    return await texts.add_version(db, template=template, text=NEWER, created_by="mgr", expected_latest_version=1)


def test_a_copy_that_is_still_current_says_so(on_mongo, ds, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", NOTICE)

    async def scenario(db, api):
        await db[REQUESTS].insert_one(request_row())
        assert (await send(api)).status_code == 200
        body = (await as_person(db, "owner", path=sent_text())).json()
        assert body["version"] == 1 and body["current_version"] == 1 and body["newer_version_since_sent"] is False
        assert body["copy_status"] == "sent"
    on_mongo(scenario)


def test_a_newer_version_is_named_and_the_copy_sent_is_still_what_is_shown(on_mongo, ds, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", NOTICE)

    async def scenario(db, api):
        await db[REQUESTS].insert_one(request_row())
        assert (await send(api)).status_code == 200
        assert len(ds.created) == 1
        sent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        created, lookups = list(ds.created), list(ds.lookups)
        # DocuSign's other outward calls, recorded from here on: a void, any sign-in, and any HTTP through requests,
        # which every DocuSign module uses (core/docusign_envelopes, core/document_signing,
        # core/docusign_signed_copies): every verb, every Session and a prepared request alike leave through
        # Session.send. document_signing signs its own JWT first, which this harness's placeholder key can't: that
        # step is recorded as a sign-in, so its HTTP reaches the recorder too.
        voids, sign_ins, http = [], [], []
        monkeypatch.setattr(envelopes, "void_envelope", lambda *a, **k: voids.append(a) or "voided")
        monkeypatch.setattr(envelopes, "access_token", lambda *a, **k: sign_ins.append(a) or "token")
        monkeypatch.setattr(requests.Session, "send",
                            lambda self, prepared, **k: http.append((prepared.method, prepared.url)))
        monkeypatch.setattr(document_signing, "build_docusign_jwt_assertion",
                            lambda *a, **k: sign_ins.append(a) or "assertion")
        await newer_version(db)
        for _ in range(2):   # read, and read again on reopening
            body = (await as_person(db, "owner", path=sent_text())).json()
            assert body["version"] == 1 and body["text"] == AGREEMENT
            assert body["current_version"] == 2 and body["newer_version_since_sent"] is True
        # Nothing was resent, voided or signed for them (the lead, #1701 comment 7667143793): DocuSign was asked
        # nothing, and the request is the one sent, its status, envelope and send record unchanged.
        assert ds.created == created and ds.lookups == lookups and voids == [] and sign_ins == [] and http == []
        assert await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0}) == sent
    on_mongo(scenario)


def test_when_the_current_version_cant_be_read_it_says_so_and_never_that_the_copy_is_current(on_mongo, ds, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", NOTICE)

    async def scenario(db, api):
        await db[REQUESTS].insert_one(request_row())
        await send(api)
        row = await newer_version(db)
        await db[texts.COLLECTION].update_one({"id": row["id"]}, {"$set": {"text": NEWER + "tampered"}})
        r = await as_person(db, "owner", path=sent_text())
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["version"] == 1 and body["text"] == AGREEMENT
        assert body["current_version"] is None and body["newer_version_since_sent"] is None
    on_mongo(scenario)


def test_a_malformed_row_of_another_version_never_fails_the_read(on_mongo, ds, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", NOTICE)

    async def scenario(db, api):
        await db[REQUESTS].insert_one(request_row())
        await send(api)
        template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
        await db[texts.COLLECTION].insert_one({"id": {"x": 1}, "template_id": template["id"], "barn_id": template["barn_id"],
                                               "version": 9, "text": "x", "sha256": "0" * 64})
        r = await as_person(db, "owner", path=sent_text())
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["text"] == AGREEMENT and body["current_version"] is None and body["newer_version_since_sent"] is None
    on_mongo(scenario)


def test_any_failure_reading_the_current_version_leaves_it_unknown(on_mongo, ds, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", NOTICE)

    async def broken(*_args, **_kwargs):
        raise RuntimeError("read failed")

    async def scenario(db, api):
        await db[REQUESTS].insert_one(request_row())
        await send(api)
        monkeypatch.setattr(texts, "latest", broken)
        body = (await as_person(db, "owner", path=sent_text())).json()
        assert body["text"] == AGREEMENT and body["current_version"] is None and body["newer_version_since_sent"] is None
    on_mongo(scenario)


def test_a_later_version_with_the_same_text_is_not_a_change(on_mongo, ds, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", NOTICE)

    async def scenario(db, api):
        await db[REQUESTS].insert_one(request_row())
        await send(api)
        await newer_version(db)
        template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
        await texts.add_version(db, template=template, text=AGREEMENT, created_by="mgr", expected_latest_version=2)
        body = (await as_person(db, "owner", path=sent_text())).json()
        assert body["version"] == 1 and body["current_version"] == 3 and body["newer_version_since_sent"] is False
    on_mongo(scenario)


def test_each_guardian_is_told_the_status_of_their_own_copy_not_the_agreements(on_mongo, ds, monkeypatch):  # noqa: F811
    """Mom signed, so the agreement is completed and dad's copy was voided. Dad never signed: the answer says his own
    copy is voided, so the page never tells him the copy he was sent is the one he signed."""
    monkeypatch.setenv("COMMS_FEATURES", NOTICE)

    async def scenario(db, api):
        await minor_setup(db)
        assert (await send(api)).json()["docusign_send"]["guardian_copies_sent"] == 2
        for uid, status in (("mom", "completed"), ("dad", "voided")):
            await db[REQUESTS].update_one({fanout.PARENT_FIELD: "req-1", "guardian_user_id": uid},
                                          {"$set": {"status": status, "local_status": status}})
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"status": "completed", "local_status": "completed"}})
        await newer_version(db)
        for uid, status in (("mom", "completed"), ("dad", "voided")):
            body = (await as_person(db, uid, path=sent_text())).json()
            assert body["newer_version_since_sent"] is True and body["copy_status"] == status, (uid, body)
    on_mongo(scenario)


def test_switched_off_the_copy_reads_as_before(on_mongo, ds, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        await db[REQUESTS].insert_one(request_row())
        await send(api)
        await newer_version(db)
        body = (await as_person(db, "owner", path=sent_text())).json()
        assert body["version"] == 1 and not {"current_version", "newer_version_since_sent", "copy_status"} & set(body)
    on_mongo(scenario)
