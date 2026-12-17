"""FF-46-R007 arrival/departure continuity on HLC's horse stays (core/horse_stays.py): a service ending is told
truthfully and shows what does not apply to it (S1, live under ``arrivals``), and it can be linked to the engagement
that ends, opened by the professional whose service it is (S2, behind ``HLC_FEATURES=service_ending_links``).

Acceptance FF-46-AC007: training ends while the horse keeps boarding; a departure-style service wrap-up without a
physical departure closes or reviews only the training obligations, the boarding and care location stays active, the
checklist identifies the physical departure tasks that do not apply, and nothing moves the horse or completes twice.

Lead rulings, 22 Nov 2026: S1 rides as a fix; the professional whose service is ending may open a service ending for
their own engagement only, plus barn management, never a different professional; owners keep planning it as today.
Uses test_horse_stays.py's isolated loopback replica-set harness."""
from __future__ import annotations

import pytest

from core import hlc_features
from core import horse_stays as hs
from tests.test_horse_stays import USERS, _items, _plan, _run

def _links_on(monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, "arrivals,service_ending_links")


async def _seed_engagements(db):
    await db.training_enrollments.insert_many([{**row, "create_request_id": f"req-{row['id']}"} for row in [
        {"id": "ten-tb", "barn_id": "barn-b", "horse_id": "h-1", "trainer_user_id": "tb", "state": "accepted"},
        {"id": "ten-tb2", "barn_id": "barn-b", "horse_id": "h-1", "trainer_user_id": "tb2", "state": "accepted"},
        {"id": "ten-other-horse", "barn_id": "barn-a", "horse_id": "h-2", "trainer_user_id": "tb", "state": "accepted"},
        {"id": "ten-stablemate", "barn_id": "barn-b", "horse_id": "h-7", "trainer_user_id": "tb", "state": "accepted"},
        {"id": "ten-old-barn", "barn_id": "barn-a", "horse_id": "h-1", "trainer_user_id": "tb", "state": "ended"},
        {"id": "ten-proposed", "barn_id": "barn-b", "horse_id": "h-1", "trainer_user_id": "tb", "state": "proposed"},
        {"id": "ten-declined", "barn_id": "barn-b", "horse_id": "h-1", "trainer_user_id": "tb", "state": "declined"},
        {"id": "ten-ended", "barn_id": "barn-b", "horse_id": "h-1", "trainer_user_id": "tb", "state": "ended",
         "ended_from_state": "accepted"},
        {"id": "ten-never", "barn_id": "barn-b", "horse_id": "h-1", "trainer_user_id": "tb", "state": "ended",
         "ended_from_state": "proposed"}]])
    await db.provider_service_plans.insert_many([
        {"id": "psp-1", "subject_id": "h-1", "barn_id": "barn-b", "offeror_id": "vet-1", "horse_name": "Bella"},
        {"id": "psp-stablemate", "subject_id": "h-7", "barn_id": "barn-b", "offeror_id": "vet-1", "horse_name": "Gus"}])
    await db.horses.insert_one({"id": "h-7", "barn_id": "barn-b", "name": "Gus", "owner_id": "olive"})


def _ending(**extra):
    return {"departure_type": "service_ending", "planned_date": "2026-11-20", "destination": None, **extra}


def _stage(view, name):
    return next(s for s in view["stages"] if s["stage"] == name)


# ---- S1: told truthfully, and what does not apply is shown (live) ------------------------------------------------

def test_a_service_ending_is_never_announced_as_the_horse_leaving(monkeypatch):
    async def check(as_user, db):
        stay = (await _plan(as_user, **_ending())).json()
        opened = await db.notifications.find({"event_id": stay["id"]}, {"_id": 0}).to_list(None)
        assert opened and all(n["title"].endswith("Service ending planned for Bella") for n in opened)
        assert all(n["summary"].endswith("Service-ending checklist for Bella") for n in opened)   # a second barn's
        # people see the barn named first (core/in_app_notices)
        await as_user("groom").post(f"/api/horse-stays/{stay['id']}/departure",
                                    json={"request_id": "dep-000001", "actual_at": "2026-11-20T15:00:00Z"})
        ended = await db.notifications.find({"event_id": stay["id"], "event_type": "horse_stay.departure"},
                                            {"_id": 0}).to_list(None)
        assert ended and all(n["title"].endswith("Bella's service has ended; Bella stays at the barn") for n in ended)
        assert not any("has left" in n["title"] for n in await db.notifications.find({}).to_list(None))
        horse = await db.horses.find_one({"id": "h-1"}, {"_id": 0})
        assert horse["barn_id"] == "barn-b"                                         # nothing moved the horse
        view = (await as_user("mgr").get(f"/api/horse-stays/{stay['id']}")).json()
        assert [n["title"] for n in view["notices"]] == ["Service ending planned for Bella",
                                                         "Bella's service has ended; Bella stays at the barn"]
    _run(check, monkeypatch)


