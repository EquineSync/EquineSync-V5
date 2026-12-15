"""#1747 PR 2: "Opened by". Every open of a child rider's signed copy by a trainer, for the barn's management, with
the footing the trainer opened on, behind COMMS_FEATURES=docusign_signed_copies + signature_webhook_gate.

Lead, 28 Nov 2026 (after 16:03Z): (i) a second part of the panel lists every open of this signed copy by a trainer,
newest first: who, when, which part, read on the server from the required audit rows (READ_ACTION, resource_type
document_request, resource_id the request), not through the audit route; empty: "No trainer has opened this signed
copy." (ii) From this PR on, an open by a trainer records its footing in the same required row: the kind of ground, the
id of the record that satisfied it, and what made the tie; older opens show "footing not recorded". (iii) The footing
is marked "no longer holds" when it is not among today's grounds. Tests named: a trainer who opened then cancelled the
lesson is still listed; a trainer who never opened is not; the row is written before the bytes; a family, a trainer
and another barn get the 404.

Real Mongo; the child's kept agreement and seeds are the SC-3 tests' (test_ff30_r006_child_rider_trainers).
"""
import httpx
import pytest
from fastapi import FastAPI

from core import active_barn, audit, lesson_openings, trainer_authority, trainer_clients
from core.signed_copy_readers import READ_ACTION
from test_docusign_sending import BARN, ds, on_mongo, user  # noqa: F401 - fixtures
from test_ff30_r006_child_rider_trainers import (CHILD, RIDER, a_lesson, a_place, an_agreement, opens,
                                                 the_childs_agreement, when)
from test_ff30_r006_f1c_readers import (a_client_link, a_roster, adult_kept, nothing_named, staff_side,
                                         switched_on, trainers)
from test_ff30_r006_signed_copies import CERT, PDF
from test_ff30_r006_who_made_it import TIED, only, panel, person, shown
from test_guardian_envelopes import voids  # noqa: F401 - a fixture
from test_signer_copies import as_person

UNTIED = {key: value for key, value in RIDER.items() if key != "student_profile_id"}   # a rider record that ties nothing


async def read_rows(db):
    """The required rows of opens of this request's signed copy, oldest first."""
    return await db.audit_log.find({"action": READ_ACTION, "resource_id": "req-1"}, {"_id": 0}).sort("ts", 1).to_list(50)


async def opened(db, who="trina", part=None):
    response = await as_person(db, who, path=staff_side(part=part))
    assert response.status_code == 200 and response.content == (PDF if part is None else CERT), response.status_code
    return (await read_rows(db))[-1]


# ---------- (ii) the footing is recorded at the open, in the same required row ----------

@pytest.mark.parametrize("ground", ["a-lesson-tied-by-the-rider-record", "a-lesson-that-names-the-child-itself",
                                    "a-standing-place", "an-agreement-that-names-the-child"])
def test_a_trainers_open_records_its_footing_in_the_required_row(on_mongo, ds, voids, monkeypatch, ground):
    switched_on(monkeypatch)

    async def scenario(db, api):
        if ground == "a-lesson-tied-by-the-rider-record":
            await the_childs_agreement(db, api, monkeypatch, rider=TIED)
            await a_lesson(db)
            footing = {"ground": "lesson", "record_id": "les-1", "tie": {"kind": "rider_record", "rider_id": "r-teen"}}
        elif ground == "a-lesson-that-names-the-child-itself":
            await the_childs_agreement(db, api, monkeypatch, rider=UNTIED)
            await a_lesson(db, student_profile_id=CHILD)
            footing = {"ground": "lesson", "record_id": "les-1", "tie": {"kind": "lesson"}}
        elif ground == "a-standing-place":
            await the_childs_agreement(db, api, monkeypatch, rider=TIED)
            await a_place(db)
            footing = {"ground": "standing_place", "record_id": "lsc-1",
                       "tie": {"kind": "rider_record", "rider_id": "r-teen"}}
        else:
            await the_childs_agreement(db, api, monkeypatch, rider=TIED)
            await an_agreement(db, beneficiary={"kind": "student", "id": CHILD})
            footing = {"ground": "agreement", "record_id": "tba-1", "version": 1, "tie": {"kind": "agreement"}}
        row = await opened(db)
        assert row["actor_user_id"] == "trina" and row["resource_type"] == "document_request"
        assert row["metadata"]["reader"] == "trainer" and row["metadata"]["part"] == "document"
        assert row["metadata"].get("footing") == footing
    on_mongo(scenario)


