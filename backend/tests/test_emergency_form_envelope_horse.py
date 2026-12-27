"""#1588 follow-ups: the emergency veterinary care authorization's envelope names its horse, and a form whose horse binding
is no longer current is never issued anew.

The request names its horse (``authorization_horse_id``) and the ownership period it was made in (``owner_period``,
core/emergency_vet_form). DocuSign Send prints one line, ``Horse: <name>``, after the agreement's own text, read from the
horse's current name (never its id), and records the name with what the send sent. A form that names no horse, whose
horse isn't a current horse of the barn (merged away, archived, deceased or inactive), or whose horse's ownership
period has moved on since it was requested, is refused before anything is claimed or posted, and staff are told to make
a new request; a horse with no name that would print is refused too, until staff give it one. An earlier attempt that may already have made
an envelope is still looked up and recorded, as with a template that isn't approved (FF-30-R001 PR A). A minor's
copies print the horse their request names (their own rows carry no horse). Nothing changes for any other form.

Real Mongo through the real send route; DocuSign's HTTP calls are faked as test_docusign_sending.py fakes them.
"""
from datetime import datetime, timedelta, timezone

import pytest

from core import docusign_envelopes as envelopes
from core import emergency_vet_form as vet_form
from core import guardian_envelopes as fanout
from test_docusign_sending import (AGREEMENT, BARN, ds, minor_setup, on_mongo, pdf_text,  # noqa: F401
                                   request_row, send)

EMERGENCY = "emergency_vet_authorization"
HORSE_ID = "horse-id-7f3a9c"
STAMP = {"ownership_transfer_last_id": "tr-1", "ownership_transfer_last_at": "2026-11-01T00:00:00+00:00"}
PERIOD = ["tr-1", "2026-11-01T00:00:00+00:00"]
TITLE = "Emergency veterinary care authorization"

NAMES_NO_HORSE = {"code": "authorization_form_names_no_horse",
                  "message": "This form names no horse. Make a new request for the horse and its current owner."}
HORSE_GONE = {"code": "authorization_horse_not_found",
              "message": "This form's horse isn't a current horse at this barn. Make a new request."}
OUTDATED = {"code": "authorization_form_outdated",
            "message": "The horse's ownership record has changed since this form was requested. Make a new request "
                       "for its current owner."}
NO_NAME = {"code": "authorization_horse_has_no_name",
           "message": "This horse has no name on record. Add its name, then send the form."}


def emergency_row(rid="req-1", **extra):
    return request_row(rid, document_type=EMERGENCY, display_name=TITLE,
                       **{vet_form.HORSE_FIELD: HORSE_ID, vet_form.PERIOD_FIELD: list(PERIOD), **extra})


async def seed_horse(db, **over):
    await db.horses.insert_one({"id": HORSE_ID, "barn_id": BARN, "name": "Comet", "owner_id": "owner", **STAMP, **over})


# What makes a form's binding stale after it was made, and what Send then says.
async def _names_no_horse(db):
    await db.document_requests.update_many({"id": "req-1"}, {"$unset": {vet_form.HORSE_FIELD: "",
                                                                         vet_form.PERIOD_FIELD: ""}})


async def _horse_archived(db):
    await db.horses.update_one({"id": HORSE_ID}, {"$set": {"archived_at": "2026-12-10T00:00:00+00:00"}})


async def _horse_deceased(db):
    await db.horses.update_one({"id": HORSE_ID}, {"$set": {"life_status": "deceased"}})


async def _horse_status_archived(db):
    await db.horses.update_one({"id": HORSE_ID}, {"$set": {"status": "archived"}})


async def _horse_inactive(db):
    await db.horses.update_one({"id": HORSE_ID}, {"$set": {"status": "inactive"}})


def _renamed(name):
    async def rename(db):
        await db.horses.update_one({"id": HORSE_ID}, {"$set": {"name": name}})
    return rename


async def _horse_merged(db):
    await db.horses.update_one({"id": HORSE_ID}, {"$set": {"lifecycle_state": "merged",
                                                           "merged_into_horse_id": "horse-kept"}})


async def _horse_elsewhere(db):
    await db.horses.update_one({"id": HORSE_ID}, {"$set": {"barn_id": "barn-elsewhere"}})


