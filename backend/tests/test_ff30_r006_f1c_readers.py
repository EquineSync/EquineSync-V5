"""FF-30-R006 F1c: who may open a stored signed agreement and its certificate, behind
COMMS_FEATURES=docusign_signed_copies + signature_webhook_gate.

Founder SC-2 (2026-11-22T10:56:19Z): "the signers, the issuing barn's management, trainers, and a verified guardian of
a minor's agreement". SC-2r (2026-11-22T10:59:55Z): "yes, that horse's or rider's own trainers". The copy is served as
bytes by the API, never a link; everyone else gets a 404 that names nothing; every read writes one audit row, which
holds ids and the hash about the agreement and, like every audit row, who acted.

Real Mongo. Every signed copy here is kept by the real check (docusign_signed_copies.fetch_and_verify) against the
signed-copy tests' DocuSign fake, into a store that keeps what it is given and reads it back.
"""
import hashlib

import pytest

import storage
from core import audit
from core import docusign_signed_copies as copies
from core import guardian_envelopes as fanout
from core import trainer_authority
from core import trainer_clients
from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION as REQUESTS
from test_docusign_sending import BARN, ds, minor_setup, on_mongo, request_row, send, user  # noqa: F401 - fixtures
from test_ff30_r006_f1b_waits import ON as COPIES_ON
from test_ff30_r006_f1b_waits import child_envelope, copies_on, mark
from test_ff30_r006_signed_copies import CERT, NOW, PDF, FakeDocuSign
from test_guardian_envelopes import children, voids  # noqa: F401 - voids is a fixture
from test_signer_copies import as_person

READ = "document_request.signed_copy.read"
OFF = "docusign_send,signature_webhook_gate"                  # signed copies off


class Vault(storage.StorageProvider):
    """A private store that keeps what it is given and reads it back."""

    def __init__(self):
        self.objects, self.down = {}, False

    def name(self):
        return "vault"

    async def put_private(self, key, data, content_type):
        self.objects[key] = bytes(data)
        return key

    async def fetch(self, key):
        if self.down:
            raise RuntimeError("the store is down")
        return self.objects.get(key)


def switched_on(monkeypatch):
    copies_on(monkeypatch)
    monkeypatch.setattr(copies, "_session", lambda env: {"base": "https://docusign.test/accounts/a", "auth": "Bearer t"})
    vault = Vault()
    monkeypatch.setattr(storage, "get_provider", lambda: vault)
    return vault


async def keep(db, monkeypatch, rid="req-1"):
    """The request, or a guardian's copy of it, signed, and its signed copy checked and kept by the real check."""
    await db[REQUESTS].update_one({"id": rid}, {"$set": {
        "status": "completed", "local_status": "completed", "provider_status": "completed",
        "provider_status_changed_at": "2026-10-28T10:00:00Z"}})
    row = await db[REQUESTS].find_one({"id": rid}, {"_id": 0})
    monkeypatch.setattr(copies, "_fetch", FakeDocuSign(envelope_json=child_envelope(row)))
    assert await copies.fetch_and_verify(db, row, now=NOW) == copies.VERIFIED
    return await db[REQUESTS].find_one({"id": rid}, {"_id": 0})


async def adult_kept(db, api, monkeypatch, **fields):
    """An adult's agreement, sent to the owner and the manager, signed, its signed copy kept."""
    await db[REQUESTS].insert_one(request_row(**fields))
    assert (await send(api)).status_code == 200
    return await keep(db, monkeypatch)


async def minor_kept(db, api, monkeypatch):
    """A minor's agreement sent to both guardians; mom signs, her copy is kept and counts. Returns mom's copy."""
    await minor_setup(db)
    assert (await send(api)).status_code == 200
    _, mom = await children(db)
    kept = await keep(db, monkeypatch, mom["id"])
    parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
    assert parent[fanout.CONSENT_FIELD]["row_id"] == mom["id"]
    return kept


def owner_side(rid="req-1", part=None):
    return f"/api/owner-portal/documents/{rid}/signed-copy" + (f"?part={part}" if part else "")


def staff_side(rid="req-1", part=None):
    return f"/api/document-signatures/requests/{rid}/signed-copy" + (f"?part={part}" if part else "")


async def reads(db):
    return await db.audit_log.find({"action": READ}, {"_id": 0}).to_list(50)


def nothing_named(response):
    """The one refusal: a 404 whose body says only that nothing was found."""
    return response.status_code == 404 and response.json() == {"detail": "Not found"}