def test_the_row_keeps_ids_and_fixed_kinds_only(on_mongo, ds, voids, monkeypatch):
    # Lead, 28 Nov 2026: "The footing in the audit row is ids and fixed kinds only (the ground kind, the record id,
    # what made the tie, the horse id, the link id): no names, no free text, nothing about a child beyond the ids the
    # row already carries." Whatever the footing is built from, the row keeps only those.
    switched_on(monkeypatch)
    from core import signed_copy_readers
    real = signed_copy_readers._child_footing

    def with_more(fact):
        built = real(fact)
        return {**built, "rider_name": "Teen Rider", "note": "booked by phone", "starts_at": "2026-12-01",
                "tie": {**built["tie"], "rider_name": "Teen Rider"}}

    monkeypatch.setattr(signed_copy_readers, "_child_footing", with_more)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db)
        assert (await opened(db))["metadata"].get("footing") == {
            "ground": "lesson", "record_id": "les-1", "tie": {"kind": "rider_record", "rider_id": "r-teen"}}
    on_mongo(scenario)


@pytest.mark.parametrize("cannot", ["building-it-raises", "it-names-no-record", "it-names-a-ground-the-rule-has-not"])
def test_when_the_ground_cannot_be_said_the_trainer_opens_as_today_and_the_row_records_none(on_mongo, ds, voids,
                                                                                            monkeypatch, cannot):
    # Lead, 28 Nov 2026: "If the rule cannot say which ground let the trainer in, the open still happens as today and
    # the row says "footing not recorded" rather than guessing."
    switched_on(monkeypatch)
    from core import signed_copy_readers

    def unsayable(fact):
        if cannot == "building-it-raises":
            raise KeyError("record")
        if cannot == "it-names-no-record":
            return {"ground": "lesson", "record_id": None, "tie": {"kind": "lesson"}}
        return {"ground": "a-ground-of-its-own", "record_id": "les-1", "tie": {"kind": "lesson"}}

    monkeypatch.setattr(signed_copy_readers, "_child_footing", unsayable)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db)
        metadata = (await opened(db))["metadata"]                   # the trainer opens it, as today
        assert "footing" in metadata and metadata["footing"] is None
        entry = only((await shown(db)).get("opened") or [])
        assert entry["footing"] is None and entry["holds"] is None
    on_mongo(scenario)


def test_the_footing_recorded_is_the_first_ground_in_the_rules_order(on_mongo, ds, voids, monkeypatch):
    # A lesson still to come, a standing place and an agreement all hold: the rule asks for a lesson first, so the
    # lesson is what the open rests on.
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await an_agreement(db, beneficiary={"kind": "student", "id": CHILD})
        await a_place(db)
        await a_lesson(db)
        assert ((await opened(db))["metadata"].get("footing") or {}).get("ground") == "lesson"
    on_mongo(scenario)


def test_an_open_by_the_barns_management_records_no_footing(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db)
        row = await opened(db, who="mgr")
        assert row["metadata"]["reader"] == "management" and "footing" not in row["metadata"]
    on_mongo(scenario)


def test_no_bytes_go_out_to_a_trainer_without_the_row_that_records_the_footing(on_mongo, ds, voids, monkeypatch):
    # The row is written before the bytes: when the audit store refuses it, the trainer gets a 503 and no PDF.
    switched_on(monkeypatch)

    async def unavailable(**kwargs):
        raise audit.AuditUnavailable(kwargs["action"])

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db)
        monkeypatch.setattr(audit, "record_required", unavailable)
        refused = await as_person(db, "trina", path=staff_side())
        assert refused.status_code == 503 and b"%PDF" not in refused.content
        assert await read_rows(db) == []
    on_mongo(scenario)


# ---------- (i) the panel lists every open by a trainer, newest first ----------

