"""FF-30-R005 PR A (#1701 item 7), dormant behind COMMS_FEATURES=docusign_send:
the send names the stored agreement text version the manager reviewed.

The request list names each DocuSign agreement's newest version (id, number and
hash, never the text). A send that names a version is refused with 409
``agreement_text_version_changed`` unless that version, id and hash, is still
the newest, and nothing is sent. That covers an adult's agreement and a minor's
guardian copies, refused before anything is claimed, and a fresh fixed-term
boarding issue, which reads its text only once the send has claimed the
request, so its refusal leaves a failed attempt that can be sent again. All
three read the text through the route's ``agreement_text()``. A command
that names no version sends the newest, as before (a recorded decision on
#1701). The answer says which version went, which for an earlier envelope that
a retry adopts is the version that envelope was sent with.

Real Mongo and the real routers (see test_ff30_r008_boarding_fixed_term.py and
test_docusign_sending.py); DocuSign's HTTP calls are the recording fakes there.
"""
import json
from datetime import timedelta

import pytest

from core import agreement_text_receipts as receipts
from core import agreement_texts as texts
from test_docusign_sending import AGREEMENT, BARN, ds, minor_setup, on_mongo, pdf_text, send  # noqa: F401
from test_ff30_r008_boarding_fixed_term import (  # noqa: F401 -- the fixture and its helpers
    CONFIRMED_SANDBOX, COUNTERSIGNER, REQUESTS, REVISED_TEXT, SENT_AT, TEMPLATE_TEXT, TERM, create_request,
    ordinary_boarding, response_json, save_text, stored,
)

CHANGED = "agreement_text_version_changed"


def named(version):
    return {"agreement_text_version_id": version["id"], "agreement_text_sha256": version["sha256"]}


def reference(version):
    return {"version_id": version["id"], "version": version["version"], "sha256": version["sha256"]}


def send_now(api, rid, version=None, **command):
    """The adult send the manager's Send now button makes, naming the reviewed version when given."""
    body = {"facility_countersigner_user_id": COUNTERSIGNER["id"], **(named(version) if version else {}), **command}
    return api.post(f"{REQUESTS}/{rid}/docusign-send", json=body)


def refusal(newest):
    return {"code": CHANGED, "current_version": newest,
            "message": f"The stored text of this agreement is now version {newest}, not the version you reviewed. "
                       f"Review version {newest}, then send it."}


async def listed_row(api, rid):
    return next(row for row in response_json(await api.get(REQUESTS))["requests"] if row["id"] == rid)


# ------------------------------------------------------------------ the send

def test_a_send_naming_the_newest_version_sends_it_and_the_answer_says_which(ordinary_boarding, ds):
    async def scenario(db, api, template_id, version, _provider, _store):
        rid = await create_request(api, template_id)
        out = response_json(await send_now(api, rid, version))
        [body] = ds.created
        assert "The owner supplies a labeled halter." in " ".join(pdf_text(body).split())
        row = await stored(db, rid)
        assert row[receipts.ENVELOPE_FIELD]["version_id"] == version["id"]
        assert row[receipts.ENVELOPE_FIELD]["sha256"] == version["sha256"]
        assert out["docusign_send"]["text_version"] == reference(version)
        assert out["docusign_send"]["adopted_earlier_envelope"] is False
        assert TEMPLATE_TEXT not in json.dumps(out)

    ordinary_boarding(scenario)


def test_a_version_that_is_no_longer_the_newest_is_refused_and_nothing_is_sent(ordinary_boarding, ds):
    async def scenario(db, api, template_id, version, _provider, _store):
        rid = await create_request(api, template_id)
        newer = await save_text(api, template_id, REVISED_TEXT, 1)
        refused = response_json(await send_now(api, rid, version), 409)
        assert refused["detail"] == refusal(2)
        assert REVISED_TEXT not in json.dumps(refused)
        assert ds.created == [] and ds.lookups == []
        row = await stored(db, rid)
        assert "docusign_send" not in row and row["provider_envelope_id"] is None and row["local_status"] == "draft"
        assert await db.audit_log.count_documents({"action": "document_request.docusign_sent"}) == 0

        # Reviewing version 2 and naming it sends version 2's words.
        out = response_json(await send_now(api, rid, newer))
        [body] = ds.created
        words = " ".join(pdf_text(body).split())
        assert "labeled lead rope" in words and "labeled halter" not in words
        assert out["docusign_send"]["text_version"] == reference(newer)

    ordinary_boarding(scenario)


@pytest.mark.parametrize("half", ["other-hash", "other-id"])
def test_the_named_version_must_match_the_newest_by_both_id_and_hash(ordinary_boarding, ds, half):
    async def scenario(db, api, template_id, version, _provider, _store):
        rid = await create_request(api, template_id)
        command = named(version)
        if half == "other-hash":
            command["agreement_text_sha256"] = "0" * 64
        else:
            command["agreement_text_version_id"] = "another-version"
        refused = response_json(await send_now(api, rid, **command), 409)
        assert refused["detail"] == refusal(1)
        assert ds.created == []

    ordinary_boarding(scenario)