def test_a_physical_departure_keeps_its_words_and_a_temporary_absence_is_named(monkeypatch):
    async def check(as_user, db):
        stay = (await _plan(as_user)).json()
        await as_user("groom").post(f"/api/horse-stays/{stay['id']}/departure",
                                    json={"request_id": "dep-000002", "actual_at": "2026-11-15T15:00:00Z"})
        titles = {n["title"].split(": ", 1)[-1] for n in await db.notifications.find({"event_id": stay["id"]}).to_list(None)}
        assert titles == {"Departure planned for Bella", "Bella has left"}
        away = (await _plan(as_user, horse_id="h-3", uid="mgr-a", rid="plan-00022",
                            departure_type="temporary_absence")).json()
        away_titles = {n["title"].split(": ", 1)[-1]
                       for n in await db.notifications.find({"event_id": away["id"]}).to_list(None)}
        assert away_titles <= {"Temporary absence planned for Dot"}
        stored = await db[hs.COLLECTION].find_one({"id": away["id"]}, {"_id": 0})
        assert [n["title"] for n in stored["notices"]] == ["Temporary absence planned for Dot"]
    _run(check, monkeypatch)


def test_the_checklist_lists_what_a_service_ending_leaves_out_and_keeps_items_as_they_are(monkeypatch):
    async def check(as_user, db):
        stay = (await _plan(as_user, **_ending())).json()
        keys = [i["key"] for i in _items(stay)]
        assert "space_released" not in keys and "belongings_gathered" not in keys   # items are unchanged
        assert {i["key"] for i in _items(stay)} == {k for k, *_rest, types in hs.DEPARTURE_ITEMS
                                                    if "service_ending" in types}
        day = _stage(stay, "departure_day")["not_applicable"]
        assert [n["key"] for n in day] == ["space_released", "space_cleaned", "space_ready"]
        assert all(n["reason"] == "Not part of a service ending: the horse stays." for n in day)
        week = {n["key"] for n in _stage(stay, "last_week")["not_applicable"]}
        assert week == {"belongings_gathered", "care_handoff"}
        assert _stage(stay, "after_departure")["not_applicable"] == []
        confirmed = next(i for i in _items(stay) if i["key"] == "departure_confirmed")
        assert confirmed["title"] == "Service end confirmed with the owner"
        # Each role is shown only the left-out items it would have seen.
        trainer = (await as_user("tb").get(f"/api/horse-stays/{stay['id']}")).json()
        assert _stage(trainer, "departure_day")["not_applicable"] == []                 # space items are not theirs
        assert [n["key"] for n in _stage(trainer, "last_week")["not_applicable"]] == ["care_handoff"]
        # Nothing in the list can be ticked: it is not an item.
        refused = await as_user("mgr").post(f"/api/horse-stays/{stay['id']}/items/space_released",
                                            json={"request_id": "item-00031", "rev": 0, "status": "done"})
        assert refused.status_code == 404
    _run(check, monkeypatch)


def test_a_physical_departure_leaves_nothing_out_and_an_arrival_has_no_such_list(monkeypatch):
    async def check(as_user, db):
        stay = (await _plan(as_user)).json()
        assert all(s["not_applicable"] == [] for s in stay["stages"])
        arrival = (await as_user("mgr").post("/api/horse-stays", json={
            "horse_id": "h-1", "request_id": "open-0091"})).json()
        assert all(s["not_applicable"] == [] for s in arrival["stages"])
    _run(check, monkeypatch)


@pytest.mark.parametrize("links", [False, True], ids=["links-off", "links-on"])
def test_the_refusals_say_how_to_go_on(monkeypatch, links):
    async def check(as_user, db):
        if links:
            _links_on(monkeypatch)
        stay = (await _plan(as_user, **_ending())).json()
        ticked = await as_user("mgr").post(f"/api/horse-stays/{stay['id']}/items/access_review", json={
            "request_id": "item-00041", "rev": 0, "status": "done"})
        retyped = await as_user("mgr").post(f"/api/horse-stays/{stay['id']}/plan", json={
            "request_id": "plan-00042", "version": ticked.json()["version"], "departure_type": "physical_departure"})
        said = hs.STILL_OPEN_LINKED if links else "Barn management can finish or cancel the open departure; then plan the new one."
        assert retyped.status_code == 409 and said in retyped.json()["detail"]
        second = await _plan(as_user, uid="olive", rid="plan-00043")              # an owner can't finish it
        assert second.status_code == 409 and said in second.json()["detail"]
    _run(check, monkeypatch)


# ---- S2: the engagement link and who opens (dormant) ----------------------------------------------------------