def test_every_open_by_a_trainer_is_listed_newest_first_with_who_when_which_part_and_the_footing(on_mongo, ds, voids,
                                                                                                   monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db)
        first = await opened(db)
        second = await opened(db, part="certificate")
        starts = (await db.lessons.find_one({"id": "les-1"}))["start_time"]
        lesson = {"ground": "lesson", "found": True, "starts_at": starts,
                  "tie": {"kind": "rider_record", "rider_name": "Teen Rider"}}
        assert (await shown(db)).get("opened") == [
            {"by": person("Trina"), "at": second["ts"], "recorded": True, "part": "certificate", "footing": lesson,
             "holds": True, "earlier_copy": None},
            {"by": person("Trina"), "at": first["ts"], "recorded": True, "part": "document", "footing": lesson,
             "holds": True, "earlier_copy": None}]
    on_mongo(scenario)


def test_a_trainer_who_opened_and_then_cancelled_the_lesson_is_still_listed_and_it_no_longer_holds(on_mongo, ds, voids,
                                                                                                    monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db)
        await opened(db)
        await db.lessons.update_one({"id": "les-1"}, {"$set": {"status": "cancelled"}})
        assert not await opens(db)                                 # the ground is gone: the trainer cannot open now
        answer = await shown(db)
        assert answer["trainers"] == []
        entry = only(answer.get("opened") or [])
        assert entry["by"] == person("Trina") and entry["holds"] is False
        assert entry["footing"]["ground"] == "lesson" and entry["footing"]["found"] is True
    on_mongo(scenario)


def test_a_footing_still_holds_when_a_nearer_lesson_was_booked_after_the_open(on_mongo, ds, voids, monkeypatch):
    # The open rested on the only lesson then on record. A nearer one booked since does not make the first stop
    # holding: whether it holds is asked of every lesson that is a ground today, not only the nearest.
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db, start_time=when(5))
        assert (await opened(db))["metadata"].get("footing", {}).get("record_id") == "les-1"
        await db.lessons.insert_one({"id": "les-2", "barn_id": BARN, "rider_id": "r-teen", "trainer_id": "trina",
                                     "start_time": when(1), "duration_min": 45})
        assert only((await shown(db)).get("opened") or [])["holds"] is True
    on_mongo(scenario)


def test_a_trainer_who_never_opened_is_not_listed_and_nor_are_managements_own_opens(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db)                                         # Trina could open it, and has not
        await opened(db, who="mgr")
        answer = await shown(db)
        assert [t["name"] for t in answer["trainers"]] == ["Trina"]
        assert answer.get("opened") == []
    on_mongo(scenario)


def test_an_open_from_before_footings_were_recorded_reads_footing_not_recorded(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db)
        row = await opened(db)
        await db.audit_log.update_one({"id": row["id"]}, {"$unset": {"metadata.footing": ""}})
        entry = only((await shown(db)).get("opened") or [])
        assert entry["footing"] is None and entry["holds"] is None and entry["by"] == person("Trina")
    on_mongo(scenario)