async def _owners_changed(db):
    await db.horses.update_one({"id": HORSE_ID}, {"$set": {"ownership_transfer_last_id": "tr-2",
                                                           "ownership_transfer_last_at": "2026-12-15T00:00:00+00:00",
                                                           "owner_id": "dad"}})


STALE = {"names_no_horse": (_names_no_horse, NAMES_NO_HORSE), "horse_archived": (_horse_archived, HORSE_GONE),
         "horse_deceased": (_horse_deceased, HORSE_GONE), "horse_status_archived": (_horse_status_archived, HORSE_GONE),
         "horse_inactive": (_horse_inactive, HORSE_GONE),
         "horse_merged": (_horse_merged, HORSE_GONE), "horse_elsewhere": (_horse_elsewhere, HORSE_GONE),
         "owners_changed": (_owners_changed, OUTDATED),
         # The lead's review of #2195, point 1: a name that prints as nothing.
         "name_empty": (_renamed(""), NO_NAME), "name_spaces": (_renamed("   "), NO_NAME),
         "name_zero_width": (_renamed("\u200b"), NO_NAME)}
RECOVERED = ["names_no_horse", "horse_archived", "horse_deceased", "owners_changed", "name_zero_width"]


# ------------------------------------------------------------------------------------------------ the printed line

REF = {"version": 1, "sha256": "a" * 64}
SIGNERS = [{"role": "subject", "name": "Owner", "routing_order": 1},
           {"role": "facility_countersigner", "name": "Mia Manager", "routing_order": 2}]


def _printed(pdf: bytes) -> str:
    import pymupdf
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        return "".join(page.get_text() for page in doc)


def test_the_horses_name_prints_on_its_own_line_after_the_agreement_text():
    printed = _printed(envelopes.render_pdf(title=TITLE, text=AGREEMENT, reference=REF, signers=SIGNERS,
                                            horse_name="Comet"))
    lines = [line.strip() for line in printed.splitlines()]
    assert "Horse: Comet" in lines
    # The agreement's own text is printed as stored, and the horse's line follows it, before the signature blocks.
    assert "1. Board is due on the 1st." in lines and "2. Turnout as posted." in lines
    assert printed.index("Turnout as posted.") < printed.index("Horse: Comet") < printed.index("/es_sig_1/")


def test_without_a_horse_no_horse_line_prints():
    printed = _printed(envelopes.render_pdf(title=TITLE, text=AGREEMENT, reference=REF, signers=SIGNERS))
    assert "Horse:" not in printed
    assert _printed(envelopes.render_pdf(title=TITLE, text=AGREEMENT, reference=REF, signers=SIGNERS,
                                         horse_name=None)) == printed


@pytest.mark.parametrize("name", ["Comet /es_sig_1/", "Comet /ES_DATE_2/", "Comet /es\u00ad_sig_1/"])
def test_a_horse_name_carrying_the_signing_marker_is_refused(name):
    with pytest.raises(envelopes.SendRefused) as refused:
        envelopes.render_pdf(title=TITLE, text=AGREEMENT, reference=REF, signers=SIGNERS, horse_name=name)
    assert refused.value.code == "reserved_marker_in_text"
    assert "the horse's name" in refused.value.message


def test_a_horse_name_that_cant_print_is_refused_and_named():
    with pytest.raises(envelopes.SendRefused) as refused:
        envelopes.render_pdf(title=TITLE, text=AGREEMENT, reference=REF, signers=SIGNERS, horse_name="Com\x07et")
    assert refused.value.code == "unprintable_character"
    assert refused.value.message.startswith("The horse's name has a character that can't be printed: U+0007.")


# --------------------------------------------------------------------------------------- a current form is sent

