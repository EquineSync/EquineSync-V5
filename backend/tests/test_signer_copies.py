"""FF-30-R013 / R002: a signer reads the exact agreement text the copy they
were sent was made from, behind COMMS_FEATURES=signer_document_copies.

Real Mongo; DocuSign HTTP is faked (see test_docusign_sending.py).
"""
import hashlib

import httpx
from fastapi import FastAPI

from core import agreement_texts as texts
from core import guardian_envelopes as fanout
from core.agreement_text_receipts import ENVELOPE_FIELD
from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION as REQUESTS
from test_docusign_sending import AGREEMENT, BARN, ds, minor_setup, on_mongo, request_row, send, user  # noqa: F401

ON = "docusign_send,signer_document_copies"


async def as_person(db, uid, method="get", path="/api/owner-portal/documents"):
    from routes.document_signatures import build_router
    person = await db.users.find_one({"id": uid}, {"_id": 0})
    app = FastAPI()
    app.include_router(build_router(get_current_user=lambda: person, db=db, include_webhook=False), prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        return await client.request(method, path)


def sent_text(rid="req-1"):
    return f"/api/owner-portal/documents/{rid}/sent-text"


def listed_flag(response, rid="req-1"):
    row = next(d for d in response.json()["documents"] if d["id"] == rid)
    return row.get("sent_text_available", "absent")


def test_an_adult_reads_the_exact_text_they_were_sent(on_mongo, ds, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        await db[REQUESTS].insert_one(request_row())
        assert (await send(api)).status_code == 200
        r = await as_person(db, "owner", path=sent_text())
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["text"] == AGREEMENT
        assert body["version"] == 1
        assert body["sha256"] == hashlib.sha256(AGREEMENT.encode("utf-8")).hexdigest()
        assert body["title"] == "Boarding agreement" and body["request_id"] == "req-1" and body["sent_at"]
        assert listed_flag(await as_person(db, "owner")) is True
    on_mongo(scenario)


def test_a_newer_text_never_replaces_the_one_that_was_sent(on_mongo, ds, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        await db[REQUESTS].insert_one(request_row())
        await send(api)
        template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
        await texts.add_version(db, template=template, text="Boarding agreement\n1. Board is due on the 5th.\n",
                                created_by="mgr", expected_latest_version=1)
        body = (await as_person(db, "owner", path=sent_text())).json()
        assert body["version"] == 1 and body["text"] == AGREEMENT
    on_mongo(scenario)


def test_each_guardian_reads_only_their_own_copy_and_the_minor_none(on_mongo, ds, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        await minor_setup(db)
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"subject_user_id": "teen"}})
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})   # dad is not sent a copy
        assert (await send(api)).status_code == 200
        mom = await as_person(db, "mom", path=sent_text())
        assert mom.status_code == 200 and mom.json()["text"] == AGREEMENT
        for uid in ("dad", "teen"):
            r = await as_person(db, uid, path=sent_text())
            assert r.status_code == 404 and r.json()["detail"]["code"] == "not_sent_to_you"
        assert listed_flag(await as_person(db, "mom")) is True
        assert listed_flag(await as_person(db, "dad")) is False
        assert listed_flag(await as_person(db, "teen")) is False
    on_mongo(scenario)


def test_someone_the_agreement_does_not_name_cannot_reach_it(on_mongo, ds, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        await db.users.insert_one(user("stranger"))
        await db[REQUESTS].insert_one(request_row())
        await send(api)
        r = await as_person(db, "stranger", path=sent_text())
        assert r.status_code == 404 and r.json()["detail"] == "Not found"
        r = await as_person(db, "groom", path=sent_text())
        assert r.status_code == 403
        r = await as_person(db, "mgr", path=sent_text())
        assert r.status_code == 403
    on_mongo(scenario)


def test_a_text_that_fails_its_check_or_does_not_match_the_copy_is_not_shown(on_mongo, ds, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        await db[REQUESTS].insert_one(request_row())
        await send(api)
        await db[texts.COLLECTION].update_one({"version": 1}, {"$set": {"text": "Boarding agreement\nAltered.\n"}})
        r = await as_person(db, "owner", path=sent_text())
        assert r.status_code == 409 and r.json()["detail"]["code"] == "agreement_text_integrity_failed"
        assert "Altered" not in r.text
        await db[texts.COLLECTION].update_one({"version": 1}, {"$set": {"text": AGREEMENT}})
        assert (await as_person(db, "owner", path=sent_text())).status_code == 200
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {f"{ENVELOPE_FIELD}.sha256": "0" * 64}})
        r = await as_person(db, "owner", path=sent_text())
        assert r.status_code == 409 and r.json()["detail"]["code"] == "agreement_text_integrity_failed"
    on_mongo(scenario)