def test_the_footing_says_what_its_record_is_now_and_when_the_record_is_gone(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_place(db)
        await opened(db)
        place = only((await shown(db)).get("opened") or [])["footing"]
        assert place == {"ground": "standing_place", "found": True, "weekday": 2, "start": "16:00",
                         "tie": {"kind": "rider_record", "rider_name": "Teen Rider"}}
        await db[lesson_openings.COMMITMENTS].delete_one({"id": "lsc-1"})
        entry = only((await shown(db)).get("opened") or [])
        assert entry["footing"] == {"ground": "standing_place", "found": False, "weekday": None, "start": None,
                                    "tie": {"kind": "rider_record", "rider_name": "Teen Rider"}}
        assert entry["holds"] is False
    on_mongo(scenario)


def test_an_agreements_footing_says_from_when_it_is_in_force_and_that_it_names_the_child(on_mongo, ds, voids,
                                                                                         monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await an_agreement(db, beneficiary={"kind": "student", "id": CHILD}, effective_from="2026-02-01")
        await opened(db)
        entry = only((await shown(db)).get("opened") or [])
        assert entry["footing"] == {"ground": "agreement", "found": True, "in_force_from": "2026-02-01",
                                    "tie": {"kind": "agreement"}}
        assert entry["holds"] is True
    on_mongo(scenario)


def test_an_opener_who_has_left_the_barn_is_named_marked_and_their_footing_no_longer_holds(on_mongo, ds, voids,
                                                                                           monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db)
        await opened(db)
        await db.users.update_one({"id": "trina"}, {"$set": {"barn_id": "barn-2"}})     # she has moved barns
        entry = only((await shown(db)).get("opened") or [])
        assert entry["by"] == person("Trina", here=False) and entry["holds"] is False
    on_mongo(scenario)


def test_opens_of_another_request_or_in_another_barn_or_by_no_trainer_are_not_listed(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db)
        row = await opened(db)
        mine = {key: value for key, value in row.items() if key != "id"}
        await db.audit_log.insert_many([
            {**mine, "id": "other-request", "resource_id": "req-2"},
            {**mine, "id": "other-barn", "barn_id": "barn-elsewhere"},
            {**mine, "id": "a-guardian", "metadata": {**row["metadata"], "reader": "guardian"}},
            {**mine, "id": "another-action", "action": "document_request.signed_copy.listed"},
            {**mine, "id": "a-refusal", "outcome": "denied"},
            {**mine, "id": "another-resource", "resource_type": "horse_document"}])
        assert [entry["at"] for entry in (await shown(db)).get("opened") or []] == [row["ts"]]
    on_mongo(scenario)


@pytest.mark.parametrize("who", ["mom", "teen", "trina", "another-barns-manager"])
def test_who_opened_is_read_by_this_barns_management_only(on_mongo, ds, voids, monkeypatch, who):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db)
        await opened(db)
        if who == "another-barns-manager":
            await db.users.insert_one({**user("other-mgr", role="barn_manager"), "barn_id": "barn-elsewhere"})
            response = await panel(db, "other-mgr")
        else:
            response = await panel(db, who)
        assert nothing_named(response), who
    on_mongo(scenario)


# ---------- (A) every trainer ground: the horse and the rider's client link ----------

def test_an_open_on_the_horse_records_the_horse_as_its_footing(on_mongo, ds, monkeypatch):
    switched_on(monkeypatch)
    a_roster(monkeypatch, {"h-1"})

    async def scenario(db, api):
        await trainers(db)
        await adult_kept(db, api, monkeypatch, horse_id="h-1")
        assert (await opened(db))["metadata"].get("footing") == {"ground": "horse", "record_id": "h-1", "by": "roster"}
    on_mongo(scenario)


def test_an_open_on_the_riders_client_link_records_the_link_as_its_footing(on_mongo, ds, monkeypatch):
    switched_on(monkeypatch)
    a_roster(monkeypatch, set())

    async def scenario(db, api):
        await trainers(db)
        await adult_kept(db, api, monkeypatch)
        await a_client_link(db)
        assert (await opened(db))["metadata"].get("footing") == {"ground": "client_link", "record_id": "link-trina-owner"}
    on_mongo(scenario)


def test_on_an_adults_agreement_who_opened_is_listed_and_an_ended_link_no_longer_holds(on_mongo, ds, monkeypatch):
    # The grounds part does not apply to an adult's agreement (it says so in words); who opened it does.
    switched_on(monkeypatch)
    a_roster(monkeypatch, set())

    async def scenario(db, api):
        await trainers(db)
        await adult_kept(db, api, monkeypatch)
        await a_client_link(db)
        row = await opened(db)
        answer = await shown(db)
        assert (answer["applies"], answer["why"]) == (False, "adult")
        assert answer.get("opened") == [{"by": person("Trina"), "at": row["ts"], "recorded": True, "part": "document",
                                          "footing": {"ground": "client_link", "found": True}, "holds": True,
                                          "earlier_copy": None}]
        await db[trainer_clients.LINKS].update_one({"id": "link-trina-owner"},
                                                   {"$set": {"state": trainer_clients.ENDED, "live": False}})
        assert only((await shown(db)).get("opened") or [])["holds"] is False
        await db[trainer_clients.LINKS].delete_one({"id": "link-trina-owner"})
        assert only((await shown(db)).get("opened") or [])["footing"] == {"ground": "client_link", "found": False}
    on_mongo(scenario)


def test_on_an_agreement_that_names_a_horse_an_open_on_the_horse_holds_while_it_is_on_the_roster(on_mongo, ds,
                                                                                                    monkeypatch):
    switched_on(monkeypatch)
    horses = {"h-1"}
    a_roster(monkeypatch, horses)

    async def scenario(db, api):
        await trainers(db)
        await db.horses.insert_one({"id": "h-1", "barn_id": BARN, "name": "Star"})
        await adult_kept(db, api, monkeypatch, horse_id="h-1")
        await opened(db)
        entry = only((await shown(db)).get("opened") or [])
        assert entry["footing"] == {"ground": "horse", "found": True, "horse_name": "Star", "by": "roster"}
        assert entry["holds"] is True
        horses.discard("h-1")                                      # the horse leaves trina's roster
        assert only((await shown(db)).get("opened") or [])["holds"] is False
    on_mongo(scenario)


def test_a_client_link_that_still_holds_is_not_marked_when_the_horse_would_let_the_trainer_in_too(on_mongo, ds,
                                                                                                    monkeypatch):
    # Whether a footing holds is asked of that ground itself, not of whichever ground the reader rule tries first.
    switched_on(monkeypatch)
    horses = set()
    a_roster(monkeypatch, horses)

    async def scenario(db, api):
        await trainers(db)
        await adult_kept(db, api, monkeypatch, horse_id="h-1")
        await a_client_link(db)
        assert (await opened(db))["metadata"].get("footing", {}).get("ground") == "client_link"
        horses.add("h-1")                                          # the horse is on her roster now, too
        assert only((await shown(db)).get("opened") or [])["holds"] is True
    on_mongo(scenario)



# ---------- the first independent review's findings ----------

async def as_this(db, person, path):
    """The staff route as this signed-in person (the user as the request sees it, after its active barn)."""
    from routes.document_signatures import build_router
    app = FastAPI()
    app.include_router(build_router(get_current_user=lambda: person, db=db, include_webhook=False), prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        return await client.get(path)


def test_a_trainer_from_another_barn_is_asked_whether_their_link_holds_in_the_role_they_hold_here(on_mongo, ds,
                                                                                                    monkeypatch):
    # Gus manages his own barn and is a trainer here, by a membership. With this barn active he opens on his client
    # link, as a trainer. Whether that still holds is asked in the role he holds here, not his home role.
    switched_on(monkeypatch)
    a_roster(monkeypatch, set())

    async def scenario(db, api):
        await trainers(db)
        await db.users.insert_one({**user("gus", role="barn_manager"), "barn_id": "barn-home", "full_name": "Gus Guest"})
        await db.account_memberships.insert_one({
            "id": "am-gus", "user_id": "gus", "source": "invite", "account_type": "facility", "account_id": BARN,
            "barn_id": BARN, "role": "trainer", "membership_status": "active", "is_primary": False})
        await adult_kept(db, api, monkeypatch)
        await a_client_link(db, trainer="gus")
        gus = await db.users.find_one({"id": "gus"}, {"_id": 0})
        await active_barn.apply_active_barn(db, gus, BARN)
        assert (gus["barn_id"], gus["role"]) == (BARN, "trainer")
        response = await as_this(db, gus, staff_side())
        assert response.status_code == 200 and response.content == PDF
        entry = only((await shown(db)).get("opened") or [])
        assert entry["by"] == person("Gus Guest") and entry["footing"] == {"ground": "client_link", "found": True}
        assert entry["holds"] is True
    on_mongo(scenario)


def test_a_footing_the_panel_cannot_read_is_not_said_to_hold_and_a_misshapen_tie_does_not_stop_the_panel(
        on_mongo, ds, voids, monkeypatch):
    # Rows this code never writes: a ground it has not, and a tie that is not one. The first reads "footing not
    # recorded" and says nothing about holding; the second is said without a tie. (A row whose metadata is not a
    # mapping is never read: the query asks for its reader.)
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db)
        row = await opened(db)
        mine = {key: value for key, value in row.items() if key != "id"}
        await db.audit_log.delete_many({"id": row["id"]})
        await db.audit_log.insert_many([
            {**mine, "id": "a-ground-of-its-own", "ts": "2026-11-28T10:00:00+00:00",
             "metadata": {**row["metadata"], "footing": {"ground": "a-ground-of-its-own", "record_id": "x"}}},
            {**mine, "id": "a-tie-that-is-not-one", "ts": "2026-11-28T09:00:00+00:00",
             "metadata": {**row["metadata"], "footing": {"ground": "lesson", "record_id": "les-1", "tie": "rider"}}}])
        listed = (await shown(db)).get("opened") or []
        assert [entry["at"] for entry in listed] == ["2026-11-28T10:00:00+00:00", "2026-11-28T09:00:00+00:00"]
        assert listed[0]["footing"] is None and listed[0]["holds"] is None
        assert listed[1]["footing"] == {"ground": "lesson", "found": True, "starts_at": (
            await db.lessons.find_one({"id": "les-1"}))["start_time"], "tie": {}}
    on_mongo(scenario)


def test_a_childs_footing_no_longer_holds_once_the_agreement_names_a_horse(on_mongo, ds, voids, monkeypatch):
    # A child's agreement that names a horse is opened through the horse only: the child's grounds no longer decide
    # it, so a footing on one of them no longer holds, though the lesson is still to come.
    switched_on(monkeypatch)
    from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION as REQUESTS

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db)
        await opened(db)
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"horse_id": "h-1"}})
        answer = await shown(db)
        assert answer["why"] == "lease"
        assert only(answer.get("opened") or [])["holds"] is False
    on_mongo(scenario)