async def listed(db, uid, rid="req-1"):
    """The request's row as this person's list shows it: the manager's request list, or My Documents."""
    person = await db.users.find_one({"id": uid}, {"_id": 0})
    if person["role"] in ("horse_owner", "parent", "rider"):
        rows = (await as_person(db, uid, path="/api/owner-portal/documents")).json()["documents"]
    else:
        rows = (await as_person(db, uid, path="/api/document-signatures/requests")).json()["requests"]
    return next(r for r in rows if r["id"] == rid)


def standing(row):
    return row.get("signed_copy_status"), row.get("signed_copy_can_open"), row.get("signed_copy_test")


# ---------- the signers ----------

def test_a_signer_opens_the_signed_copy_and_its_certificate_as_bytes(on_mongo, ds, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await adult_kept(db, api, monkeypatch)
        document = await as_person(db, "owner", path=owner_side())                       # the document by default
        assert document.status_code == 200 and document.content == PDF
        assert document.headers["content-type"] == "application/pdf"
        assert document.headers["cache-control"] == "no-store, private"
        assert document.headers["content-disposition"] == "attachment; filename=\"signed-agreement-req-1.pdf\""
        assert (await as_person(db, "owner", path=owner_side(part="document"))).content == PDF
        certificate = await as_person(db, "owner", path=owner_side(part="certificate"))
        assert certificate.status_code == 200 and certificate.content == CERT
        assert certificate.headers["content-disposition"] == "attachment; filename=\"signing-certificate-req-1.pdf\""
    on_mongo(scenario)


def test_every_read_writes_one_audit_row_that_names_no_agreement_and_a_refusal_writes_none(on_mongo, ds, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await adult_kept(db, api, monkeypatch)
        assert (await as_person(db, "owner", path=owner_side(part="certificate"))).status_code == 200
        assert nothing_named(await as_person(db, "mom", path=owner_side()))             # refused: no row
        rows = await reads(db)
        assert len(rows) == 1, rows
        row = rows[0]
        assert (row["actor_user_id"], row["barn_id"], row["resource_type"], row["resource_id"]) == (
            "owner", BARN, "document_request", "req-1")
        assert row["metadata"] == {"part": "certificate", "reader": "signer", "copy_request_id": "req-1",
                                   "sha256": hashlib.sha256(CERT).hexdigest()}
        # About the agreement the row holds ids and the hash. Like every audit row it records who acted (their id,
        # email address and role). It holds no title and nobody else's name or address.
        assert (row["actor_email"], row["actor_role"]) == ("owner@example.test", "horse_owner")
        assert not [word for word in ("Boarding", "Owner", "Mia", "mia@example.test") if word in str(row)]
    on_mongo(scenario)


def test_someone_the_agreement_was_not_sent_to_gets_a_404_that_names_nothing(on_mongo, ds, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await adult_kept(db, api, monkeypatch)
        unknown = await as_person(db, "owner", path=owner_side("req-none"))
        assert nothing_named(unknown)
        for uid in ("mom", "teen", "groom"):                       # another owner, a rider, barn staff
            for path in (owner_side(), staff_side()):
                refused = await as_person(db, uid, path=path)
                assert nothing_named(refused) and refused.content == unknown.content, (uid, path)
        assert await reads(db) == []
    on_mongo(scenario)


def test_a_signer_with_a_staff_role_opens_their_own_copy_on_the_staff_route(on_mongo, ds, monkeypatch):
    # One reader rule, two routes. My Documents' route loads only what My Documents shows an owner, parent or rider;
    # the staff route loads the signed-in barn's requests. A trainer signs a service agreement and has no My
    # Documents, so their own signed copy opens on the staff route.
    switched_on(monkeypatch)

    async def scenario(db, api):
        await trainers(db)
        await adult_kept(db, api, monkeypatch, subject_user_id="trina", required_signer_user_ids=["trina"])
        opened = await as_person(db, "trina", path=staff_side())
        assert opened.status_code == 200 and opened.content == PDF
        (row,) = await reads(db)
        assert (row["actor_user_id"], row["metadata"]["reader"]) == ("trina", "signer")
        assert nothing_named(await as_person(db, "trina", path=owner_side()))            # not an owner, parent or rider
        assert nothing_named(await as_person(db, "mgr", path=owner_side()))
        assert nothing_named(await as_person(db, "tom", path=staff_side()))              # another trainer here
    on_mongo(scenario)


def test_the_staff_route_reads_only_the_signed_in_barns_requests(on_mongo, ds, monkeypatch):
    # The staff route loads the requests of the barn the person is signed in to and no others, whoever they are to
    # the agreement: a signer whose account is in another barn now gets the answer an unknown request gets.
    switched_on(monkeypatch)

    async def scenario(db, api):
        await trainers(db)
        await adult_kept(db, api, monkeypatch, subject_user_id="trina", required_signer_user_ids=["trina"])
        assert (await as_person(db, "trina", path=staff_side())).status_code == 200
        await db.users.update_one({"id": "trina"}, {"$set": {"barn_id": "barn-2"}})
        unknown = await as_person(db, "trina", path=staff_side("req-none"))
        refused = await as_person(db, "trina", path=staff_side())
        assert nothing_named(refused) and refused.content == unknown.content
        assert [r["actor_user_id"] for r in await reads(db)] == ["trina"]                # the one read, before the move
    on_mongo(scenario)


def test_a_card_from_another_barn_opens_its_signed_copy_by_naming_that_barn(on_mongo, ds, monkeypatch):
    # FF-30-R004 (owner_document_contexts): My Documents shows a person the requests of each barn where they are an
    # owner, parent or rider, and each card names its barn. The signed copy opens the same way: the card's barn is
    # named, and core/owner_document_contexts.read_barn decides whether this person may read there. Leaving the barn
    # out reads the active barn only.
    from test_owner_document_contexts import call, other_barns
    switched_on(monkeypatch)

    async def scenario(db, api):
        await adult_kept(db, api, monkeypatch)
        monkeypatch.setenv("COMMS_FEATURES", COPIES_ON + ",owner_document_contexts")
        await other_barns(db)                                       # the owner also rides at West Stables
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"barn_id": "west"}})    # West Stables issued it
        card = next(d for d in (await call(db, "owner")).json()["documents"] if d["id"] == "req-1")
        assert (card["barn_id"],) + standing(card) == ("west", "kept", True, True)
        opened = await call(db, "owner", path=owner_side() + "?barn_id=west")
        assert opened.status_code == 200 and opened.content == PDF
        # Not named; the home barn; a barn where they are a groom; a membership not yet active; no such barn.
        for barn in (None, BARN, "east", "north", "nowhere"):
            path = owner_side() + (f"?barn_id={barn}" if barn else "")
            assert nothing_named(await call(db, "owner", path=path)), barn
        # Issued by a barn where they are a groom, or not active yet: naming that barn opens nothing.
        for barn in ("east", "north"):
            await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"barn_id": barn}})
            assert nothing_named(await call(db, "owner", path=owner_side() + f"?barn_id={barn}")), barn
        assert [(r["actor_user_id"], r["barn_id"], r["metadata"]["reader"]) for r in await reads(db)] == [
            ("owner", "west", "signer")]
    on_mongo(scenario)


