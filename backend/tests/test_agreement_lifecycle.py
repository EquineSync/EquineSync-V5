"""core/agreement_lifecycle.py: the subject-agnostic agreement lifecycle (QR-103
guided change, QR-104 ending soon and term then month-to-month, QR-106 agreed
pause). Pure functions, plus one database test of the optimistic save."""
import asyncio
import os
import uuid

import motor.motor_asyncio
import pytest
from fastapi import HTTPException

from core import agreement_lifecycle as al

PLAN = al.Subject(kind="test_plan", terms_keys=("service", "price_cents"),
                  pause_effect_keys=("charges", "slot_held"), continuation_terms_keys=("price_cents", "notice_days"),
                  notice_days_key="notice_days", ending_soon_days=30)
OFFEROR, ACCEPTOR, CO, STRANGER = "u-offer", "u-accept", "u-co-owner", "u-stranger"
SET_UP = "2025-12-15"
CONT = {"continuation": "month_to_month", "continuation_terms": {"price_cents": 9500, "notice_days": 30}}
EFFECTS = {"charges": "continue", "slot_held": True}


def fresh(**over):
    body = {"subject_id": "s1", "offeror_id": OFFEROR, "acceptor_ids": [ACCEPTOR, CO],
            "terms": {"service": "Monthly trim", "price_cents": 9000}, "effective_from": "2026-01-01",
            "ends_on": "2026-06-30", "today": SET_UP, **over}
    return al.new_agreement(PLAN, **body)


def accept(agr, number=1, by=ACCEPTOR, today=SET_UP):
    version = next(v for v in agr["versions"] if v["number"] == number)
    return al.decide(agr, number, by=by, accept=True, terms_hash_seen=version["terms_hash"], today=today)


def pause(agr, by=OFFEROR, starts_on="2026-03-01", back="2026-04-01", today="2026-02-01", **kw):
    return al.propose_pause(PLAN, agr, by=by, starts_on=starts_on, expected_return_on=back,
                            effects=kw.pop("effects", EFFECTS), today=today, **kw)


def accept_pause(agr, by=ACCEPTOR, today="2026-02-01"):
    p = agr["pauses"][-1]
    return al.decide_pause(agr, p["id"], by=by, accept=True, effects_hash_seen=p["effects_hash"], today=today)


def raises(code, fn, *a, **kw):
    with pytest.raises(HTTPException) as e:
        fn(*a, **kw)
    assert e.value.status_code == code, e.value.detail
    return e.value.detail


def state(agr, on):
    return al.state_on(PLAN, agr, on)


# --- QR-103: guided change -----------------------------------------------------------------------------

def test_nothing_governs_until_the_other_side_accepts_the_exact_terms():
    agr = fresh()
    assert state(agr, "2026-02-01")["state"] == al.NOT_STARTED
    raises(403, al.decide, agr, 1, by=OFFEROR, accept=True, terms_hash_seen=agr["versions"][0]["terms_hash"],
           today=SET_UP)
    raises(409, al.decide, agr, 1, by=ACCEPTOR, accept=True, terms_hash_seen="stale", today=SET_UP)
    now = state(accept(agr), "2026-02-01")
    assert now["state"] == al.ACTIVE and now["version"] == 1


def test_a_pending_or_declined_change_never_overwrites_the_current_terms():
    agr = accept(fresh())
    agr = al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 12000},
                     effective_from="2026-03-01", today="2026-02-01")
    cmp = al.compare(agr, 2, today="2026-02-01")
    assert cmp["changed"] == {"price_cents": {"from": 9000, "to": 12000}} and cmp["current_number"] == 1
    assert al.governing_version(agr, "2026-04-01")["number"] == 1
    raises(409, al.propose, PLAN, agr, by=OFFEROR, terms={"service": "x", "price_cents": 1},
           effective_from="2026-03-01", today="2026-02-01")
    agr = al.decide(agr, 2, by=ACCEPTOR, accept=False, terms_hash_seen=None, today="2026-02-01")
    assert al.governing_version(agr, "2026-04-01")["number"] == 1


def test_an_accepted_change_governs_from_its_effective_date_only():
    agr = accept(fresh())
    agr = al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 12000},
                     effective_from="2026-03-01", today="2026-02-01")
    agr = accept(agr, 2, today="2026-02-01")
    assert al.governing_version(agr, "2026-02-28")["number"] == 1
    assert al.governing_version(agr, "2026-03-01")["number"] == 2