def test_a_horse_footing_no_longer_holds_once_the_agreement_names_another_horse(on_mongo, ds, monkeypatch):
    switched_on(monkeypatch)
    a_roster(monkeypatch, {"h-1", "h-2"})
    from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION as REQUESTS

    async def scenario(db, api):
        await trainers(db)
        await adult_kept(db, api, monkeypatch, horse_id="h-1")
        await opened(db)
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"horse_id": "h-2"}})
        assert only((await shown(db)).get("opened") or [])["holds"] is False
    on_mongo(scenario)


def test_where_a_horses_assigned_trainer_counts_an_open_on_the_assignment_holds_while_it_stands(on_mongo, ds,
                                                                                                monkeypatch):
    # C72 Q2: the barn's plain trainer assignment on the horse record counts only where trainer_authority says so.
    switched_on(monkeypatch)
    a_roster(monkeypatch, set())
    monkeypatch.setattr(trainer_authority, "ASSIGNMENT_COUNTS", True)

    async def scenario(db, api):
        await trainers(db)
        await db.horses.insert_one({"id": "h-1", "barn_id": BARN, "name": "Star", "trainer_id": "trina"})
        await adult_kept(db, api, monkeypatch, horse_id="h-1")
        row = await opened(db)
        assert row["metadata"].get("footing") == {"ground": "horse", "record_id": "h-1", "by": "assignment"}
        entry = only((await shown(db)).get("opened") or [])
        assert entry["footing"] == {"ground": "horse", "found": True, "horse_name": "Star", "by": "assignment"}
        assert entry["holds"] is True
        await db.horses.update_one({"id": "h-1"}, {"$set": {"trainer_id": "tom"}})
        assert only((await shown(db)).get("opened") or [])["holds"] is False
    on_mongo(scenario)