def test_a_current_forms_envelope_names_its_horse_by_its_current_name_never_its_id(on_mongo, ds):
    async def scenario(db, api):
        await seed_horse(db)
        await db.horses.update_one({"id": HORSE_ID}, {"$set": {"name": "Comet Star"}})   # renamed since the request
        await db.document_requests.insert_one(emergency_row())
        r = await send(api)
        assert r.status_code == 200, r.text
        [body] = ds.created
        printed = pdf_text(body)
        assert "Horse: Comet Star" in [line.strip() for line in printed.splitlines()]
        assert HORSE_ID not in printed and HORSE_ID not in str(body["recipients"]) and HORSE_ID not in body["emailSubject"]
        assert "Board is due on the 1st." in printed                       # the agreement's own text, unchanged
        row = await db.document_requests.find_one({"id": "req-1"}, {"_id": 0})
        assert row["provider_envelope_id"] == "env-1"
        assert row["docusign_send"]["sent"]["horse_name"] == "Comet Star"
        # The horse binding stays as the request made it.
        assert row[vet_form.HORSE_FIELD] == HORSE_ID and row[vet_form.PERIOD_FIELD] == PERIOD
    on_mongo(scenario)


def test_another_form_is_sent_as_before_with_no_horse_line(on_mongo, ds):
    async def scenario(db, api):
        # A stray horse field on another form (none is written: core/emergency_vet_form.bind) changes nothing.
        await seed_horse(db, archived_at="2026-12-10T00:00:00+00:00")
        await db.document_requests.insert_many([
            request_row("req-1"),
            request_row("req-2", document_type="general_liability_waiver", display_name="Liability waiver",
                        **{vet_form.HORSE_FIELD: HORSE_ID, vet_form.PERIOD_FIELD: ["tr-0", None]})])
        for rid in ("req-1", "req-2"):
            r = await send(api, rid)
            assert r.status_code == 200, r.text
        assert len(ds.created) == 2
        for body in ds.created:
            assert "Horse:" not in pdf_text(body) and HORSE_ID not in pdf_text(body)
        for row in await db.document_requests.find({}, {"_id": 0}).to_list(None):
            assert row["provider_envelope_id"] and "horse_name" not in row["docusign_send"]["sent"]
    on_mongo(scenario)


# ------------------------------------------------------------------------- a stale form is never issued anew

@pytest.mark.parametrize("case", sorted(STALE))
def test_a_stale_form_is_refused_before_anything_is_claimed_or_posted(on_mongo, ds, case):
    make_stale_binding, expected = STALE[case]

    async def scenario(db, api):
        await seed_horse(db)
        await db.document_requests.insert_one(emergency_row())
        await make_stale_binding(db)
        before = await db.document_requests.find_one({"id": "req-1"}, {"_id": 0})
        r = await send(api)
        assert r.status_code == 409, r.text
        assert r.json()["detail"] == expected
        assert ds.created == [] and ds.lookups == []                       # DocuSign was never asked
        # Nothing claimed or written: no attempt, no claim.
        assert await db.document_requests.find_one({"id": "req-1"}, {"_id": 0}) == before
        assert "docusign_send" not in before
    on_mongo(scenario)


# ---------------------------------------------------------- what an earlier attempt already sent is still recorded