def test_the_reader_itself_refuses_with_the_switch_off(on_mongo, ds, monkeypatch):
    # The rule is the reader's own, whoever calls it: with the switch off it opens nothing, for a reader it would
    # serve with the switch on.
    from core import signed_copy_readers
    switched_on(monkeypatch)

    async def scenario(db, api):
        row = await adult_kept(db, api, monkeypatch)
        owner = await db.users.find_one({"id": "owner"}, {"_id": 0})
        data, name = await signed_copy_readers.open_part(db, request=row, user=owner, part="document")
        assert data == PDF and name == "signed-agreement-req-1.pdf"
        monkeypatch.setenv("COMMS_FEATURES", OFF)
        with pytest.raises(signed_copy_readers.NotFound):
            await signed_copy_readers.open_part(db, request=row, user=owner, part="document")
    on_mongo(scenario)


@pytest.mark.parametrize("state", ["pending", "failed", "mismatch"])
def test_a_copy_that_is_not_verified_is_never_served(on_mongo, ds, monkeypatch, state):
    switched_on(monkeypatch)

    async def scenario(db, api):
        row = await adult_kept(db, api, monkeypatch)
        await mark(db, row, state)
        assert nothing_named(await as_person(db, "owner", path=owner_side()))
        assert nothing_named(await as_person(db, "mgr", path=staff_side()))
    on_mongo(scenario)