# ---------- the second independent review's findings ----------

def test_a_trainer_who_is_no_longer_a_trainer_here_holds_no_childs_footing(on_mongo, ds, voids, monkeypatch):
    # The open, the horse and link checks and the panel's list of who can open it all ask for the trainer role. So
    # does whether a child's ground still holds: a barn manager now is not let in on it.
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db)
        await opened(db)
        await db.users.update_one({"id": "trina"}, {"$set": {"role": "barn_manager"}})
        answer = await shown(db)
        assert answer["trainers"] == []
        entry = only(answer.get("opened") or [])
        assert entry["by"] == person("Trina") and entry["holds"] is False
    on_mongo(scenario)


@pytest.mark.parametrize("given, kept", [
    ({"ground": "agreement", "record_id": "tba-1", "version": "1", "tie": {"kind": "agreement"}},
     {"ground": "agreement", "record_id": "tba-1", "tie": {"kind": "agreement"}}),
    ({"ground": "agreement", "record_id": "tba-1", "version": 2, "tie": {"kind": "agreement"}},
     {"ground": "agreement", "record_id": "tba-1", "version": 2, "tie": {"kind": "agreement"}}),
    ({"ground": "horse", "record_id": "h-1", "by": "the owner said so"}, {"ground": "horse", "record_id": "h-1"}),
    ({"ground": "horse", "record_id": "h-1", "by": "assignment", "horse_name": "Star"},
     {"ground": "horse", "record_id": "h-1", "by": "assignment"}),
    ({"ground": "client_link", "record_id": "link-1", "tie": {"kind": "lesson"}, "client": "Owen"},
     {"ground": "client_link", "record_id": "link-1"}),
    ({"ground": "lesson", "record_id": "les-1", "tie": {"kind": "lesson", "rider_id": "r-teen", "note": "by phone"}},
     {"ground": "lesson", "record_id": "les-1", "tie": {"kind": "lesson"}}),
    ({"ground": "lesson", "record_id": "les-1", "tie": {"kind": "rider_record", "rider_id": 7}}, None),
    ({"ground": "standing_place", "record_id": "lsc-1", "tie": {"kind": "Teen Rider"}}, None),
    ({"ground": "standing_place", "record_id": "lsc-1"}, None),
    ({"ground": "lesson", "record_id": "", "tie": {"kind": "lesson"}}, None),
    ({"ground": "lesson", "record_id": 5, "tie": {"kind": "lesson"}}, None),
    ({}, None),
], ids=["a-version-that-is-not-a-number", "a-version", "a-way-it-held-of-no-known-kind", "a-horse-by-assignment",
        "a-link-given-a-tie", "a-lesson-tie-with-more", "a-rider-id-that-is-not-a-string", "a-tie-of-no-known-kind",
        "a-childs-ground-with-no-tie", "an-empty-record-id", "a-record-id-that-is-not-a-string", "nothing"])