def test_a_later_agreement_dated_earlier_supersedes_an_earlier_one_dated_later():
    agr = accept(fresh())
    agr = accept(al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 11000},
                            effective_from="2026-04-01", today="2026-02-01"), 2, today="2026-02-01")
    later = {"terms": {"service": "Monthly trim", "price_cents": 10000}, "effective_from": "2026-03-01",
             "today": "2026-02-10"}
    raises(409, al.propose, PLAN, agr, by=OFFEROR, **later)                 # replacing an agreed change: explicit
    agr = al.propose(PLAN, agr, by=OFFEROR, supersede=True, **later)
    assert al.compare(agr, 3, today="2026-02-10")["supersedes"] == [2]
    agr = accept(agr, 3, today="2026-02-10")
    assert al.governing_version(agr, "2026-04-15")["number"] == 3


def test_a_pending_proposal_never_extends_an_expired_agreement_nor_can_be_accepted_late():
    agr = accept(fresh())
    agr = al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9000},
                     effective_from="2026-07-01", ends_on="2026-12-31", today="2026-06-15")
    late = state(agr, "2026-07-15")
    assert late["state"] == al.ENDED and late["pending_version"] is None and late["expired_proposal"] == 2
    raises(409, accept, agr, 2, today="2026-09-01")                         # would rewrite July and August


def test_the_other_side_decides_and_a_co_acceptor_never_approves_their_own_sides_proposal():
    agr = accept(fresh())
    raises(403, al.propose, PLAN, agr, by=STRANGER, terms={"service": "x", "price_cents": 1},
           effective_from="2026-03-01", today="2026-02-01")
    agr = al.propose(PLAN, agr, by=ACCEPTOR, terms={"service": "Monthly trim", "price_cents": 8000},
                     effective_from="2026-03-01", today="2026-02-01")
    v2 = agr["versions"][1]
    raises(403, al.decide, agr, 2, by=CO, accept=True, terms_hash_seen=v2["terms_hash"], today="2026-02-01")
    raises(403, al.decide, agr, 2, by=ACCEPTOR, accept=True, terms_hash_seen=v2["terms_hash"], today="2026-02-01")
    assert accept(agr, 2, by=OFFEROR, today="2026-02-01")["versions"][1]["status"] == al.ACCEPTED
    raises(409, al.withdraw, agr, 2, by=OFFEROR)
    assert al.withdraw(agr, 2, by=ACCEPTOR)["versions"][1]["status"] == al.WITHDRAWN


def test_a_change_carries_the_term_and_continuation_forward_unless_it_names_them():
    agr = accept(fresh(**CONT))
    agr = al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9900},
                     effective_from="2026-03-01", today="2026-02-01")
    v2 = agr["versions"][1]
    assert v2["ends_on"] == "2026-06-30" and v2["continuation"] == "month_to_month"
    assert v2["continuation_terms"] == CONT["continuation_terms"]
    assert set(al.compare(agr, 2, today="2026-02-01")["changed"]) == {"price_cents"}


def test_an_acceptance_binds_to_this_agreement_and_version():
    a, b = fresh(), fresh()
    raises(409, al.decide, b, 1, by=ACCEPTOR, accept=True, terms_hash_seen=a["versions"][0]["terms_hash"],
           today=SET_UP)


@pytest.mark.parametrize("over", [{"terms": {"service": "x"}}, {"effective_from": "soon"},
                                  {"ends_on": "2025-01-01"}, {"continuation": "yearly"},
                                  {"continuation": "month_to_month", "ends_on": None},
                                  {"continuation": "month_to_month", "continuation_terms": {"price_cents": 1}},
                                  {"continuation": "month_to_month",
                                   "continuation_terms": {"price_cents": 1, "notice_days": "a month"}},
                                  {"acceptor_ids": [OFFEROR]}, {"acceptor_ids": []},
                                  {"effective_from": "2025-12-01"}])
def test_what_a_version_must_carry(over):
    raises(422, fresh, **over)


def test_a_subject_can_plug_in_its_own_rules():
    priced = al.Subject(kind="priced", terms_keys=("price_cents",), pause_effect_keys=("charges",),
                        continuation_terms_keys=("price_cents",),
                        validate_continuation=lambda cont, terms: None if cont["price_cents"] >= terms["price_cents"]
                        else "The continuation price is at least the term price.",
                        validate_pause_effects=lambda e: None if e["charges"] in ("continue", "paused")
                        else "charges is continue or paused.")
    detail = raises(422, al.new_agreement, priced, subject_id="s", offeror_id=OFFEROR, acceptor_ids=[ACCEPTOR],
                    terms={"price_cents": 5}, effective_from="2026-01-01", ends_on="2026-06-30",
                    continuation="month_to_month", continuation_terms={"price_cents": 0}, today=SET_UP)
    assert detail == "The continuation price is at least the term price."
    agr = accept(al.new_agreement(priced, subject_id="s", offeror_id=OFFEROR, acceptor_ids=[ACCEPTOR],
                                  terms={"price_cents": 5}, effective_from="2026-01-01", today=SET_UP))
    raises(422, al.propose_pause, priced, agr, by=OFFEROR, starts_on="2026-03-01", expected_return_on="2026-04-01",
           effects={"charges": "free"}, today="2026-02-01")