def test_only_the_document_and_the_certificate_are_parts(on_mongo, ds, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await adult_kept(db, api, monkeypatch)
        for part in ("envelope", "document_key", ""):
            assert nothing_named(await as_person(db, "owner", path=owner_side() + f"?part={part}")), part
            assert nothing_named(await as_person(db, "mgr", path=staff_side() + f"?part={part}")), part
    on_mongo(scenario)


def test_with_the_switch_off_both_routes_answer_404_and_the_lists_say_nothing(on_mongo, ds, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await adult_kept(db, api, monkeypatch)
        assert standing(await listed(db, "mgr")) == ("kept", True, True)
        monkeypatch.setenv("COMMS_FEATURES", OFF)
        assert nothing_named(await as_person(db, "owner", path=owner_side()))
        assert nothing_named(await as_person(db, "mgr", path=staff_side()))
        for uid in ("mgr", "owner"):
            assert not [key for key in await listed(db, uid) if key.startswith("signed_copy")], uid
    on_mongo(scenario)


# ---------- the issuing barn's management ----------

def test_the_issuing_barns_management_opens_it_and_another_barns_does_not(on_mongo, ds, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await adult_kept(db, api, monkeypatch)
        await db.users.insert_one({**user("far-mgr", role="barn_manager"), "barn_id": "barn-2"})
        opened = await as_person(db, "mgr", path=staff_side(part="certificate"))
        assert opened.status_code == 200 and opened.content == CERT
        assert nothing_named(await as_person(db, "far-mgr", path=staff_side()))
        (row,) = await reads(db)
        assert (row["actor_user_id"], row["metadata"]["reader"]) == ("mgr", "management")
    on_mongo(scenario)


def test_the_reader_itself_refuses_another_barns_management(on_mongo, ds, monkeypatch):
    # "The issuing barn's management" is the reader's own rule, whoever calls it and however the request was loaded:
    # a management role in another barn is nothing to this agreement.
    from core import signed_copy_readers
    switched_on(monkeypatch)

    async def scenario(db, api):
        row = await adult_kept(db, api, monkeypatch)
        here = await db.users.find_one({"id": "mgr"}, {"_id": 0})
        data, name = await signed_copy_readers.open_part(db, request=row, user=here, part="certificate")
        assert data == CERT and name == "signing-certificate-req-1.pdf"
        elsewhere = {**user("far-mgr", role=here["role"]), "barn_id": "barn-2"}
        with pytest.raises(signed_copy_readers.NotFound):
            await signed_copy_readers.open_part(db, request=row, user=elsewhere, part="certificate")
        assert [(r["actor_user_id"], r["metadata"]["reader"]) for r in await reads(db)] == [("mgr", "management")]
    on_mongo(scenario)


# ---------- a verified guardian of a minor's agreement ----------

def test_a_verified_guardian_opens_the_counted_copy_of_a_minors_agreement(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        mom = await minor_kept(db, api, monkeypatch)
        for guardian in ("mom", "dad"):                             # the one who signed, and the other verified one
            opened = await as_person(db, guardian, path=owner_side())
            assert opened.status_code == 200 and opened.content == PDF, guardian
        assert (await as_person(db, "mgr", path=staff_side())).content == PDF
        rows = await reads(db)
        assert [(r["actor_user_id"], r["metadata"]["reader"]) for r in rows] == [
            ("mom", "guardian"), ("dad", "guardian"), ("mgr", "management")]
        assert {(r["resource_id"], r["metadata"]["copy_request_id"]) for r in rows} == {("req-1", mom["id"])}
        assert nothing_named(await as_person(db, "owner", path=owner_side()))            # no guardian of this minor
        assert nothing_named(await as_person(db, "teen", path=owner_side()))             # the minor's own account
        # The agreement is opened by its request's id. The kept copy's own id opens nothing, on either route.
        assert nothing_named(await as_person(db, "mom", path=owner_side(mom["id"])))
        assert nothing_named(await as_person(db, "mgr", path=staff_side(mom["id"])))
    on_mongo(scenario)


def test_a_guardian_whose_link_has_ended_no_longer_opens_it_even_the_one_who_signed(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await minor_kept(db, api, monkeypatch)
        assert (await as_person(db, "mom", path=owner_side())).status_code == 200
        await db.guardian_links.update_one({"id": "gl-mom"}, {"$set": {"status": "revoked"}})   # re-checked at each read
        assert nothing_named(await as_person(db, "mom", path=owner_side()))
        assert (await as_person(db, "dad", path=owner_side())).status_code == 200
    on_mongo(scenario)


def test_a_minors_agreement_serves_nothing_until_a_guardians_copy_counts(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await minor_setup(db)
        assert (await send(api)).status_code == 200
        _, mom = await children(db)
        for uid, path in (("mom", owner_side()), ("mgr", staff_side())):
            assert nothing_named(await as_person(db, uid, path=path)), uid               # nobody has signed
        assert nothing_named(await as_person(db, "mom", path=owner_side(mom["id"])))     # a copy's own id opens nothing
        assert nothing_named(await as_person(db, "mgr", path=staff_side(mom["id"])))
    on_mongo(scenario)


@pytest.mark.parametrize("case", ["its-copy-is-no-longer-verified", "it-is-another-requests-copy",
                                  "it-is-another-barns-row", "the-consent-names-a-copy-that-is-not-verified"])
def test_only_this_requests_own_counted_and_verified_copy_is_its_signed_copy(on_mongo, ds, voids, monkeypatch, case):
    # The agreement's signed copy is the counted guardian copy: this request's, in this barn, and verified. Each case
    # breaks one of those, and nothing is served or said to be kept.
    switched_on(monkeypatch)

    async def scenario(db, api):
        mom = await minor_kept(db, api, monkeypatch)
        dad, _ = await children(db)
        assert (await as_person(db, "mgr", path=staff_side())).status_code == 200
        if case == "its-copy-is-no-longer-verified":
            await db[REQUESTS].update_one({"id": mom["id"]}, {"$set": {"signed_copy.state": "mismatch"}})
        elif case == "it-is-another-requests-copy":
            await db[REQUESTS].update_one({"id": mom["id"]}, {"$set": {fanout.PARENT_FIELD: "someone-elses-request"}})
        elif case == "it-is-another-barns-row":
            await db[REQUESTS].update_one({"id": mom["id"]}, {"$set": {"barn_id": "barn-2"}})
        else:
            await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {f"{fanout.CONSENT_FIELD}.row_id": dad["id"]}})
        for uid, path in (("mgr", staff_side()), ("mom", owner_side()), ("dad", owner_side())):
            assert nothing_named(await as_person(db, uid, path=path)), (case, uid)
        assert standing(await listed(db, "mgr"))[0] != "kept"
    on_mongo(scenario)


# ---------- that horse's or rider's own trainers ----------

def a_roster(monkeypatch, horses):
    """trainer_authority.roster, answering for trina in this barn and recording what it was asked."""
    asked = []

    async def roster(db, barn_id, trainer_id, purpose=trainer_authority.ADJUST):
        asked.append((barn_id, trainer_id))
        return set(horses) if (barn_id, trainer_id) == (BARN, "trina") else set()
    monkeypatch.setattr(trainer_authority, "roster", roster)
    return asked


async def a_client_link(db, client="owner", trainer="trina", barn=BARN):
    await db[trainer_clients.LINKS].insert_one({
        "id": f"link-{trainer}-{client}", "barn_id": barn, "trainer_user_id": trainer, "client_user_id": client,
        "state": trainer_clients.ACTIVE, "live": True})


async def trainers(db):
    await db.users.insert_many([user("trina", role="trainer"), user("tom", role="trainer")])


async def a_member_here(db, barn_id, trainer_id):
    """trainer_authority.current_here answering yes, to show a check that stands without it."""
    return True


def test_that_horses_own_trainer_opens_its_lease_agreement(on_mongo, ds, monkeypatch):
    switched_on(monkeypatch)
    horses = {"h-1"}
    asked = a_roster(monkeypatch, horses)

    async def scenario(db, api):
        await trainers(db)
        await adult_kept(db, api, monkeypatch, horse_id="h-1")
        opened = await as_person(db, "trina", path=staff_side())
        assert opened.status_code == 200 and opened.content == PDF
        assert asked == [(BARN, "trina")]
        (row,) = await reads(db)
        assert (row["actor_user_id"], row["metadata"]["reader"]) == ("trina", "trainer")
        horses.clear()                                               # the grant, enrollment or link ends
        assert nothing_named(await as_person(db, "trina", path=staff_side()))            # refused at the next read
    on_mongo(scenario)


def test_the_horse_ground_is_c72s_own_roster(on_mongo, ds, monkeypatch):
    # The other horse cases answer for trainer_authority.roster. This one runs it: a horse the trainer owns is on
    # their C72 roster (its G4 ground), so they open an agreement about that horse, until it is no longer theirs.
    switched_on(monkeypatch)

    async def scenario(db, api):
        await trainers(db)
        await db.horses.insert_one({"id": "h-1", "barn_id": BARN, "name": "Bella", "owner_user_id": "trina"})
        await adult_kept(db, api, monkeypatch, horse_id="h-1")
        opened = await as_person(db, "trina", path=staff_side())
        assert opened.status_code == 200 and opened.content == PDF
        assert nothing_named(await as_person(db, "tom", path=staff_side()))              # not on tom's roster
        await db.horses.update_one({"id": "h-1"}, {"$set": {"owner_user_id": "owner"}})
        assert nothing_named(await as_person(db, "trina", path=staff_side()))            # refused at the next read
        assert [(r["actor_user_id"], r["metadata"]["reader"]) for r in await reads(db)] == [("trina", "trainer")]
    on_mongo(scenario)


def test_that_horses_own_trainer_opens_a_minors_agreement_that_names_the_horse(on_mongo, ds, voids, monkeypatch):
    # A minor's agreement has no rider ground. One that names a horse (a lease) is still opened through the horse.
    switched_on(monkeypatch)
    a_roster(monkeypatch, {"h-1"})

    async def scenario(db, api):
        await trainers(db)
        mom = await minor_kept(db, api, monkeypatch)
        assert nothing_named(await as_person(db, "trina", path=staff_side()))            # it names no horse
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"horse_id": "h-1"}})    # the lease's horse
        opened = await as_person(db, "trina", path=staff_side())
        assert opened.status_code == 200 and opened.content == PDF
        assert nothing_named(await as_person(db, "tom", path=staff_side()))              # trina's roster, not tom's
        assert [(r["actor_user_id"], r["metadata"]["reader"], r["metadata"]["copy_request_id"])
                for r in await reads(db)] == [("trina", "trainer", mom["id"])]
    on_mongo(scenario)


def test_that_riders_own_trainer_opens_the_riders_agreement(on_mongo, ds, monkeypatch):
    switched_on(monkeypatch)
    a_roster(monkeypatch, set())

    async def scenario(db, api):
        await trainers(db)
        await adult_kept(db, api, monkeypatch)                      # no horse on it: the rider ground only
        await a_client_link(db)
        opened = await as_person(db, "trina", path=staff_side(part="certificate"))
        assert opened.status_code == 200 and opened.content == CERT
        await db[trainer_clients.LINKS].update_one({"id": "link-trina-owner"},
                                                   {"$set": {"state": trainer_clients.ENDED, "live": False}})
        assert nothing_named(await as_person(db, "trina", path=staff_side()))            # refused at the next read
    on_mongo(scenario)


def test_the_rider_ground_is_only_for_a_trainer_who_is_a_member_of_this_barn_now(on_mongo, ds, monkeypatch):
    # C72 counts a client link only for a trainer who is a current member of the barn: trainer_authority.roster
    # checks that before any ground. The rider ground makes the same check itself. Offboarding ends a leaving
    # trainer's links; the rule does not rest on that having run.
    from core import signed_copy_readers
    switched_on(monkeypatch)
    a_roster(monkeypatch, set())

    async def scenario(db, api):
        await trainers(db)
        row = await adult_kept(db, api, monkeypatch)
        await a_client_link(db)
        trina = await db.users.find_one({"id": "trina"}, {"_id": 0})
        data, _ = await signed_copy_readers.open_part(db, request=row, user=trina, part="document")
        assert data == PDF
        await db.users.update_one({"id": "trina"}, {"$set": {"barn_id": "barn-2"}})      # gone, the link left live
        with pytest.raises(signed_copy_readers.NotFound):
            await signed_copy_readers.open_part(db, request=row, user=trina, part="document")
        assert [(r["actor_user_id"], r["metadata"]["reader"]) for r in await reads(db)] == [("trina", "trainer")]
    on_mongo(scenario)


def test_a_trainer_in_the_same_barn_who_is_neither_gets_a_404_that_names_nothing(on_mongo, ds, monkeypatch):
    switched_on(monkeypatch)
    a_roster(monkeypatch, {"h-1"})                                  # trina's roster, not tom's

    async def scenario(db, api):
        await trainers(db)
        await adult_kept(db, api, monkeypatch, horse_id="h-1")
        await a_client_link(db)                                     # trina's client, not tom's
        unknown = await as_person(db, "tom", path=staff_side("req-none"))
        refused = await as_person(db, "tom", path=staff_side())
        assert nothing_named(refused) and refused.content == unknown.content
        assert await reads(db) == []
    on_mongo(scenario)


@pytest.mark.parametrize("case", ["a-link-in-another-barn", "a-link-that-is-only-invited", "a-link-held-by-barn-staff",
                                  "a-link-to-another-client", "the-horse-on-another-trainers-roster"])
def test_a_ground_that_is_not_this_trainers_in_this_barn_does_not_count(on_mongo, ds, monkeypatch, case):
    switched_on(monkeypatch)
    a_roster(monkeypatch, {"h-1"})                                  # trina's roster only

    async def scenario(db, api):
        await trainers(db)
        await adult_kept(db, api, monkeypatch, horse_id="h-1")
        who = "trina" if case != "the-horse-on-another-trainers-roster" else "tom"
        if case == "a-link-in-another-barn":
            await db[REQUESTS].update_one({"id": "req-1"}, {"$unset": {"horse_id": ""}})
            await a_client_link(db, barn="barn-2")
        elif case == "a-link-that-is-only-invited":
            await db[REQUESTS].update_one({"id": "req-1"}, {"$unset": {"horse_id": ""}})
            await a_client_link(db)
            await db[trainer_clients.LINKS].update_one({"id": "link-trina-owner"},
                                                       {"$set": {"state": trainer_clients.INVITED}})
        elif case == "a-link-to-another-client":                    # trina's client, but not this agreement's person
            await db[REQUESTS].update_one({"id": "req-1"}, {"$unset": {"horse_id": ""}})
            await a_client_link(db, client="mom")
        elif case == "a-link-held-by-barn-staff":
            # Only someone signed in as a trainer uses the trainer grounds, whatever C72's membership check answers.
            await a_client_link(db, trainer="groom")
            monkeypatch.setattr(trainer_authority, "current_here", a_member_here)
            who = "groom"
        assert nothing_named(await as_person(db, who, path=staff_side())), case
    on_mongo(scenario)


def test_a_trainer_whose_client_is_the_minors_parent_does_not_open_the_minors_agreement(on_mongo, ds, voids, monkeypatch):
    # Lead, 27 Nov 2026: the link does not say which child. No trainer opens a minor's non-lease agreement until a
    # stored fact ties a trainer to that rider.
    switched_on(monkeypatch)
    a_roster(monkeypatch, set())

    async def scenario(db, api):
        await trainers(db)
        await minor_kept(db, api, monkeypatch)
        await a_client_link(db, client="mom")
        assert nothing_named(await as_person(db, "trina", path=staff_side()))
        # Nor through a link to whoever the request names as its subject: a minor's agreement has no rider ground.
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"subject_user_id": "mom"}})
        assert nothing_named(await as_person(db, "trina", path=staff_side()))
    on_mongo(scenario)