async def unconfirmed_send(db, api, ds):  # noqa: F811
    """A send made while the binding was current, whose outcome DocuSign never confirmed; its claim since gone stale
    (as test_docusign_sending.make_stale, for the request or a guardian's copy)."""
    ds.create_result = RuntimeError("timeout after DocuSign accepted it")
    r = await send(api)
    assert r.status_code in (409, 502), r.text
    ds.create_result = None
    then = (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat()
    await db.document_requests.update_many({"docusign_send.uncertain.0": {"$exists": True}},
                                           {"$set": {"docusign_send.claimed_at": then}})


@pytest.mark.parametrize("case", RECOVERED)
def test_a_stale_forms_earlier_envelope_is_still_found_and_recorded(on_mongo, ds, case):
    """The stale refusal doesn't stop a recovery. A control for taking the refusal away: an ordinary retry adopts the
    earlier envelope too, so this passes without it (the lead's review of #2195, point 3). What it catches is a refusal
    that ignores the earlier attempt and refuses outright."""
    make_stale_binding, _expected = STALE[case]

    async def scenario(db, api):
        await seed_horse(db)
        await db.document_requests.insert_one(emergency_row())
        await unconfirmed_send(db, api, ds)
        [earlier] = (await db.document_requests.find_one({"id": "req-1"}))["docusign_send"]["uncertain"]
        assert earlier["contents"]["horse_name"] == "Comet"
        await make_stale_binding(db)
        ds.existing = [{"envelope_id": "env-earlier", "status": "sent", "attempt_id": earlier["attempt_id"],
                        "created": "2026-12-01T09:00:00Z"}]
        r = await send(api)
        assert r.status_code == 200, r.text
        assert len(ds.created) == 1 and ds.lookups == ["req-1"]          # looked, and created nothing new
        row = await db.document_requests.find_one({"id": "req-1"}, {"_id": 0})
        assert row["provider_envelope_id"] == "env-earlier" and row["docusign_send"]["adopted_earlier_envelope"] is True
        # Recorded with what the earlier attempt sent, its horse's name included.
        assert row["docusign_send"]["sent"] == earlier["contents"]
        assert row["docusign_send"]["uncertain"] == []
    on_mongo(scenario)


@pytest.mark.parametrize("case", RECOVERED)
def test_a_stale_form_whose_earlier_attempt_finds_nothing_is_refused_and_creates_nothing(on_mongo, ds, case):
    make_stale_binding, expected = STALE[case]

    async def scenario(db, api):
        await seed_horse(db)
        await db.document_requests.insert_one(emergency_row())
        await unconfirmed_send(db, api, ds)
        await make_stale_binding(db)
        before = await db.document_requests.find_one({"id": "req-1"}, {"_id": 0})
        r = await send(api)
        assert r.status_code == 409, r.text
        assert r.json()["detail"] == expected
        assert len(ds.created) == 1 and ds.lookups == ["req-1"]
        # As it was: the earlier attempt stays on record for a later lookup, and this one left nothing behind.
        assert await db.document_requests.find_one({"id": "req-1"}, {"_id": 0}) == before
    on_mongo(scenario)


# ------------------------------------------------------------------------------------------------ a minor's copies

async def minor_emergency(db):
    await minor_setup(db)
    await db.document_requests.update_one({"id": "req-1"}, {"$set": {
        "document_type": EMERGENCY, "display_name": TITLE, vet_form.HORSE_FIELD: HORSE_ID,
        vet_form.PERIOD_FIELD: list(PERIOD)}})


def test_each_guardians_copy_prints_the_horse_its_request_names(on_mongo, ds):
    async def scenario(db, api):
        await seed_horse(db)
        await minor_emergency(db)
        r = await send(api)
        assert r.status_code == 200, r.text
        assert r.json()["docusign_send"]["guardian_copies_sent"] == 2
        assert len(ds.created) == 2
        for body in ds.created:
            printed = pdf_text(body)
            assert "Horse: Comet" in [line.strip() for line in printed.splitlines()] and HORSE_ID not in printed
        copies = await db.document_requests.find({fanout.PARENT_FIELD: "req-1"}, {"_id": 0}).to_list(None)
        assert sorted(c["guardian_user_id"] for c in copies) == ["dad", "mom"]
        for copy in copies:
            assert copy["provider_envelope_id"] and copy["docusign_send"]["sent"]["horse_name"] == "Comet"
            # A copy still carries no horse of its own (guardian_envelopes.child_row).
            assert vet_form.HORSE_FIELD not in copy and vet_form.PERIOD_FIELD not in copy and "horse_id" not in copy
    on_mongo(scenario)


def test_a_minors_stale_form_sends_no_copy(on_mongo, ds):
    async def scenario(db, api):
        await seed_horse(db)
        await minor_emergency(db)
        await _owners_changed(db)
        r = await send(api)
        assert r.status_code == 409, r.text
        assert r.json()["detail"] == OUTDATED
        assert ds.created == [] and ds.lookups == []
        assert await db.document_requests.count_documents({}) == 1        # no guardian copy was made
    on_mongo(scenario)


def _first_copy_only(db):
    """Dad gets no copy the first time (no email), so only mom's copy has an attempt DocuSign never confirmed."""
    return db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})