@pytest.mark.parametrize("terms", [False, True])
@pytest.mark.parametrize("named_only", ["agreement_text_version_id", "agreement_text_sha256"])
def test_half_a_version_reference_is_refused_before_anything_is_claimed(ordinary_boarding, ds, named_only, terms):
    async def scenario(db, api, template_id, version, _provider, _store):
        rid = await create_request(api, template_id, TERM if terms else None)
        command = {named_only: named(version)[named_only], **(CONFIRMED_SANDBOX if terms else {})}
        refused = response_json(await send_now(api, rid, **command), 422)
        assert refused["detail"] == {"code": "agreement_text_reference_incomplete",
                                     "message": "Name both the agreement text version and its hash, or neither."}
        assert ds.created == [] and ds.lookups == []
        assert "docusign_send" not in await stored(db, rid)

    ordinary_boarding(scenario, terms=terms)


def test_a_version_stored_after_the_check_is_not_the_one_sent(ordinary_boarding, ds, monkeypatch):
    """The row the check passes is the row rendered and sent: a version stored in between waits for the next send."""
    from routes import docusign_sending
    real = docusign_sending.envelopes.resolve_signers

    async def store_one_meanwhile(db, **kwargs):
        template = await db.document_templates.find_one({"id": kwargs["doc"]["template_id"]}, {"_id": 0})
        await texts.add_version(db, template=template, text=REVISED_TEXT, created_by="someone-else",
                                expected_latest_version=1)
        return await real(db, **kwargs)

    async def scenario(db, api, template_id, version, _provider, _store):
        rid = await create_request(api, template_id)
        monkeypatch.setattr(docusign_sending.envelopes, "resolve_signers", store_one_meanwhile)
        out = response_json(await send_now(api, rid, version))
        [body] = ds.created
        words = " ".join(pdf_text(body).split())
        assert "labeled halter" in words and "labeled lead rope" not in words
        assert (await stored(db, rid))[receipts.ENVELOPE_FIELD]["version_id"] == version["id"]
        assert out["docusign_send"]["text_version"] == reference(version)
        assert (await texts.latest(db, barn_id=(await stored(db, rid))["barn_id"], template_id=template_id))["version"] == 2

    ordinary_boarding(scenario)


def test_an_overlong_version_reference_is_refused_before_anything_is_read(ordinary_boarding, ds):
    async def scenario(db, api, template_id, version, _provider, _store):
        rid = await create_request(api, template_id)
        for field, size in (("agreement_text_version_id", 81), ("agreement_text_sha256", 65)):
            command = {**named(version), field: "a" * size}
            assert (await send_now(api, rid, **command)).status_code == 422
        assert ds.created == []
        # At the limits the fields are read and compared, not refused as too long.
        refused = response_json(await send_now(api, rid, agreement_text_version_id="a" * 80,
                                               agreement_text_sha256="a" * 64), 409)
        assert refused["detail"]["code"] == CHANGED

    ordinary_boarding(scenario)


def test_a_command_that_names_no_version_sends_the_newest_as_before(ordinary_boarding, ds):
    async def scenario(db, api, template_id, _version, _provider, _store):
        rid = await create_request(api, template_id)
        newer = await save_text(api, template_id, REVISED_TEXT, 1)
        out = response_json(await send_now(api, rid))
        assert len(ds.created) == 1
        assert out["docusign_send"]["text_version"] == reference(newer)

    ordinary_boarding(scenario)


def test_a_minors_guardian_copies_are_not_sent_from_an_older_version(on_mongo, ds):
    async def scenario(db, api):
        await minor_setup(db)
        first = await texts.latest(db, barn_id=BARN, template_id="tpl-1")
        template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
        await texts.add_version(db, template=template, text=AGREEMENT + "3. Helmets in the arena.\n",
                                created_by="mgr", expected_latest_version=1)
        second = await texts.latest(db, barn_id=BARN, template_id="tpl-1")
        r = await send(api, **named(first))
        assert r.status_code == 409 and r.json()["detail"] == refusal(2)
        assert ds.created == []
        assert await db.document_requests.count_documents({"guardian_envelope_of": "req-1"}) == 0
        r = await send(api, **named(second))
        assert r.status_code == 200, r.text
        assert len(ds.created) == 2 and all("Helmets in the arena." in pdf_text(body) for body in ds.created)

    on_mongo(scenario)