def test_a_copy_whose_text_was_not_recorded_says_so_and_is_not_offered(on_mongo, ds, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        await db[REQUESTS].insert_one(request_row())
        await send(api)
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {ENVELOPE_FIELD: {"state": "lookup_failed"}}})
        r = await as_person(db, "owner", path=sent_text())
        assert r.status_code == 409 and r.json()["detail"]["code"] == "no_recorded_text"
        assert listed_flag(await as_person(db, "owner")) is False
    on_mongo(scenario)


def test_an_unsent_request_has_nothing_to_read(on_mongo, ds, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        await db[REQUESTS].insert_one(request_row())
        r = await as_person(db, "owner", path=sent_text())
        assert r.status_code == 404 and r.json()["detail"]["code"] == "not_sent_to_you"
        assert listed_flag(await as_person(db, "owner")) is False
    on_mongo(scenario)


def test_switched_off_nothing_changes(on_mongo, ds, monkeypatch):
    async def scenario(db, api):
        await db[REQUESTS].insert_one(request_row())
        await send(api)                                                   # ds turns docusign_send on
        monkeypatch.setenv("COMMS_FEATURES", "docusign_send")
        r = await as_person(db, "owner", path=sent_text())
        assert r.status_code == 404 and r.json()["detail"] == "Not found"
        assert listed_flag(await as_person(db, "owner")) == "absent"
    on_mongo(scenario)


def test_a_receipt_not_marked_recorded_is_never_trusted_even_if_it_names_a_version(on_mongo, ds, monkeypatch):
    """No sending path writes a version id on a receipt that isn't "recorded" today; a row shaped that way (older
    code, a hand edit) still proves nothing about what was sent, so it is refused, not read."""
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        await db[REQUESTS].insert_one(request_row())
        await send(api)
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {f"{ENVELOPE_FIELD}.state": "provider_template_mismatch"}})
        r = await as_person(db, "owner", path=sent_text())
        assert r.status_code == 409 and r.json()["detail"]["code"] == "no_recorded_text"
        assert listed_flag(await as_person(db, "owner")) is False
    on_mongo(scenario)


def test_a_sandbox_draft_envelope_is_not_a_copy_sent_to_anyone(on_mongo, ds, monkeypatch):
    """The older sandbox route (POST .../sandbox-envelope) leaves an envelope id and a recorded receipt on a draft
    nobody was emailed, built from a DocuSign template: that is not a copy sent to the subject."""
    from core.agreement_text_receipts import RECORDED
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        latest = await texts.latest(db, barn_id=BARN, template_id="tpl-1")
        await db[REQUESTS].insert_one(request_row(
            provider_envelope_id="env-draft", provider_status="created", status="draft", local_status="draft",
            **{ENVELOPE_FIELD: {"state": RECORDED, **texts.reference(latest), "provider_template_id": "ds-template"}}))
        r = await as_person(db, "owner", path=sent_text())
        assert r.status_code == 404 and r.json()["detail"]["code"] == "not_sent_to_you"
        assert listed_flag(await as_person(db, "owner")) is False
    on_mongo(scenario)