# --- QR-104: ending soon, term then month-to-month ------------------------------------------------------

def test_a_fixed_term_is_ending_soon_inside_the_window_then_ends():
    agr = accept(fresh())
    assert state(agr, "2026-05-30")["state"] == al.ACTIVE
    assert state(agr, "2026-06-01")["state"] == al.ENDING_SOON
    assert state(agr, "2026-07-01")["state"] == al.ENDED                  # nothing continues by default


def test_an_accepted_continuation_runs_month_to_month_with_its_terms_and_no_new_signature():
    agr = accept(fresh(**CONT))
    assert state(agr, "2026-06-15")["state"] == al.CONTINUATION_SCHEDULED
    later = state(agr, "2026-09-10")
    assert later["state"] == al.CONTINUING and later["version"] == 1
    assert later["period"] == {"starts_on": "2026-09-01", "ends_on": "2026-09-30"}
    assert later["continuation_terms"] == CONT["continuation_terms"]


def test_ending_before_the_term_ends_stops_the_continuation_at_the_agreed_date_after_its_notice():
    agr = accept(fresh(**CONT))
    raises(403, al.end_on_agreed_date, PLAN, agr, by=STRANGER, today="2026-04-01")
    early = al.end_on_agreed_date(PLAN, agr, by=ACCEPTOR, today="2026-04-01")      # notice fits in the term
    assert early["end_decisions"][0]["ends_on"] == "2026-06-30"
    assert state(early, "2026-06-15")["state"] == al.ENDING_SOON and state(early, "2026-07-01")["state"] == al.ENDED
    late = al.end_on_agreed_date(PLAN, agr, by=ACCEPTOR, today="2026-06-15")       # 30 days' notice runs past it
    assert late["end_decisions"][0]["ends_on"] == "2026-07-31"
    assert state(late, "2026-07-10")["state"] == al.ENDING_SOON and state(late, "2026-08-01")["state"] == al.ENDED
    plain = al.end_on_agreed_date(PLAN, accept(fresh()), by=ACCEPTOR, today="2026-06-29")   # no continuation
    assert plain["end_decisions"][0]["ends_on"] == "2026-06-30"


def test_ending_during_a_continuation_is_prospective_and_honours_its_notice():
    agr = accept(fresh(**CONT))
    agr = al.end_on_agreed_date(PLAN, agr, by=ACCEPTOR, today="2026-09-10")   # 30 days' notice
    assert agr["end_decisions"][0]["ends_on"] == "2026-10-31"
    assert state(agr, "2026-07-15")["state"] == al.CONTINUING             # months already lived stand
    assert state(agr, "2026-10-15")["state"] == al.ENDING_SOON
    assert state(agr, "2026-11-01")["state"] == al.ENDED
    raises(409, al.end_on_agreed_date, PLAN, agr, by=OFFEROR, today="2026-09-11")


def test_an_accepted_renewal_is_not_ending_soon_and_cannot_be_ended_underneath_it():
    agr = accept(fresh())
    agr = accept(al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9000},
                            effective_from="2026-07-01", ends_on="2026-12-31", today="2026-06-01"), 2,
                 today="2026-06-01")
    assert state(agr, "2026-06-15")["state"] == al.ACTIVE
    raises(409, al.end_on_agreed_date, PLAN, agr, by=ACCEPTOR, today="2026-06-15")
    assert state(agr, "2026-08-01")["version"] == 2


@pytest.mark.parametrize("first,on,period", [
    ("2026-01-31", "2026-02-28", ("2026-02-28", "2026-03-30")),
    ("2026-01-31", "2026-02-27", ("2026-01-31", "2026-02-27")),
    ("2026-01-31", "2026-03-31", ("2026-03-31", "2026-04-29")),
    ("2026-01-31", "2026-04-30", ("2026-04-30", "2026-05-30")),
    ("2026-03-31", "2026-06-30", ("2026-06-30", "2026-07-30")),
    ("2026-07-01", "2026-07-01", ("2026-07-01", "2026-07-31")),
])
def test_month_periods_always_contain_the_day_even_in_short_months(first, on, period):
    got = al.month_period(first, on)
    assert got == period and got[0] <= on <= got[1]