def test_a_minors_stale_form_still_records_the_copy_an_earlier_send_made(on_mongo, ds):
    async def scenario(db, api):
        await seed_horse(db)
        await minor_emergency(db)
        await _first_copy_only(db)
        await unconfirmed_send(db, api, ds)
        [mom] = await db.document_requests.find({fanout.PARENT_FIELD: "req-1"}, {"_id": 0}).to_list(None)
        [earlier] = mom["docusign_send"]["uncertain"]
        assert earlier["contents"]["horse_name"] == "Comet"
        await db.users.update_one({"id": "dad"}, {"$set": {"email": "dad@example.test"}})
        await _owners_changed(db)
        ds.existing = [{"envelope_id": "env-mom", "status": "sent", "attempt_id": earlier["attempt_id"],
                        "created": "2026-12-01T09:00:00Z"}]
        r = await send(api)
        assert r.status_code == 200, r.text
        assert len(ds.created) == 1 and len(ds.lookups) == 1               # mom's copy looked for; nothing created
        copies = await db.document_requests.find({fanout.PARENT_FIELD: "req-1"}, {"_id": 0}).to_list(None)
        assert [c["guardian_user_id"] for c in copies] == ["mom"]           # no new copy for dad
        assert copies[0]["provider_envelope_id"] == "env-mom" and copies[0]["docusign_send"]["sent"] == earlier["contents"]
    on_mongo(scenario)


def test_a_minors_stale_form_whose_earlier_copy_finds_nothing_is_refused_and_creates_nothing(on_mongo, ds):
    async def scenario(db, api):
        await seed_horse(db)
        await minor_emergency(db)
        await _first_copy_only(db)
        await unconfirmed_send(db, api, ds)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": "dad@example.test"}})
        await _owners_changed(db)
        before = await db.document_requests.find({}, {"_id": 0}).sort("id", 1).to_list(None)
        r = await send(api)
        assert r.status_code == 409, r.text
        assert r.json()["detail"] == OUTDATED
        assert len(ds.created) == 1 and len(ds.lookups) == 1
        assert await db.document_requests.find({}, {"_id": 0}).sort("id", 1).to_list(None) == before
    on_mongo(scenario)


# ----------------------------------------------------- a horse that is no longer here is never bound or listed

GONE = {"horse_deceased": _horse_deceased, "horse_status_archived": _horse_status_archived,
        "horse_inactive": _horse_inactive}


@pytest.mark.parametrize("case", sorted(GONE))
def test_a_horse_no_longer_here_cant_be_named_on_a_new_request(on_mongo, case):
    from fastapi import HTTPException

    async def scenario(db, api):
        await seed_horse(db)
        bound = await vet_form.bind(db, barn_id=BARN, document_type=EMERGENCY, horse_id=HORSE_ID, owner_ids=["owner"])
        assert bound == {vet_form.HORSE_FIELD: HORSE_ID, vet_form.PERIOD_FIELD: PERIOD}   # while it is here
        await GONE[case](db)
        with pytest.raises(HTTPException) as refused:
            await vet_form.bind(db, barn_id=BARN, document_type=EMERGENCY, horse_id=HORSE_ID, owner_ids=["owner"])
        assert refused.value.status_code == 422 and refused.value.detail == vet_form.HORSE_NOT_HERE
    on_mongo(scenario)


@pytest.mark.parametrize("case", sorted(GONE))
def test_a_horse_no_longer_here_isnt_listed_for_its_owner(on_mongo, case):
    async def scenario(db, api):
        await seed_horse(db)
        await db.horses.insert_one({"id": "horse-two", "barn_id": BARN, "name": "Dash", "owner_id": "owner", **STAMP,
                                    "status": "active", "life_status": "alive"})
        listed = await vet_form.owned_horses(db, barn_id=BARN, user_id="owner")
        assert [h["id"] for h in listed] == [HORSE_ID, "horse-two"]
        await GONE[case](db)
        listed = await vet_form.owned_horses(db, barn_id=BARN, user_id="owner")
        assert [h["id"] for h in listed] == ["horse-two"]
        # Only what the review reads comes back, as before: nothing of the horse's status.
        from core.emergency_vet_record import CHANGE
        assert set(listed[0]) <= {"id", "name", "ownership_transfer_last_id", "ownership_transfer_last_at", CHANGE}
    on_mongo(scenario)


@pytest.mark.parametrize("name,printed", [("Comet", "Comet"), ("  Comet  ", "Comet"), ("Comet\u200bStar", "Comet\u200bStar"),
                                          ("7", "7"), ("", None), ("   ", None), ("\u200b", None),
                                          ("\u200b \u2060\u00ad", None), ("\u00a0\u3000", None), (None, None)])
def test_a_name_that_would_print_as_nothing_is_no_name(name, printed):
    assert vet_form.printed_name({"name": name}) == printed