@pytest.mark.parametrize("links", [True, False], ids=["links-on", "links-off"])
def test_owners_and_management_still_plan_a_service_ending(monkeypatch, links):
    async def check(as_user, db):
        if links:
            _links_on(monkeypatch)
        assert (await _plan(as_user, uid="olive", **_ending())).status_code == 200
        await db[hs.COLLECTION].delete_many({})
        assert (await _plan(as_user, uid="mgr", rid="plan-00051", **_ending())).status_code == 200
    _run(check, monkeypatch)


def test_an_engagement_is_ignored_while_the_switch_is_off(monkeypatch):
    """Dormant: with service_ending_links off, the field is ignored as it was before FF-46-R007. Nothing is stored,
    nothing is refused, and no refusal names the switch."""
    async def check(as_user, db):
        await _seed_engagements(db)
        for rid, body in (("plan-00055", _ending(engagement={"kind": "training_enrollment", "id": "ten-tb"})),
                          ("plan-00056", {"engagement": {"kind": "training_enrollment", "id": "ten-tb"}}),  # physical
                          ("plan-00057", _ending(engagement={"kind": [], "id": "ten-tb"}))):              # not even read
            made = await _plan(as_user, rid=rid, **body)
            assert made.status_code == 200, made.text
            stored = await db[hs.COLLECTION].find_one({"id": made.json()["id"]}, {"_id": 0})
            assert "engagement" not in stored
            await db[hs.COLLECTION].delete_many({})
    _run(check, monkeypatch)


def test_a_service_ending_links_the_engagement_that_ends(monkeypatch):
    async def check(as_user, db):
        _links_on(monkeypatch)
        await _seed_engagements(db)
        stay = (await _plan(as_user, **_ending(engagement={"kind": "training_enrollment", "id": "ten-tb"}))).json()
        assert stay["plan"]["engagement"] == {"kind": "training_enrollment", "id": "ten-tb"}
        stored = await db[hs.COLLECTION].find_one({"id": stay["id"]}, {"_id": 0})
        assert stored["engagement"] == {"kind": "training_enrollment", "id": "ten-tb"}   # kind and id, nothing copied
        groom = (await as_user("groom").get(f"/api/horse-stays/{stay['id']}")).json()
        assert "engagement" not in groom["plan"]
        enrollment = await db.training_enrollments.find_one({"id": "ten-tb"}, {"_id": 0})
        assert enrollment["state"] == "accepted"                                       # the record itself is untouched
        await db[hs.COLLECTION].delete_many({})
        plan = (await _plan(as_user, rid="plan-00061",
                            **_ending(engagement={"kind": "provider_service_plan", "id": "psp-1"}))).json()
        assert plan["plan"]["engagement"] == {"kind": "provider_service_plan", "id": "psp-1"}
    _run(check, monkeypatch)


@pytest.mark.parametrize("engagement", [
    {"kind": "training_enrollment", "id": "ten-other-horse"},       # another horse's, at another barn
    {"kind": "training_enrollment", "id": "ten-stablemate"},        # another horse's at this barn
    {"kind": "provider_service_plan", "id": "psp-stablemate"},      # another horse's plan at this barn
    {"kind": "training_enrollment", "id": "ten-old-barn"},          # this horse at another barn
    {"kind": "training_enrollment", "id": "ten-missing"},
    {"kind": "lesson", "id": "ten-tb"},
    {"kind": "training_enrollment"},
    {"kind": "training_enrollment", "id": "ten-tb", "extra": 1},
    "ten-tb",
    {"kind": [], "id": "ten-tb"}], ids=["other-horse", "stablemate", "stablemate-plan", "other-barn", "missing", "bad-kind", "no-id", "extra-key",
                                       "not-an-object", "kind-not-text"])
def test_the_engagement_is_checked_against_the_record_itself(monkeypatch, engagement):
    async def check(as_user, db):
        _links_on(monkeypatch)
        await _seed_engagements(db)
        assert (await _plan(as_user, **_ending(engagement=engagement))).status_code == 422
        assert await db[hs.COLLECTION].count_documents({}) == 0
    _run(check, monkeypatch)


def test_only_a_service_ending_takes_an_engagement(monkeypatch):
    async def check(as_user, db):
        _links_on(monkeypatch)
        await _seed_engagements(db)
        made = await _plan(as_user, engagement={"kind": "training_enrollment", "id": "ten-tb"})   # physical
        assert made.status_code == 422
    _run(check, monkeypatch)