# --- QR-106: agreed pause ------------------------------------------------------------------------------

def test_a_pause_states_each_effect_and_has_no_effect_until_the_other_side_accepts():
    agr = accept(fresh())
    raises(422, pause, agr, effects={"charges": "continue"})
    agr = pause(agr)
    assert state(agr, "2026-03-10")["state"] == al.ACTIVE
    raises(403, al.decide_pause, agr, agr["pauses"][0]["id"], by=OFFEROR, accept=True,
           effects_hash_seen=agr["pauses"][0]["effects_hash"], today="2026-02-01")
    raises(409, al.decide_pause, agr, agr["pauses"][0]["id"], by=ACCEPTOR, accept=True, effects_hash_seen="stale",
           today="2026-02-01")
    paused = state(accept_pause(agr), "2026-03-10")
    assert paused["state"] == al.PAUSED and paused["underlying_state"] == al.ACTIVE
    assert paused["pause"]["effects"] == EFFECTS


def test_a_pause_cannot_be_accepted_after_it_was_due_to_start():
    agr = pause(accept(fresh()))
    raises(409, accept_pause, agr, today="2026-03-05")


def test_a_pause_stays_until_its_return_is_recorded_and_its_days_stay_in_history():
    agr = accept_pause(pause(accept(fresh())))
    assert state(agr, "2026-07-01")["state"] == al.ENDED                  # end date unchanged
    still = state(agr, "2026-04-05")
    assert still["state"] == al.PAUSED and still["pause"]["return_due"] is True
    pid = agr["pauses"][0]["id"]
    raises(422, al.record_return, agr, pid, by=ACCEPTOR, returned_on="2026-04-05", review="", today="2026-04-05")
    raises(422, al.record_return, agr, pid, by=ACCEPTOR, returned_on="2026-03-02", review="Back early",
           today="2026-04-05")                                                # never backdated over lived days
    agr = al.record_return(agr, pid, by=ACCEPTOR, returned_on="2026-04-05", review="Slot confirmed",
                           today="2026-04-05")
    assert state(agr, "2026-04-06")["state"] == al.ACTIVE
    assert state(agr, "2026-03-05")["state"] == al.PAUSED                 # the paused days stay paused


def test_an_agreed_end_date_effect_moves_the_end_only_from_inside_the_fixed_term():
    agr = accept_pause(pause(accept(fresh()), by=ACCEPTOR, back="2026-03-15", end_date_effect_days=14),
                       by=OFFEROR)
    assert state(agr, "2026-07-10")["ends_on"] == "2026-07-14"
    cont = accept(fresh(**CONT))
    raises(422, pause, cont, starts_on="2026-09-01", back="2026-09-20", end_date_effect_days=20,
           today="2026-08-15")                                               # during the continuation
    raises(422, pause, accept(fresh()), starts_on="2026-05-01", back="2026-05-10", end_date_effect_days=True,
           today="2026-04-01")


def test_pauses_can_be_withdrawn_and_never_overlap():
    agr = pause(accept(fresh()))
    raises(409, pause, agr, starts_on="2026-05-01", back="2026-05-10")      # one proposal at a time
    raises(409, al.withdraw_pause, agr, agr["pauses"][0]["id"], by=ACCEPTOR)
    agr = al.withdraw_pause(agr, agr["pauses"][0]["id"], by=OFFEROR)
    agr = accept_pause(pause(agr))
    raises(409, pause, agr, starts_on="2026-03-20", back="2026-04-10")      # overlaps the agreed one


def test_a_pause_needs_an_agreement_in_force_and_sensible_dates():
    agr = fresh()
    raises(409, pause, agr)                                                  # not accepted yet
    agr = accept(agr)
    raises(422, pause, agr, back="2026-03-01")
    raises(409, pause, agr, starts_on="2026-08-01", back="2026-09-01")     # after it ended


# --- save -----------------------------------------------------------------------------------------------

def test_save_refuses_a_stale_write():
    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_alc_{uuid.uuid4().hex[:8]}"]
        try:
            agr = fresh()
            await db.plans.insert_one(dict(agr))
            first = await al.save(db, "plans", agr, accept(agr))
            assert first["revision"] == 1 and first["versions"][0]["status"] == al.ACCEPTED
            with pytest.raises(HTTPException) as e:
                await al.save(db, "plans", agr, accept(agr))
            assert e.value.status_code == 409
        finally:
            await client.drop_database(db.name)
            client.close()
    asyncio.run(run())