def test_the_row_keeps_each_grounds_fixed_kinds_and_nothing_it_cannot_name(given, kept):
    # The allowlist itself, for every ground and tie: what the lead listed is kept, nothing else; and a footing whose
    # record or tie it cannot name is not said at all (the row then records "footing not recorded").
    from core import signed_copy_readers
    assert signed_copy_readers._as_recorded(given) == kept


def test_opens_at_the_same_instant_keep_a_fixed_order(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db)
        row = await opened(db)
        mine = {key: value for key, value in row.items() if key != "id"}
        await db.audit_log.delete_many({"id": row["id"]})
        at = "2026-11-28T10:00:00+00:00"
        await db.audit_log.insert_many([
            {**mine, "id": "a-open", "ts": at, "metadata": {**row["metadata"], "part": "document"}},
            {**mine, "id": "b-open", "ts": at, "metadata": {**row["metadata"], "part": "certificate"}}])
        assert [entry["part"] for entry in (await shown(db)).get("opened") or []] == ["certificate", "document"]
    on_mongo(scenario)



# ---------- the lead, 28 Nov 2026: the opens of an earlier signed copy of this agreement ----------

def test_a_guardian_copy_replaced_after_a_trainer_opened_it_leaves_that_open_listed_and_marked(on_mongo, ds, voids,
                                                                                                  monkeypatch):
    # Lead: "a replaced copy is the same case as a cancelled lesson, and an open of the earlier copy saw the same
    # child's agreement." Trina opens mom's counted copy. Then dad's copy is kept and counted instead, and Tom opens
    # it. Trina's open is still listed, marked "an earlier signed copy of this agreement" with that copy's date;
    # Tom's is not marked.
    switched_on(monkeypatch)
    from core import guardian_envelopes
    from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION as REQUESTS
    from test_ff30_r006_f1c_readers import keep
    from test_guardian_envelopes import children

    async def scenario(db, api):
        moms = await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db)
        await a_place(db, trainer="tom")
        first = await opened(db)
        assert first["metadata"]["copy_request_id"] == moms["id"]
        dad, _ = await children(db)
        await keep(db, monkeypatch, dad["id"])
        # The two copies were kept at different times (the kit keeps both at one fixed moment): dad's later.
        await db[REQUESTS].update_one({"id": dad["id"]}, {"$set": {"signed_copy.fetched_at": "2026-11-25T08:00:00+00:00"}})
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {f"{guardian_envelopes.CONSENT_FIELD}.row_id": dad["id"]}})
        second = await opened(db, who="tom")
        assert second["metadata"]["copy_request_id"] == dad["id"]
        listed = (await shown(db)).get("opened") or []
        assert [(entry["by"]["name"], entry["at"]) for entry in listed] == [("Tom", second["ts"]), ("Trina", first["ts"])]
        assert listed[0].get("earlier_copy", "absent") is None
        assert moms["signed_copy"]["fetched_at"] != "2026-11-25T08:00:00+00:00"
        assert listed[1].get("earlier_copy") == {"kept_at": moms["signed_copy"]["fetched_at"]}
        assert listed[1]["footing"]["ground"] == "lesson"               # what was recorded at that open
    on_mongo(scenario)