def test_the_trainer_whose_training_ends_opens_it_and_no_other_professional_does(monkeypatch):
    async def check(as_user, db):
        _links_on(monkeypatch)
        await _seed_engagements(db)
        own = {"kind": "training_enrollment", "id": "ten-tb"}
        assert (await _plan(as_user, uid="tb", rid="plan-00071", **_ending())).status_code == 403          # no link
        # tb2 is a trainer at this barn but not this horse's: no role on it at all, so the horse is not found.
        assert (await _plan(as_user, uid="tb2", rid="plan-00072", **_ending(engagement=own))).status_code == 404
        other = {"kind": "training_enrollment", "id": "ten-tb2"}         # tb2's enrollment, but tb2 is not assigned
        assert (await _plan(as_user, uid="tb2", rid="plan-00073", **_ending(engagement=other))).status_code == 404
        assert (await _plan(as_user, uid="tb", rid="plan-00074", **_ending(engagement=other))).status_code == 403
        assert (await _plan(as_user, uid="tb", rid="plan-00075",
                            engagement=own)).status_code == 403                    # a physical departure is not theirs
        assert (await _plan(as_user, uid="groom", rid="plan-00076", **_ending(engagement=own))).status_code == 403
        # Named on an enrollment but not the horse's trainer: holding the record is not the trainer's role.
        await db.training_enrollments.insert_one({"id": "ten-groom", "barn_id": "barn-b", "horse_id": "h-1",
                                                  "trainer_user_id": "groom", "state": "accepted",
                                                  "create_request_id": "req-ten-groom"})
        named = {"kind": "training_enrollment", "id": "ten-groom"}
        assert (await _plan(as_user, uid="groom", rid="plan-00078", **_ending(engagement=named))).status_code == 403
        made = await _plan(as_user, uid="tb", rid="plan-00077", **_ending(engagement=own))
        assert made.status_code == 200, made.text
        view = made.json()
        assert "trainer" in view["my_roles"] and view["plan"]["departure_type"] == "service_ending"
        assert "engagement" not in view["plan"]                                     # owner and management only
        managed = (await as_user("mgr").get(f"/api/horse-stays/{view['id']}")).json()
        assert managed["plan"]["engagement"] == own
        assert view["can_change_plan"] is False                                    # re-planning stays as it was
        handoff = next(i for i in _items(view) if i["key"] == "training_handoff")
        assert handoff["can_update"] is True
    _run(check, monkeypatch)


def test_the_trainer_cannot_open_one_while_the_switch_is_off(monkeypatch):
    async def check(as_user, db):
        await _seed_engagements(db)
        made = await _plan(as_user, uid="tb", **_ending(engagement={"kind": "training_enrollment", "id": "ten-tb"}))
        assert made.status_code == 403                                             # not a 422 about the switch
        assert (await _plan(as_user, uid="tb", rid="plan-00101", **_ending())).status_code == 403
    _run(check, monkeypatch)


def test_every_miss_by_a_trainer_reads_the_same(monkeypatch):
    async def check(as_user, db):
        _links_on(monkeypatch)
        await _seed_engagements(db)
        own = {"kind": "training_enrollment", "id": "ten-tb"}
        tries = [_ending(engagement={"kind": "training_enrollment", "id": "ten-tb2"}),    # another trainer's
                 _ending(engagement={"kind": "training_enrollment", "id": "ten-missing"}),
                 _ending(engagement={"kind": "provider_service_plan", "id": "psp-1"}),     # a provider's plan
                 _ending(engagement={"kind": "training_enrollment", "id": "ten-proposed"}),
                 _ending(engagement={"kind": "x"}), _ending(engagement="ten-tb"), _ending(),
                 _ending(engagement=own, notice_reference="Notice given"),                 # fields they can't read
                 _ending(engagement=own, transfer_id="tr-1"),
                 {"departure_type": "physical_departure", "planned_date": "2026-11-20", "engagement": own},
                 _ending(engagement=own, planned_date="soon")]
        answers = [await _plan(as_user, uid="tb", rid=f"plan-0011{n}", **body) for n, body in enumerate(tries)]
        assert [a.status_code for a in answers[:-1]] == [403] * (len(tries) - 1)
        assert {a.json()["detail"] for a in answers[:-1]} == {hs.NOT_PLANNER_LINKED}
        assert answers[-1].status_code == 422                     # their own ending, a bad date: told about the date
        assert await db[hs.COLLECTION].count_documents({}) == 0
    _run(check, monkeypatch)


def test_a_trainers_retry_returns_the_case_already_opened(monkeypatch):
    async def check(as_user, db):
        _links_on(monkeypatch)
        await _seed_engagements(db)
        body = _ending(engagement={"kind": "training_enrollment", "id": "ten-tb"})
        first = await _plan(as_user, uid="tb", rid="plan-00121", **body)
        again = await _plan(as_user, uid="tb", rid="plan-00121", **body)
        assert first.status_code == again.status_code == 200 and first.json()["id"] == again.json()["id"]
        assert await db[hs.COLLECTION].count_documents({}) == 1
    _run(check, monkeypatch)