def test_a_continuing_agreement_can_be_changed_and_stays_month_to_month():
    agr = accept(fresh(**CONT))
    agr = al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9000},
                     effective_from="2026-10-01", continuation_terms={"price_cents": 9900, "notice_days": 30},
                     today="2026-09-10")
    assert set(al.compare(agr, 2, today="2026-09-10")["changed"]) == {"continuation_terms"}
    agr = accept(agr, 2, today="2026-09-10")
    oct_ = state(agr, "2026-10-15")
    assert oct_["state"] == al.CONTINUING and oct_["version"] == 2
    assert oct_["continuation_terms"]["price_cents"] == 9900
    assert oct_["period"] == {"starts_on": "2026-10-01", "ends_on": "2026-10-31"}
    raises(422, al.propose, PLAN, accept(fresh()), by=OFFEROR, terms={"service": "x", "price_cents": 1},
           effective_from="2026-08-01", ends_on="2026-06-30", continuation=None, today="2026-07-15")


def test_a_settled_end_cannot_be_moved_by_a_later_pause():
    ended = al.end_on_agreed_date(PLAN, accept(fresh()), by=ACCEPTOR, today="2026-02-01")
    raises(409, pause, ended, end_date_effect_days=14)
    renewed = accept(al.propose(PLAN, accept(fresh()), by=OFFEROR,
                                terms={"service": "Monthly trim", "price_cents": 9000}, effective_from="2026-07-01",
                                ends_on="2026-12-31", today="2026-02-01"), 2, today="2026-02-01")
    raises(409, pause, renewed, end_date_effect_days=14)
    assert pause(renewed)["pauses"][0]["end_date_effect_days"] == 0           # a pause without one is fine


def test_a_change_with_the_same_end_is_not_a_renewal():
    agr = accept(fresh())
    agr = accept(al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9500},
                            effective_from="2026-06-20", today="2026-05-01"), 2, today="2026-05-01")
    assert state(agr, "2026-06-05")["state"] == al.ENDING_SOON
    assert al.end_on_agreed_date(PLAN, agr, by=ACCEPTOR, today="2026-06-05")["end_decisions"][0]["version"] == 1


def test_a_change_never_revives_a_continuation_someone_ended():
    agr = al.end_on_agreed_date(PLAN, accept(fresh(**CONT)), by=ACCEPTOR, today="2026-04-01")
    raises(409, al.propose, PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9900},
           effective_from="2026-05-01", today="2026-04-02")
    noticed = al.end_on_agreed_date(PLAN, accept(fresh(**CONT)), by=ACCEPTOR, today="2026-09-10")
    raises(409, al.propose, PLAN, noticed, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9900},
           effective_from="2026-09-20", today="2026-09-11")


def test_a_pause_accepted_after_the_end_was_settled_cannot_move_it():
    proposed = pause(accept(fresh()), end_date_effect_days=14)
    ended = al.end_on_agreed_date(PLAN, proposed, by=ACCEPTOR, today="2026-02-01")
    raises(409, accept_pause, ended)
    renewed = accept(al.propose(PLAN, proposed, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9000},
                                effective_from="2026-07-01", ends_on="2026-12-31", today="2026-02-01"), 2,
                     today="2026-02-01")
    raises(409, accept_pause, renewed)


def test_only_the_fixed_term_actually_served_may_lie_in_the_past():
    cont = accept(fresh(**CONT))
    raises(422, al.propose, PLAN, cont, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9000},
           effective_from="2026-10-01", ends_on="2026-09-14", today="2026-09-10")   # moves the periods
    raises(422, al.propose, PLAN, cont, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9000},
           effective_from="2026-02-15", ends_on="2026-02-10", today="2026-02-11")   # skips the agreed term
    raises(422, fresh, effective_from="2026-01-01", ends_on="2025-01-15", **CONT)   # no initial term at all
    plain = accept(fresh())
    raises(422, al.propose, PLAN, plain, by=OFFEROR, terms={"service": "x", "price_cents": 1},
           effective_from="2026-08-01", ends_on="2026-06-30", **CONT, today="2026-07-15")   # no revival


def test_a_proposal_cannot_be_accepted_after_the_agreement_was_ended():
    agr = accept(fresh(**CONT))
    agr = al.propose(PLAN, agr, by=ACCEPTOR, terms={"service": "Monthly trim", "price_cents": 9900},
                     effective_from="2026-05-01", today="2026-04-01")
    agr = al.end_on_agreed_date(PLAN, agr, by=ACCEPTOR, today="2026-04-02")
    raises(409, accept, agr, 2, by=OFFEROR, today="2026-04-03")
    assert state(agr, "2026-07-15")["state"] == al.ENDED