def test_the_plain_assignment_on_the_horse_record_counts_only_when_the_c72_flag_says_so(on_mongo, ds, monkeypatch):
    # C72 Q2 (founder, 3 Nov 2026): the plain assignment does not count, and core/trainer_authority.ASSIGNMENT_COUNTS
    # says so. This rule reads that one flag, so it follows it.
    switched_on(monkeypatch)
    a_roster(monkeypatch, set())

    async def scenario(db, api):
        await trainers(db)
        await db.horses.insert_one({"id": "h-1", "barn_id": BARN, "name": "Bella", "trainer_id": "trina"})
        await adult_kept(db, api, monkeypatch, horse_id="h-1")
        assert trainer_authority.ASSIGNMENT_COUNTS is False
        assert nothing_named(await as_person(db, "trina", path=staff_side()))
        monkeypatch.setattr(trainer_authority, "ASSIGNMENT_COUNTS", True)
        assert (await as_person(db, "trina", path=staff_side())).status_code == 200
        assert nothing_named(await as_person(db, "tom", path=staff_side()))              # not the assigned trainer
        await db.horses.update_one({"id": "h-1"}, {"$set": {"barn_id": "barn-2"}})       # a horse of another barn
        assert nothing_named(await as_person(db, "trina", path=staff_side()))
    on_mongo(scenario)