def test_a_stored_link_is_not_shown_once_the_switch_is_off(monkeypatch):
    async def check(as_user, db):
        _links_on(monkeypatch)
        await _seed_engagements(db)
        stay = (await _plan(as_user, **_ending(engagement={"kind": "training_enrollment", "id": "ten-tb"}))).json()
        assert stay["plan"]["engagement"]
        monkeypatch.setenv(hlc_features.ENV_VAR, "arrivals")
        for uid in ("mgr", "olive", "tb"):
            view = (await as_user(uid).get(f"/api/horse-stays/{stay['id']}")).json()
            assert "engagement" not in view["plan"], uid
    _run(check, monkeypatch)


def test_a_service_ending_says_care_goes_on_and_names_its_follow_up(monkeypatch):
    async def check(as_user, db):
        stay = (await _plan(as_user, **_ending())).json()
        assert stay["care_continues"] == "Care, feeding and turnout at this barn continue; only the service ends."
        done = (await as_user("groom").post(f"/api/horse-stays/{stay['id']}/departure", json={
            "request_id": "dep-000131", "actual_at": "2026-11-20T15:00:00Z"})).json()
        mgr = (await as_user("mgr").get(f"/api/horse-stays/{stay['id']}")).json()
        assert mgr["obligations"] and all(o["description"].startswith("Still open when the service ended: ")
                                          for o in mgr["obligations"])
        assert done["care_continues"] is None
        physical = (await _plan(as_user, horse_id="h-3", uid="mgr-a", rid="plan-00132")).json()
        assert "until the departure is recorded" in physical["care_continues"]
    _run(check, monkeypatch)


def test_a_nameless_horses_service_ending_reads_as_a_sentence(monkeypatch):
    async def check(as_user, db):
        await db.horses.update_one({"id": "h-1"}, {"$unset": {"name": ""}})
        stay = (await _plan(as_user, **_ending())).json()
        await as_user("groom").post(f"/api/horse-stays/{stay['id']}/departure",
                                    json={"request_id": "dep-000141", "actual_at": "2026-11-20T15:00:00Z"})
        stored = await db[hs.COLLECTION].find_one({"id": stay["id"]}, {"_id": 0})
        assert [n["title"] for n in stored["notices"] if n["event_key"] == "departure"] == [
            "A service has ended; the horse stays at the barn"]
    _run(check, monkeypatch)


def test_changing_away_from_a_service_ending_drops_its_engagement(monkeypatch):
    async def check(as_user, db):
        _links_on(monkeypatch)
        await _seed_engagements(db)
        stay = (await _plan(as_user, **_ending(engagement={"kind": "training_enrollment", "id": "ten-tb"}))).json()
        moved = await as_user("mgr").post(f"/api/horse-stays/{stay['id']}/plan", json={
            "request_id": "plan-00081", "version": stay["version"], "departure_type": "physical_departure"})
        assert moved.status_code == 200 and moved.json()["plan"].get("engagement") is None
        stored = await db[hs.COLLECTION].find_one({"id": stay["id"]}, {"_id": 0})
        assert stored.get("engagement") is None
    _run(check, monkeypatch)


@pytest.mark.parametrize("links", [True, False], ids=["links-on", "links-off"])
def test_someone_who_may_not_plan_is_refused_before_anything_in_the_body_is_read(monkeypatch, links):
    async def check(as_user, db):
        if links:
            _links_on(monkeypatch)
        await _seed_engagements(db)
        own = {"kind": "training_enrollment", "id": "ten-tb"}
        assert (await _plan(as_user, uid="groom", **_ending(engagement=own))).status_code == 403
        assert (await _plan(as_user, uid="groom", rid="plan-00091",
                            **_ending(engagement={"kind": "x"}))).status_code == 403
        assert (await _plan(as_user, uid="groom", rid="plan-00092", departure_type="leaving")).status_code == 403
        assert (await _plan(as_user, uid="groom", rid="plan-00093", planned_date="soon")).status_code == 403
        assert await db[hs.COLLECTION].count_documents({}) == 0
    _run(check, monkeypatch)


@pytest.mark.parametrize("enrollment,code", [("ten-tb", 200), ("ten-ended", 200), ("ten-proposed", 403),
                                             ("ten-declined", 403), ("ten-never", 403)])
def test_the_trainers_engagement_is_one_that_was_accepted(monkeypatch, enrollment, code):
    async def check(as_user, db):
        _links_on(monkeypatch)
        await _seed_engagements(db)
        made = await _plan(as_user, uid="tb", **_ending(engagement={"kind": "training_enrollment", "id": enrollment}))
        assert made.status_code == code, made.text
    _run(check, monkeypatch)