def test_a_change_keeps_an_agreed_pause_extension():
    agr = accept_pause(pause(accept(fresh(**CONT)), back="2026-03-15", end_date_effect_days=14))
    inside = al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9900},
                        effective_from="2026-04-01", today="2026-03-20")
    assert inside["versions"][-1]["ends_on"] == "2026-07-14"                  # not the raw 06-30
    later = al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9900},
                       effective_from="2026-10-01", today="2026-09-10")       # while continuing
    assert later["versions"][-1]["ends_on"] == "2026-07-14"
    later = accept(later, 2, by=ACCEPTOR, today="2026-09-10")
    assert state(later, "2026-10-01")["period"] == {"starts_on": "2026-09-15", "ends_on": "2026-10-14"}


def test_a_change_to_an_agreement_not_started_yet_does_not_supersede_it():
    agr = accept(fresh())                                                      # starts 2026-01-01
    agr = al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9900},
                     effective_from="2026-02-01", today=SET_UP)
    cmp = al.compare(agr, 2, today=SET_UP)
    assert cmp["supersedes"] == [] and cmp["current_number"] == 1                  # compared with the agreed one
    assert cmp["changed"] == {"price_cents": {"from": 9000, "to": 9900}}
    agr = accept(agr, 2, today=SET_UP)
    assert al.governing_version(agr, "2026-01-15")["number"] == 1
    assert al.governing_version(agr, "2026-02-15")["number"] == 2


def test_a_change_replacing_an_agreed_version_not_started_yet_compares_with_it():
    for starts in ("2026-01-01", "2025-12-20"):             # the agreed version's own start, and before it
        agr = accept(fresh())                                                  # agreed, starts 2026-01-01
        agr = al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9900},
                         effective_from=starts, supersede=True, today=SET_UP)
        cmp = al.compare(agr, 2, today=SET_UP)
        assert cmp["current_number"] == 1 and cmp["supersedes"] == [1], starts
        assert cmp["changed"] == {"price_cents": {"from": 9000, "to": 9900}}, starts


def test_with_two_agreed_versions_still_to_start_a_change_replacing_both_compares_with_the_later():
    agr = accept(fresh(effective_from="2026-03-01"))                            # v1 agreed for March
    agr = accept(al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9500},
                            effective_from="2026-02-01", supersede=True, today=SET_UP), 2)   # v2 agreed for February
    agr = al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9900},
                     effective_from="2026-01-01", supersede=True, today=SET_UP)
    cmp = al.compare(agr, 3, today=SET_UP)
    assert cmp["current_number"] == 2 and cmp["supersedes"] == [1, 2]
    assert cmp["changed"] == {"price_cents": {"from": 9500, "to": 9900}}
    agr = accept(agr, 3)                                         # once accepted, it reads the same on any day
    for seen_on in (SET_UP, "2026-02-15", "2026-03-15"):
        after = al.compare(agr, 3, today=seen_on)
        assert (after["current_number"], after["supersedes"], after["changed"]) == \
            (2, [1, 2], {"price_cents": {"from": 9500, "to": 9900}}), seen_on


def test_a_declined_version_in_between_is_not_what_a_change_compares_with():
    agr = accept(fresh())                                                      # v1 agreed, starts 2026-01-01
    agr = al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9500},
                     effective_from="2026-01-01", supersede=True, today=SET_UP)
    agr = al.decide(agr, 2, by=ACCEPTOR, accept=False, terms_hash_seen=None, today=SET_UP)
    agr = al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9900},
                     effective_from="2026-01-01", supersede=True, today=SET_UP)
    cmp = al.compare(agr, 3, today=SET_UP)
    assert cmp["current_number"] == 1 and cmp["changed"] == {"price_cents": {"from": 9000, "to": 9900}}


def test_a_decided_version_still_compares_with_what_it_followed_after_a_later_one_is_agreed():
    agr = accept(fresh())                                                      # v1 9000, starts 2026-01-01
    agr = accept(al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9500},
                            effective_from="2026-02-01", today="2026-01-10"), 2, today="2026-01-10")
    agr = accept(al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9700},
                            effective_from="2026-03-01", today="2026-02-10"), 3, today="2026-02-10")
    for seen_on in ("2026-01-10", "2026-06-01"):        # before and long after v3 took effect
        cmp = al.compare(agr, 2, today=seen_on)
        assert cmp["current_number"] == 1, seen_on
        assert cmp["changed"] == {"price_cents": {"from": 9000, "to": 9500}}, seen_on