# ---------- bytes that cannot be given ----------

@pytest.mark.parametrize("fault", ["the-store-is-down", "the-object-is-gone", "the-bytes-changed"])
def test_bytes_that_cannot_be_read_back_or_do_not_match_answer_503_with_no_audit_row(on_mongo, ds, monkeypatch, fault):
    vault = switched_on(monkeypatch)

    async def scenario(db, api):
        row = await adult_kept(db, api, monkeypatch)
        key = row["signed_copy"]["document_key"]
        if fault == "the-store-is-down":
            vault.down = True
        elif fault == "the-object-is-gone":
            del vault.objects[key]
        else:
            vault.objects[key] = PDF + b"x"                         # not what was hashed when it was kept
        for uid, path in (("owner", owner_side()), ("mgr", staff_side())):
            refused = await as_person(db, uid, path=path)
            assert refused.status_code == 503 and b"%PDF" not in refused.content, (uid, fault)
        assert await reads(db) == []
    on_mongo(scenario)


def test_no_bytes_go_out_without_the_audit_row(on_mongo, ds, monkeypatch):
    switched_on(monkeypatch)

    async def unavailable(**kwargs):
        raise audit.AuditUnavailable(kwargs["action"])

    async def scenario(db, api):
        await adult_kept(db, api, monkeypatch)
        monkeypatch.setattr(audit, "record_required", unavailable)
        for uid, path in (("owner", owner_side()), ("mgr", staff_side())):
            refused = await as_person(db, uid, path=path)
            assert refused.status_code == 503 and b"%PDF" not in refused.content, uid
    on_mongo(scenario)