def test_a_read_only_barn_still_refuses_a_service_ending_whoever_opens_it(monkeypatch):
    async def check(as_user, db):
        _links_on(monkeypatch)
        await _seed_engagements(db)

        async def read_only(_db, _user):
            # The handler asks core.tenancy.read_only_refusal (free period slice 1b): dunning's refusal, as a barn
            # read-only for nonpayment gets it.
            from fastapi import HTTPException
            from core.tenancy import READ_ONLY_DETAIL
            return HTTPException(403, READ_ONLY_DETAIL)
        monkeypatch.setattr("routes.horse_stays.read_only_refusal", read_only)
        own = {"kind": "training_enrollment", "id": "ten-tb"}
        assert (await _plan(as_user, uid="tb", **_ending(engagement=own))).status_code == 403
        assert (await _plan(as_user, uid="mgr", rid="plan-00095", **_ending())).status_code == 403
        assert (await _plan(as_user, uid="mgr", rid="plan-00096")).status_code == 200   # a horse leaving still can
    _run(check, monkeypatch)


def test_a_corrected_service_ending_is_named_as_one(monkeypatch):
    async def check(as_user, db):
        stay = (await _plan(as_user, **_ending())).json()
        url = f"/api/horse-stays/{stay['id']}"
        done = (await as_user("groom").post(f"{url}/departure", json={
            "request_id": "dep-000097", "actual_at": "2026-11-20T15:00:00Z"})).json()
        fixed = await as_user("mgr").post(f"{url}/corrections", json={
            "request_id": "fix-000098", "version": done["version"], "reason": "Wrong hour",
            "actual_at": "2026-11-20T16:00:00Z"})
        assert fixed.status_code == 200, fixed.text
        stored = await db[hs.COLLECTION].find_one({"id": stay["id"]}, {"_id": 0})
        assert any(n["title"] == "Service-ending record corrected for Bella" for n in stored["notices"])
    _run(check, monkeypatch)


# ---- the owner side's cancel (lead ruling, 22 Nov 2026, option a) ------------------------------------------------

async def _trainer_ending(as_user, db, rid="plan-00151"):
    await _seed_engagements(db)
    made = await _plan(as_user, uid="tb", rid=rid, **_ending(engagement={"kind": "training_enrollment", "id": "ten-tb"}))
    assert made.status_code == 200, made.text
    stay = made.json()
    worked = await as_user("tb").post(f"/api/horse-stays/{stay['id']}/items/training_handoff", json={
        "request_id": "item-00152", "rev": 0, "status": "done"})
    assert worked.status_code == 200, worked.text
    return worked.json()


def _cancel(as_user, stay, uid, rid="fin-000153", reason="Training continues after all"):
    return as_user(uid).post(f"/api/horse-stays/{stay['id']}/finish", json={
        "request_id": rid, "version": stay["version"], "outcome": "cancelled", "reason": reason})


def test_the_owner_cancels_a_trainers_service_ending_keeping_the_record_and_telling_the_trainer(monkeypatch):
    async def check(as_user, db):
        _links_on(monkeypatch)
        stay = await _trainer_ending(as_user, db)
        done = await _cancel(as_user, stay, "olive")
        assert done.status_code == 200, done.text
        assert done.json()["status"] == "cancelled"
        stored = await db[hs.COLLECTION].find_one({"id": stay["id"]}, {"_id": 0})
        handoff = next(i for i in stored["items"] if i["key"] == "training_handoff")
        assert handoff["status"] == "done" and handoff["rev"] == 1                 # what was worked stays
        assert stored["closed_by_user_id"] == "olive" and stored["closed_at"] and stored["close_reason"]
        told = await db.notifications.find({"event_id": stay["id"], "event_type": "horse_stay.cancelled_by_owner"},
                                           {"_id": 0}).to_list(None)
        assert [n["user_id"] for n in told] == ["tb"]
        assert told[0]["title"].endswith("The owner cancelled the service ending for Bella")
        # the owner can then plan their horse's departure
        assert (await _plan(as_user, uid="olive", rid="plan-00154")).status_code == 200
    _run(check, monkeypatch)


def test_only_this_horses_owner_side_cancels_and_only_before_the_departure_is_recorded(monkeypatch):
    owen = {"id": "owen", "role": "horse_owner", "barn_id": "barn-b", "email": "owen@x.test", "full_name": "Owen"}
    monkeypatch.setitem(USERS, "owen", owen)                                       # an owner at this barn, of no horse here

    async def check(as_user, db):
        _links_on(monkeypatch)
        await db.users.insert_one(dict(owen))
        stay = await _trainer_ending(as_user, db)
        assert (await _cancel(as_user, stay, "owen")).status_code == 404           # an owner, but not of this horse
        assert (await _cancel(as_user, stay, "groom")).status_code == 403
        assert (await _cancel(as_user, stay, "tb")).status_code == 403
        recorded = (await as_user("groom").post(f"/api/horse-stays/{stay['id']}/departure", json={
            "request_id": "dep-000155", "actual_at": "2026-11-20T15:00:00Z"})).json()
        assert (await _cancel(as_user, recorded, "olive", rid="fin-000156")).status_code == 403
        stored = await db[hs.COLLECTION].find_one({"id": stay["id"]}, {"_id": 0})
        assert stored["status"] == "open"
    _run(check, monkeypatch)