def test_an_accepted_superseding_version_reads_the_same_after_what_it_replaced_would_have_started():
    agr = accept(fresh())                                                      # v1 9000, starts 2026-01-01
    agr = accept(al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9500},
                            effective_from="2026-03-01", today="2026-01-10"), 2, today="2026-01-10")
    agr = al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9700},
                     effective_from="2026-02-15", supersede=True, today="2026-02-01")
    agr = accept(agr, 3, today="2026-02-01")
    v3 = next(v for v in agr["versions"] if v["number"] == 3)
    assert v3["replaced_versions"] == [2]                                      # kept on the accepted version
    assert next(v for v in agr["versions"] if v["number"] == 2).get("replaced_versions") == []
    for seen_on in ("2026-02-01", "2026-03-10"):        # before and after the replaced v2 would have started
        cmp = al.compare(agr, 3, today=seen_on)
        assert cmp["current_number"] == 1 and cmp["supersedes"] == [2], seen_on
        assert cmp["changed"] == {"price_cents": {"from": 9000, "to": 9700}}, seen_on
    assert al.governing_version(agr, "2026-03-10")["number"] == 3                 # v2 never governed


def test_an_accepted_version_that_replaced_every_earlier_one_still_compares_with_what_it_replaced():
    agr = accept(fresh(effective_from="2026-03-01"))                            # v1 9000, agreed for March
    agr = al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9500},
                     effective_from="2026-02-01", supersede=True, today=SET_UP)
    proposed = al.compare(agr, 2, today=SET_UP)
    agr = accept(agr, 2, today=SET_UP)
    assert next(v for v in agr["versions"] if v["number"] == 2)["replaced_versions"] == [1]
    for seen_on in (SET_UP, "2026-02-10", "2026-04-01"):          # after acceptance, before and after March
        cmp = al.compare(agr, 2, today=seen_on)
        assert cmp["current_number"] == 1 and cmp["supersedes"] == [1], seen_on
        assert cmp["changed"] == proposed["changed"] == {"price_cents": {"from": 9000, "to": 9500}}, seen_on


def test_a_first_offer_compares_with_nothing():
    cmp = al.compare(fresh(), 1, today=SET_UP)
    assert cmp["current_number"] is None and cmp["changed"]["price_cents"] == {"from": None, "to": 9000}


def test_a_change_after_an_agreed_renewal_compares_with_that_renewal():
    agr = accept(fresh())
    agr = accept(al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9500},
                            effective_from="2026-07-01", ends_on="2026-12-31", today="2026-03-01"), 2,
                 today="2026-03-01")
    agr = al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9800},
                     effective_from="2026-08-01", today="2026-03-02")
    cmp = al.compare(agr, 3, today="2026-03-02")
    assert cmp["current_number"] == 2 and cmp["changed"] == {"price_cents": {"from": 9500, "to": 9800}}


# --- withdrawing an end decision with the other side's consent (founder, 28 Oct 2026) -------------------

def _ended(by=ACCEPTOR, today="2026-04-01", **over):
    agr = al.end_on_agreed_date(PLAN, accept(fresh(**over)), by=by, today=today)
    return agr, agr["end_decisions"][0]["id"]


def test_the_party_who_ended_withdraws_it_with_the_other_sides_consent():
    agr, did = _ended(**CONT)
    raises(403, al.propose_end_withdrawal, agr, did, by=OFFEROR, today="2026-04-02")   # not theirs to withdraw
    agr = al.propose_end_withdrawal(agr, did, by=ACCEPTOR, today="2026-04-02")
    assert state(agr, "2026-07-15")["state"] == al.ENDED                       # still ends while pending
    raises(403, al.decide_end_withdrawal, agr, did, by=CO, accept=True, today="2026-04-03")   # same side
    agr = al.decide_end_withdrawal(agr, did, by=OFFEROR, accept=True, today="2026-04-03")
    assert agr["end_decisions"][0]["status"] == al.WITHDRAWN                   # kept in history
    assert state(agr, "2026-07-15")["state"] == al.CONTINUING                  # the accepted continuation stands
    again = al.end_on_agreed_date(PLAN, agr, by=OFFEROR, today="2026-04-04")   # either party may end again
    assert len(again["end_decisions"]) == 2