def test_a_request_in_another_barn_is_not_reached(on_mongo, ds, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        await db[REQUESTS].insert_one(request_row())
        await send(api)
        await db.users.update_one({"id": "owner"}, {"$set": {"barn_id": "barn-elsewhere"}})   # their barn is another now
        r = await as_person(db, "owner", path=sent_text())
        assert r.status_code == 404 and r.json()["detail"] == "Not found"
    on_mongo(scenario)


def test_two_guardians_each_get_only_their_own_copy(on_mongo, ds, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        await minor_setup(db)
        assert (await send(api)).json()["docusign_send"]["guardian_copies_sent"] == 2
        # Dad's copy record no longer agrees with itself; mom's is untouched.
        await db[REQUESTS].update_one({fanout.PARENT_FIELD: "req-1", "guardian_user_id": "dad"},
                                      {"$set": {f"{ENVELOPE_FIELD}.sha256": "0" * 64}})
        dad = await as_person(db, "dad", path=sent_text())
        assert dad.status_code == 409 and dad.json()["detail"]["code"] == "agreement_text_integrity_failed"
        mom = await as_person(db, "mom", path=sent_text())
        assert mom.status_code == 200 and mom.json()["text"] == AGREEMENT
        assert listed_flag(await as_person(db, "mom")) is True
        assert listed_flag(await as_person(db, "dad")) is False
    on_mongo(scenario)


def test_a_receipt_without_its_hash_is_refused_not_read_unchecked(on_mongo, ds, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        await db[REQUESTS].insert_one(request_row())
        await send(api)
        await db[REQUESTS].update_one({"id": "req-1"}, {"$unset": {f"{ENVELOPE_FIELD}.sha256": ""}})
        r = await as_person(db, "owner", path=sent_text())
        assert r.status_code == 409 and r.json()["detail"]["code"] == "agreement_text_integrity_failed"
        assert listed_flag(await as_person(db, "owner")) is False
    on_mongo(scenario)


def test_an_adopted_envelope_with_unknown_contents_was_sent_but_its_text_is_not_known(on_mongo, ds, monkeypatch):
    """An earlier attempt's envelope adopted after a lost answer can leave the send record without its contents
    (docusign_envelopes.send): the subject was sent it, but what text it carried isn't recorded."""
    from core import docusign_envelopes as envelopes
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        await db[REQUESTS].insert_one(request_row())
        await send(api)
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {f"{envelopes.SEND_FIELD}.sent": {
            "text": None, "pdf_sha256": None, "signers": None, "mode": None}}})
        r = await as_person(db, "owner", path=sent_text())
        assert r.status_code == 409 and r.json()["detail"]["code"] == "no_recorded_text"
        r = await as_person(db, "mom", path=sent_text())
        assert r.status_code == 404
    on_mongo(scenario)


def test_an_adult_student_who_signed_through_their_profile_reads_their_copy(on_mongo, ds, monkeypatch):
    """resolve_signers takes the signer from the student profile when the request names no subject account."""
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        await db.student_profiles.insert_one({"id": "sp-adult", "barn_id": BARN, "user_id": "owner", "minor_status": "adult"})
        await db[REQUESTS].insert_one(request_row(subject_user_id=None, subject_student_profile_id="sp-adult"))
        assert (await send(api)).status_code == 200
        r = await as_person(db, "owner", path=sent_text())
        assert r.status_code == 200, r.text
        assert r.json()["text"] == AGREEMENT
        assert listed_flag(await as_person(db, "owner")) is True
    on_mongo(scenario)


def test_a_version_rewritten_whole_with_its_own_hashes_is_still_not_the_one_sent(on_mongo, ds, monkeypatch):
    """A stored version replaced by another text, with both of its own hashes recomputed so it passes its checks,
    is not what the copy was made from: the hash the copy recorded when sent still decides."""
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        await db[REQUESTS].insert_one(request_row())
        await send(api)
        row = await db[texts.COLLECTION].find_one({"version": 1}, {"_id": 0})
        other = "Boarding agreement\n1. Board is due on the 15th.\n"
        row.update(text=other, sha256=texts.sha256_text(other))
        row["record_sha256"] = texts.record_sha256(row)
        assert texts.intact(row, barn_id=BARN)
        await db[texts.COLLECTION].replace_one({"id": row["id"]}, row)
        r = await as_person(db, "owner", path=sent_text())
        assert r.status_code == 409 and r.json()["detail"]["code"] == "agreement_text_integrity_failed"
        assert "15th" not in r.text
    on_mongo(scenario)


def test_a_send_record_and_receipt_naming_different_versions_are_not_trusted(on_mongo, ds, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        await db[REQUESTS].insert_one(request_row())
        await send(api)
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {f"{ENVELOPE_FIELD}.version_id": "atv_some_other_version"}})
        r = await as_person(db, "owner", path=sent_text())
        assert r.status_code == 409 and r.json()["detail"]["code"] == "agreement_text_integrity_failed"
        assert listed_flag(await as_person(db, "owner")) is False
    on_mongo(scenario)


def test_a_sandbox_mode_copy_says_it_went_to_the_test_inbox(on_mongo, ds, monkeypatch):
    from test_docusign_sending import LIVE_HOSTS
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        await db[REQUESTS].insert_one(request_row())
        await send(api)                                                    # ds: sandbox mode
        assert (await as_person(db, "owner", path=sent_text())).json()["test_mode"] is True
        await db[REQUESTS].insert_one(request_row(rid="req-live"))
        monkeypatch.setenv("COMMS_FEATURES", "docusign_send,signer_document_copies")
        for key, value in {**LIVE_HOSTS, "DOCUSIGN_LIVE_ENVELOPES_ENABLED": "true"}.items():
            monkeypatch.setenv(key, value)
        assert (await send(api, rid="req-live")).status_code == 200
        assert (await as_person(db, "owner", path=sent_text("req-live"))).json()["test_mode"] is False
    on_mongo(scenario)