def test_with_the_switch_off_nothing_changes_for_the_owner(monkeypatch):
    async def check(as_user, db):
        _links_on(monkeypatch)
        stay = await _trainer_ending(as_user, db)
        monkeypatch.setenv(hlc_features.ENV_VAR, "arrivals")
        assert (await _cancel(as_user, stay, "olive")).status_code == 403
        own = (await _plan(as_user, uid="olive", rid="plan-00157", horse_id="h-2")).json()   # their own, another horse
        assert (await as_user("olive").post(f"/api/horse-stays/{own['id']}/finish", json={
            "request_id": "fin-000158", "version": own["version"], "outcome": "cancelled",
            "reason": "x"})).status_code == 403                                    # owners never cancelled before
    _run(check, monkeypatch)


def test_an_owner_does_not_cancel_a_service_ending_they_opened(monkeypatch):
    async def check(as_user, db):
        _links_on(monkeypatch)
        stay = (await _plan(as_user, uid="olive", **_ending())).json()
        assert (await _cancel(as_user, stay, "olive")).status_code == 403          # management's call, as today
    _run(check, monkeypatch)


def test_an_owner_does_not_cancel_a_physical_departure_management_planned(monkeypatch):
    async def check(as_user, db):
        _links_on(monkeypatch)
        stay = (await _plan(as_user, uid="mgr")).json()                            # physical, planned by management
        assert (await _cancel(as_user, stay, "olive")).status_code == 403
    _run(check, monkeypatch)


@pytest.mark.parametrize("opened, retyped_by", [("physical_departure", "olive"), ("temporary_absence", "olive"),
                                                ("physical_departure", "mgr")],
                         ids=["physical-owner-retypes", "absence-owner-retypes", "physical-management-retypes"])
def test_only_a_case_opened_as_a_service_ending_is_the_owner_sides_to_cancel(monkeypatch, opened, retyped_by):
    """Re-planning management's departure as a service ending doesn't make it the owner side's to cancel. Otherwise
    an owner could re-type it and cancel it (independent review of 822fae62). The owner side cancels only a case
    opened as a service ending by another side."""
    async def check(as_user, db):
        _links_on(monkeypatch)
        stay = (await _plan(as_user, uid="mgr", departure_type=opened)).json()
        retyped = await as_user(retyped_by).post(f"/api/horse-stays/{stay['id']}/plan", json={
            "request_id": "plan-00171", "version": stay["version"], "departure_type": "service_ending"})
        assert retyped.status_code == 200, retyped.text
        assert retyped.json()["plan"]["departure_type"] == "service_ending"
        assert (await as_user("olive").get(f"/api/horse-stays/{stay['id']}")).json()["can_owner_cancel"] is False
        assert (await _cancel(as_user, retyped.json(), "olive")).status_code == 403
        stored = await db[hs.COLLECTION].find_one({"id": stay["id"]}, {"_id": 0})
        assert stored["status"] == "open" and stored["opened_type"] == opened    # the type it was opened as stays
    _run(check, monkeypatch)


@pytest.mark.parametrize("retyped_to", ["physical_departure", "temporary_absence"])
def test_a_service_ending_re_planned_as_a_departure_is_not_the_owner_sides_to_cancel(monkeypatch, retyped_to):
    """The other way round: what is a departure or an absence now is management's to close, whatever it was
    opened as."""
    async def check(as_user, db):
        _links_on(monkeypatch)
        stay = (await _plan(as_user, uid="mgr", **_ending())).json()
        url = f"/api/horse-stays/{stay['id']}"
        assert (await as_user("olive").get(url)).json()["can_owner_cancel"] is True    # as opened, it was theirs
        retyped = await as_user("mgr").post(url + "/plan", json={
            "request_id": "plan-00181", "version": stay["version"], "departure_type": retyped_to})
        assert retyped.status_code == 200, retyped.text
        assert (await as_user("olive").get(url)).json()["can_owner_cancel"] is False
        assert (await _cancel(as_user, retyped.json(), "olive")).status_code == 403
        assert (await db[hs.COLLECTION].find_one({"id": stay["id"]}, {"_id": 0}))["status"] == "open"
    _run(check, monkeypatch)


def test_a_service_ending_from_before_opened_type_is_not_the_owner_sides_to_cancel(monkeypatch):
    """A case stored before ``opened_type`` was recorded may have been re-planned into a service ending, so it stays
    management's to close."""
    async def check(as_user, db):
        _links_on(monkeypatch)
        stay = (await _plan(as_user, uid="mgr", **_ending())).json()
        await db[hs.COLLECTION].update_one({"id": stay["id"]}, {"$unset": {"opened_type": ""}})   # as stored before
        url = f"/api/horse-stays/{stay['id']}"
        assert (await as_user("olive").get(url)).json()["can_owner_cancel"] is False
        assert (await _cancel(as_user, stay, "olive")).status_code == 403
        assert (await db[hs.COLLECTION].find_one({"id": stay["id"]}, {"_id": 0}))["status"] == "open"
    _run(check, monkeypatch)