def test_a_declined_or_cancelled_withdrawal_leaves_the_end_in_place():
    agr, did = _ended()
    asked = al.propose_end_withdrawal(agr, did, by=ACCEPTOR, today="2026-04-02")
    raises(409, al.propose_end_withdrawal, asked, did, by=ACCEPTOR, today="2026-04-02")   # one at a time
    declined = al.decide_end_withdrawal(asked, did, by=OFFEROR, accept=False, today="2026-04-03")
    assert state(declined, "2026-07-01")["state"] == al.ENDED
    raises(409, al.cancel_end_withdrawal, asked, did, by=OFFEROR)
    cancelled = al.cancel_end_withdrawal(asked, did, by=ACCEPTOR)
    raises(409, al.decide_end_withdrawal, cancelled, did, by=OFFEROR, accept=True, today="2026-04-03")
    assert state(cancelled, "2026-07-01")["state"] == al.ENDED


def test_a_withdrawal_comes_before_the_end_date():
    agr, did = _ended()
    raises(409, al.propose_end_withdrawal, agr, did, by=ACCEPTOR, today="2026-06-30")
    asked = al.propose_end_withdrawal(agr, did, by=ACCEPTOR, today="2026-06-20")
    raises(409, al.decide_end_withdrawal, asked, did, by=OFFEROR, accept=True, today="2026-06-30")


def test_after_a_withdrawal_changes_can_be_agreed_again():
    agr, did = _ended()
    agr = al.decide_end_withdrawal(al.propose_end_withdrawal(agr, did, by=ACCEPTOR, today="2026-04-02"), did,
                                   by=OFFEROR, accept=True, today="2026-04-03")
    agr = al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9900},
                     effective_from="2026-05-01", today="2026-04-04")
    assert accept(agr, 2, today="2026-04-04")["versions"][1]["status"] == al.ACCEPTED


def test_a_party_removed_since_cannot_have_their_own_former_side_consent():
    agr, did = _ended(by=CO)                                                    # a co-acceptor ended it
    asked = al.propose_end_withdrawal(agr, did, by=CO, today="2026-04-02")
    removed = {**asked, "acceptor_ids": [ACCEPTOR]}                             # then left the agreement
    raises(403, al.decide_end_withdrawal, removed, did, by=ACCEPTOR, accept=True, today="2026-04-03")
    raises(403, al.propose_end_withdrawal, {**agr, "acceptor_ids": [ACCEPTOR]}, did, by=CO, today="2026-04-02")
    proposal = al.propose(PLAN, accept(fresh()), by=CO, terms={"service": "x", "price_cents": 1},
                          effective_from="2026-03-01", today="2026-02-01")
    gone = {**proposal, "acceptor_ids": [ACCEPTOR]}
    raises(403, al.decide, gone, 2, by=ACCEPTOR, accept=True, terms_hash_seen=gone["versions"][1]["terms_hash"],
           today="2026-02-01")                                                  # same rule for versions


def test_an_end_decision_without_an_id_is_not_found_rather_than_an_error():
    agr, did = _ended()
    old = {**agr, "end_decisions": [{k: v for k, v in agr["end_decisions"][0].items() if k != "id"}]}
    raises(404, al.propose_end_withdrawal, old, None, by=ACCEPTOR, today="2026-04-02")
    raises(404, al.propose_end_withdrawal, old, did, by=ACCEPTOR, today="2026-04-02")


def test_a_proposal_stranded_by_a_removed_party_can_be_declined_and_never_blocks():
    agr = al.propose(PLAN, accept(fresh()), by=CO, terms={"service": "x", "price_cents": 1},
                     effective_from="2026-03-01", today="2026-02-01")
    agr = pause(agr, by=CO)
    gone = {**agr, "acceptor_ids": [ACCEPTOR]}                                  # the co-acceptor left
    raises(403, al.decide, gone, 2, by=OFFEROR, accept=True,
           terms_hash_seen=gone["versions"][1]["terms_hash"], today="2026-02-01")   # nobody accepts it
    cleared = al.decide(gone, 2, by=OFFEROR, accept=False, terms_hash_seen=None, today="2026-02-01")
    cleared = al.decide_pause(cleared, cleared["pauses"][0]["id"], by=ACCEPTOR, accept=False,
                              effects_hash_seen=None, today="2026-02-01")
    raises(403, al.decide, gone, 2, by=STRANGER, accept=False, terms_hash_seen=None, today="2026-02-01")
    again = al.propose(PLAN, cleared, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9900},
                       effective_from="2026-03-01", today="2026-02-01")
    assert again["versions"][-1]["status"] == al.PROPOSED
    assert pause(cleared, by=ACCEPTOR)["pauses"][-1]["status"] == al.PROPOSED