def test_a_trainer_here_by_a_membership_still_holds_a_childs_footing(on_mongo, ds, voids, monkeypatch):
    # Gus manages his own barn and is a trainer here by a membership. He takes the child's lesson and, with this barn
    # active, opens on it. His footing holds: the role asked is the one he holds here.
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await db.users.insert_one({**user("gus", role="barn_manager"), "barn_id": "barn-home", "full_name": "Gus Guest"})
        await db.account_memberships.insert_one({
            "id": "am-gus", "user_id": "gus", "source": "invite", "account_type": "facility", "account_id": BARN,
            "barn_id": BARN, "role": "trainer", "membership_status": "active", "is_primary": False})
        await a_lesson(db, trainer_id="gus")
        gus = await db.users.find_one({"id": "gus"}, {"_id": 0})
        await active_barn.apply_active_barn(db, gus, BARN)
        response = await as_this(db, gus, staff_side())
        assert response.status_code == 200 and response.content == PDF
        entry = only((await shown(db)).get("opened") or [])
        assert entry["by"] == person("Gus Guest") and entry["footing"]["ground"] == "lesson" and entry["holds"] is True
    on_mongo(scenario)



def test_an_earlier_copys_date_is_read_only_from_a_guardian_copy_of_this_request_in_this_barn(on_mongo, ds, voids,
                                                                                                monkeypatch):
    # Opens that name a copy which is not a guardian copy of this request in this barn are still marked as an earlier
    # copy, with no date: the date is read only from this request's own guardian copies. An open with no copy named is
    # not guessed to be an earlier one.
    switched_on(monkeypatch)
    from core import guardian_envelopes
    from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION as REQUESTS

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db)
        row = await opened(db)
        mine = {key: value for key, value in row.items() if key != "id"}
        await db.audit_log.delete_many({"id": row["id"]})
        kept = {"signed_copy": {"state": "verified", "fetched_at": "2026-11-21T08:00:00+00:00"}}
        await db[REQUESTS].insert_many([
            {"id": "copy-of-another-request", "barn_id": BARN, guardian_envelopes.PARENT_FIELD: "req-2", **kept},
            {"id": "copy-in-another-barn", "barn_id": "barn-elsewhere", guardian_envelopes.PARENT_FIELD: "req-1", **kept}])
        times = {"copy-of-another-request": "2026-11-28T10:00:00+00:00", "copy-in-another-barn": "2026-11-28T09:00:00+00:00"}
        await db.audit_log.insert_many(
            [{**mine, "id": f"open-{cid}", "ts": at, "metadata": {**row["metadata"], "copy_request_id": cid}}
             for cid, at in times.items()]
            + [{**mine, "id": "open-of-no-copy", "ts": "2026-11-28T08:00:00+00:00",
                "metadata": {key: value for key, value in row["metadata"].items() if key != "copy_request_id"}}])
        listed = (await shown(db)).get("opened") or []
        assert [entry["at"] for entry in listed] == [*times.values(), "2026-11-28T08:00:00+00:00"]
        assert [entry.get("earlier_copy", "absent") for entry in listed] == [{"kept_at": None}, {"kept_at": None}, None]
    on_mongo(scenario)



def test_a_childs_footing_no_longer_holds_once_the_childs_profile_has_ended(on_mongo, ds, voids, monkeypatch):
    # The kit at 349fdf83: K08 (whether a footing holds skips the rule's checks) survived, because its named test is
    # decided earlier by the role. The check it removes that nothing else makes on that path: the child's profile
    # still stands. Once the profile has ended, no id ties, and a footing on the child's grounds no longer holds.
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db)
        await opened(db)
        await db.student_profiles.update_one({"id": CHILD}, {"$set": {"archived_at": "2026-11-01T00:00:00Z"}})
        answer = await shown(db)
        assert answer["trainers"] == []
        entry = only(answer.get("opened") or [])
        assert entry["by"] == person("Trina") and entry["footing"]["ground"] == "lesson" and entry["holds"] is False
    on_mongo(scenario)