def test_last_week_work_on_a_service_ending_is_follow_up_when_the_service_ended(monkeypatch):
    async def check(as_user, db):
        stay = (await _plan(as_user, **_ending())).json()
        await as_user("groom").post(f"/api/horse-stays/{stay['id']}/departure",
                                    json={"request_id": "dep-000161", "actual_at": "2026-11-20T15:00:00Z"})
        late = await as_user("mgr").post(f"/api/horse-stays/{stay['id']}/items/access_review",
                                         json={"request_id": "item-00162", "rev": 0, "status": "done"})
        assert late.status_code == 409
        assert late.json()["detail"] == ("Last-week work still open when the service ended is now follow-up. "
                                         "Update the follow-up instead.")
    _run(check, monkeypatch)


def test_the_opener_is_told_whatever_their_role_and_no_one_else(monkeypatch):
    async def check(as_user, db):
        _links_on(monkeypatch)
        stay = (await _plan(as_user, uid="mgr", **_ending())).json()              # management opened it
        mine = (await as_user("olive").get(f"/api/horse-stays/{stay['id']}")).json()
        assert mine["can_owner_cancel"] is True
        done = await _cancel(as_user, stay, "olive")
        assert done.status_code == 200, done.text
        told = await db.notifications.find({"event_id": stay["id"], "event_type": "horse_stay.cancelled_by_owner"},
                                           {"_id": 0}).to_list(None)
        assert [n["user_id"] for n in told] == ["mgr"]                             # not the barn owner, groom or trainer
    _run(check, monkeypatch)


def test_a_co_owner_does_not_cancel_what_another_co_owner_opened(monkeypatch):
    cobi = {"id": "cobi", "role": "horse_owner", "barn_id": "barn-b", "email": "cobi@x.test", "full_name": "Cobi"}
    monkeypatch.setitem(USERS, "cobi", cobi)

    async def check(as_user, db):
        _links_on(monkeypatch)
        await db.users.insert_one(dict(cobi))
        await db.horses.update_one({"id": "h-1"}, {"$set": {"secondary_owner_ids": ["cobi"]}})
        stay = (await _plan(as_user, uid="cobi", **_ending())).json()
        stored = await db[hs.COLLECTION].find_one({"id": stay["id"]}, {"_id": 0})
        assert stored["opened_as"] == "owner"
        assert (await as_user("olive").get(f"/api/horse-stays/{stay['id']}")).json()["can_owner_cancel"] is False
        refused = await _cancel(as_user, stay, "olive")
        assert refused.status_code == 403 and "someone else opened" in refused.json()["detail"]
        # an older case, opened before the side was recorded, reads the same from its opener owning the horse
        await db[hs.COLLECTION].update_one({"id": stay["id"]}, {"$unset": {"opened_as": ""}})
        assert (await _cancel(as_user, stay, "olive", rid="fin-000171")).status_code == 403
    _run(check, monkeypatch)


def test_a_minor_owner_who_acts_on_nothing_does_not_cancel(monkeypatch):
    async def check(as_user, db):
        _links_on(monkeypatch)
        stay = await _trainer_ending(as_user, db)

        async def never(_db, user, _horse):
            return user.get("id") != "olive"
        monkeypatch.setattr("core.leasee_grants.may_write_as_owner", never)
        view = (await as_user("olive").get(f"/api/horse-stays/{stay['id']}")).json()
        assert view["can_owner_cancel"] is False
        assert (await _cancel(as_user, stay, "olive")).status_code == 403
    _run(check, monkeypatch)


def test_the_flag_is_not_shown_while_the_switch_is_off(monkeypatch):
    async def check(as_user, db):
        stay = (await _plan(as_user, uid="mgr", **_ending())).json()
        view = (await as_user("olive").get(f"/api/horse-stays/{stay['id']}")).json()
        assert "can_owner_cancel" not in view
        refused = await _cancel(as_user, stay, "olive")
        assert refused.json()["detail"] == "Only barn management can close a departure."
    _run(check, monkeypatch)


def test_someone_who_is_both_owner_and_management_opens_it_as_the_owner_side(monkeypatch):
    async def check(as_user, db):
        _links_on(monkeypatch)
        await db.horses.update_one({"id": "h-1"}, {"$set": {"secondary_owner_ids": ["bo"]}})   # bo also manages barn-b
        stay = (await _plan(as_user, uid="bo", **_ending())).json()
        stored = await db[hs.COLLECTION].find_one({"id": stay["id"]}, {"_id": 0})
        assert stored["opened_as"] == "owner"                                      # the owner side first
        assert (await _cancel(as_user, stay, "olive")).status_code == 403
    _run(check, monkeypatch)