def test_a_fresh_fixed_term_issue_is_not_sent_from_an_older_version(ordinary_boarding, ds):
    async def scenario(db, api, template_id, version, _provider, _store):
        rid = await create_request(api, template_id, TERM)
        newer = await save_text(api, template_id, REVISED_TEXT, 1)
        refused = response_json(await send_now(api, rid, version, **CONFIRMED_SANDBOX), 409)
        assert refused["detail"] == refusal(2)
        assert ds.created == []
        row = await stored(db, rid)
        assert row["provider_envelope_id"] is None and row["local_status"] == "draft"
        # A fixed-term issue reads its text only after the send has claimed the request (so an earlier envelope can
        # still be found and kept): the refusal leaves a failed attempt, nothing sent, which can be sent again.
        assert row["docusign_send"]["state"] == "failed" and row["docusign_send"]["attempts"] == 1
        assert not row["docusign_send"].get("uncertain")          # nothing went to DocuSign, so nothing to look up

        out = response_json(await send_now(api, rid, newer, **CONFIRMED_SANDBOX))
        [body] = ds.created
        words = " ".join(pdf_text(body).split())
        assert "labeled lead rope" in words and TERM["effective_through"] in words
        assert out["docusign_send"]["text_version"] == reference(newer)

    ordinary_boarding(scenario, terms=True)


def test_an_adopted_earlier_envelope_reports_the_version_it_was_sent_with(ordinary_boarding, ds):
    async def scenario(db, api, template_id, version, _provider, _store):
        rid = await create_request(api, template_id)
        ds.create_result = RuntimeError("DocuSign accepted it, then the answer was lost")
        assert (await send_now(api, rid, version)).status_code == 502
        [attempt] = (await stored(db, rid))["docusign_send"]["uncertain"]
        await db.document_requests.update_one({"id": rid}, {"$set": {
            "docusign_send.claimed_at": (SENT_AT - timedelta(minutes=11)).isoformat()}})
        newer = await save_text(api, template_id, REVISED_TEXT, 1)
        ds.create_result = None
        ds.existing = [{"envelope_id": "earlier-envelope", "attempt_id": attempt["attempt_id"], "status": "sent",
                        "created": SENT_AT.isoformat()}]
        # Version 2 is the newest and is named, so the send goes ahead; DocuSign already holds version 1's envelope,
        # which is kept (never a second one), and the answer says it is version 1.
        out = response_json(await send_now(api, rid, newer))
        assert len(ds.created) == 1
        assert out["docusign_send"]["adopted_earlier_envelope"] is True
        assert out["docusign_send"]["text_version"] == reference(version)

    ordinary_boarding(scenario)


def test_an_adopted_envelope_whose_text_is_not_on_record_is_said_to_be_unknown(ordinary_boarding, ds):
    async def scenario(db, api, template_id, version, _provider, _store):
        rid = await create_request(api, template_id)
        ds.create_result = RuntimeError("lost")
        await send_now(api, rid, version)
        await db.document_requests.update_one({"id": rid}, {"$set": {
            "docusign_send.claimed_at": (SENT_AT - timedelta(minutes=11)).isoformat()}})
        ds.create_result = None
        # An envelope carrying this request but no attempt on record: what it was sent with is not known here.
        ds.existing = [{"envelope_id": "unknown-envelope", "attempt_id": "not-on-record", "status": "sent",
                        "created": SENT_AT.isoformat()}]
        out = response_json(await send_now(api, rid, version))
        assert out["docusign_send"]["adopted_earlier_envelope"] is True
        assert out["docusign_send"]["text_version"] is None

    ordinary_boarding(scenario)


# ------------------------------------------------------------------ the list

def test_the_list_names_each_agreements_newest_version_and_never_its_text(ordinary_boarding, ds, monkeypatch):
    async def scenario(db, api, template_id, version, _provider, _store):
        rid = await create_request(api, template_id)
        row = await listed_row(api, rid)
        assert row["agreement_text"] == reference(version)
        newer = await save_text(api, template_id, REVISED_TEXT, 1)
        assert (await listed_row(api, rid))["agreement_text"] == reference(newer)
        everything = json.dumps(response_json(await api.get(REQUESTS)))
        assert TEMPLATE_TEXT not in everything and REVISED_TEXT not in everything

        # A text that fails its check is never named; the list still loads, and the send says why.
        await db[texts.COLLECTION].update_one({"id": newer["id"]}, {"$set": {"text": REVISED_TEXT + "tampered"}})
        assert "agreement_text" not in await listed_row(api, rid)

        # Switched off, the list reads no text versions at all.
        await db[texts.COLLECTION].delete_many({})
        monkeypatch.setenv("COMMS_FEATURES", "signature_webhook_gate")
        await save_text(api, template_id, TEMPLATE_TEXT, 0)
        assert "agreement_text" not in await listed_row(api, rid)

    ordinary_boarding(scenario)


def test_the_list_names_no_version_for_a_template_with_no_stored_text_or_another_kind_of_request(ordinary_boarding, ds):
    async def scenario(db, api, template_id, _version, _provider, _store):
        rid = await create_request(api, template_id)
        await db[texts.COLLECTION].delete_many({})
        assert "agreement_text" not in await listed_row(api, rid)
        await save_text(api, template_id, TEMPLATE_TEXT, 0)
        # An in-app acknowledgement on the same template is never sent through DocuSign, so it names no version.
        await db.document_requests.update_one({"id": rid}, {"$set": {"workflow_kind": "in_house_acknowledgement"}})
        assert "agreement_text" not in await listed_row(api, rid)

    ordinary_boarding(scenario)