# ---------- what the two lists say ----------

def test_the_lists_say_where_an_adults_signed_copy_stands(on_mongo, ds, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await db[REQUESTS].insert_one(request_row())
        assert (await send(api)).status_code == 200
        for uid in ("mgr", "owner"):                                # sent, not signed: nothing to say yet
            assert standing(await listed(db, uid)) == (None, None, None), uid
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"status": "completed", "local_status": "completed"}})
        for uid in ("mgr", "owner"):                                # signed, its copy not checked yet
            assert standing(await listed(db, uid)) == ("checking", False, True), uid
        row = await keep(db, monkeypatch)
        for uid in ("mgr", "owner"):
            assert standing(await listed(db, uid)) == ("kept", True, True), uid
        for state in ("failed", "mismatch"):
            await mark(db, row, state)
            for uid in ("mgr", "owner"):
                assert standing(await listed(db, uid)) == ("not_checked", False, True), (uid, state)
        await mark(db, row, "pending")
        assert standing(await listed(db, "mgr")) == ("checking", False, True)
    on_mongo(scenario)


def test_a_live_signature_is_not_called_a_test(on_mongo, ds, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        row = await adult_kept(db, api, monkeypatch)
        await db[REQUESTS].update_one({"id": row["id"]}, {"$set": {"signed_copy.mode": "live"}})
        for uid in ("mgr", "owner"):
            assert standing(await listed(db, uid)) == ("kept", True, False), uid
    on_mongo(scenario)


def test_the_lists_say_where_a_minors_signed_copy_stands(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await minor_setup(db)
        assert (await send(api)).status_code == 200
        dad, mom = await children(db)
        for uid in ("mgr", "mom"):                                  # sent to both guardians, nobody has signed
            assert standing(await listed(db, uid)) == (None, None, None), uid
        await db[REQUESTS].update_one({"id": mom["id"]}, {"$set": {"status": "completed", "local_status": "completed"}})
        for uid in ("mgr", "mom", "dad"):                           # mom signed; her copy is not checked yet
            assert standing(await listed(db, uid)) == ("checking", False, True), uid
        await keep(db, monkeypatch, mom["id"])                      # kept, and it counts
        for uid in ("mgr", "mom", "dad"):
            assert standing(await listed(db, uid)) == ("kept", True, True), uid
        await db.guardian_links.update_one({"id": "gl-dad"}, {"$set": {"status": "revoked"}})
        assert standing(await listed(db, "dad")) == ("kept", False, True)               # kept, but not his to open
    on_mongo(scenario)


def test_a_minors_copy_that_could_not_be_checked_says_so(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await minor_setup(db)
        assert (await send(api)).status_code == 200
        dad, mom = await children(db)
        await db[REQUESTS].update_one({"id": mom["id"]}, {"$set": {"status": "completed", "local_status": "completed"}})
        await mark(db, mom, "mismatch")
        for uid in ("mgr", "mom"):
            assert standing(await listed(db, uid)) == ("not_checked", False, True), uid
    on_mongo(scenario)


@pytest.mark.parametrize("live", ["mom", "dad"])
def test_a_minors_live_signature_is_not_called_a_test_beside_a_sandbox_copy(on_mongo, ds, voids, monkeypatch, live):
    # The label speaks of the copies the status speaks of. One guardian's sandbox copy could not be checked. The
    # other guardian's copy went out live (a resend after the barn went live) and is signed. A live signature is
    # never called a test, whichever copy was made first.
    switched_on(monkeypatch)

    async def scenario(db, api):
        await minor_setup(db)
        assert (await send(api)).status_code == 200
        rows = {row["guardian_user_id"]: row for row in await children(db)}
        other = "dad" if live == "mom" else "mom"
        for row in rows.values():
            await db[REQUESTS].update_one({"id": row["id"]}, {"$set": {"status": "completed", "local_status": "completed"}})
        await mark(db, rows[other], "mismatch")
        assert standing(await listed(db, "mgr")) == ("checking", False, True)            # both sandbox so far
        await db[REQUESTS].update_one({"id": rows[live]["id"]}, {"$set": {"docusign_send.sent.mode": "live"}})
        for uid in ("mgr", live):
            assert standing(await listed(db, uid)) == ("checking", False, False), uid
        await mark(db, rows[live], "failed")                        # now neither could be checked
        assert standing(await listed(db, "mgr")) == ("not_checked", False, False)
    on_mongo(scenario)
