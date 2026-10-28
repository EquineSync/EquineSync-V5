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
                  ending_soon_days=30)
OFFEROR, ACCEPTOR, STRANGER = "u-offer", "u-accept", "u-stranger"


def fresh(**over):
    body = {"subject_id": "s1", "offeror_id": OFFEROR, "acceptor_ids": [ACCEPTOR],
            "terms": {"service": "Monthly trim", "price_cents": 9000}, "effective_from": "2026-01-01",
            "ends_on": "2026-06-30", **over}
    return al.new_agreement(PLAN, **body)


def accepted(agr, number=1, by=ACCEPTOR):
    version = next(v for v in agr["versions"] if v["number"] == number)
    return al.decide(agr, number, by=by, accept=True, terms_hash_seen=version["terms_hash"])


def raises(code, fn, *a, **kw):
    with pytest.raises(HTTPException) as e:
        fn(*a, **kw)
    assert e.value.status_code == code, e.value.detail
    return e.value.detail


# --- QR-103: guided change -----------------------------------------------------------------------------

def test_nothing_governs_until_the_acceptor_accepts_the_exact_terms():
    agr = fresh()
    assert al.state_on(PLAN, agr, "2026-02-01")["state"] == al.NOT_STARTED
    raises(403, al.decide, agr, 1, by=OFFEROR, accept=True, terms_hash_seen=agr["versions"][0]["terms_hash"])
    raises(409, al.decide, agr, 1, by=ACCEPTOR, accept=True, terms_hash_seen="stale")
    agr = accepted(agr)
    now = al.state_on(PLAN, agr, "2026-02-01")
    assert now["state"] == al.ACTIVE and now["version"] == 1


def test_a_pending_or_declined_change_never_overwrites_the_current_terms():
    agr = accepted(fresh())
    agr = al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 12000},
                     effective_from="2026-03-01", ends_on="2026-06-30", today="2026-02-01")
    cmp = al.compare(agr, 2, today="2026-02-01")
    assert cmp["changed"] == {"price_cents": {"from": 9000, "to": 12000}} and cmp["current_number"] == 1
    assert al.governing_version(agr, "2026-04-01")["number"] == 1           # pending: version 1 still governs
    raises(409, al.propose, PLAN, agr, by=OFFEROR, terms={"service": "x", "price_cents": 1},
           effective_from="2026-03-01", today="2026-02-01")                    # one proposal at a time
    agr = al.decide(agr, 2, by=ACCEPTOR, accept=False, terms_hash_seen=None)
    assert al.governing_version(agr, "2026-04-01")["number"] == 1           # declined: still version 1


def test_an_accepted_change_governs_from_its_effective_date_only():
    agr = accepted(fresh())
    agr = al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 12000},
                     effective_from="2026-03-01", ends_on="2026-06-30", today="2026-02-01")
    agr = accepted(agr, 2)
    assert al.governing_version(agr, "2026-02-28")["number"] == 1           # approval and effect stay distinct
    assert al.governing_version(agr, "2026-03-01")["number"] == 2


def test_a_pending_proposal_never_extends_an_expired_agreement():
    agr = accepted(fresh())
    agr = al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9000},
                     effective_from="2026-08-01", ends_on="2026-12-31", today="2026-06-15")
    state = al.state_on(PLAN, agr, "2026-07-15")
    assert state["state"] == al.ENDED and state["pending_version"] == 2


def test_only_parties_propose_and_the_proposer_cannot_approve_their_own_change():
    agr = accepted(fresh())
    raises(403, al.propose, PLAN, agr, by=STRANGER, terms={"service": "x", "price_cents": 1},
           effective_from="2026-03-01", today="2026-02-01")
    agr = al.propose(PLAN, agr, by=ACCEPTOR, terms={"service": "Monthly trim", "price_cents": 8000},
                     effective_from="2026-03-01", ends_on="2026-06-30", today="2026-02-01")
    v2 = agr["versions"][1]
    raises(403, al.decide, agr, 2, by=ACCEPTOR, accept=True, terms_hash_seen=v2["terms_hash"])
    assert al.decide(agr, 2, by=OFFEROR, accept=True, terms_hash_seen=v2["terms_hash"])["versions"][1]["status"] \
        == al.ACCEPTED
    raises(409, al.withdraw, agr, 2, by=OFFEROR)                              # only its proposer withdraws it
    assert al.withdraw(agr, 2, by=ACCEPTOR)["versions"][1]["status"] == al.WITHDRAWN


@pytest.mark.parametrize("over", [{"terms": {"service": "x"}}, {"effective_from": "soon"},
                                  {"ends_on": "2025-01-01"}, {"continuation": "yearly"},
                                  {"continuation": "month_to_month", "ends_on": None},
                                  {"continuation": "month_to_month", "continuation_terms": {"price_cents": 1}},
                                  {"acceptor_ids": [OFFEROR]}, {"acceptor_ids": []}])
def test_what_a_version_must_carry(over):
    raises(422, fresh, **over)


def test_a_change_takes_effect_today_or_later():
    raises(422, al.propose, PLAN, accepted(fresh()), by=OFFEROR, terms={"service": "x", "price_cents": 1},
           effective_from="2026-01-15", today="2026-02-01")


# --- QR-104: ending soon, term then month-to-month ------------------------------------------------------

def test_a_fixed_term_is_ending_soon_inside_the_window_then_ends():
    agr = accepted(fresh())
    assert al.state_on(PLAN, agr, "2026-05-30")["state"] == al.ACTIVE
    assert al.state_on(PLAN, agr, "2026-06-01")["state"] == al.ENDING_SOON
    assert al.state_on(PLAN, agr, "2026-06-30")["state"] == al.ENDING_SOON
    assert al.state_on(PLAN, agr, "2026-07-01")["state"] == al.ENDED       # nothing continues by default


def test_an_accepted_continuation_is_scheduled_then_runs_month_to_month_without_a_new_signature():
    agr = accepted(fresh(continuation="month_to_month", continuation_terms={"price_cents": 9500, "notice_days": 30}))
    assert al.state_on(PLAN, agr, "2026-06-15")["state"] == al.CONTINUATION_SCHEDULED
    later = al.state_on(PLAN, agr, "2026-09-10")
    assert later["state"] == al.CONTINUING and later["version"] == 1
    assert later["period"] == {"starts_on": "2026-09-01", "ends_on": "2026-09-30"}


def test_ending_on_the_agreed_date_stops_the_continuation():
    agr = accepted(fresh(continuation="month_to_month", continuation_terms={"price_cents": 9500, "notice_days": 30}))
    raises(403, al.end_on_agreed_date, agr, by=STRANGER, today="2026-06-01")
    agr = al.end_on_agreed_date(agr, by=ACCEPTOR, today="2026-06-01")
    assert al.state_on(PLAN, agr, "2026-07-01")["state"] == al.ENDED


def test_renewing_is_a_new_accepted_version_unchanged_or_changed():
    agr = accepted(fresh())
    agr = al.propose(PLAN, agr, by=OFFEROR, terms={"service": "Monthly trim", "price_cents": 9000},
                     effective_from="2026-07-01", ends_on="2026-12-31", today="2026-06-10")
    assert al.compare(agr, 2, today="2026-06-10")["changed"] == {"ends_on": {"from": "2026-06-30",
                                                                             "to": "2026-12-31"}}
    agr = accepted(agr, 2)
    assert al.state_on(PLAN, agr, "2026-08-01")["state"] == al.ACTIVE


def test_month_periods_clamp_to_short_months():
    assert al._month_period(al.date(2026, 1, 31), al.date(2026, 2, 28)) == ("2026-01-31", "2026-02-27")
    assert al._month_period(al.date(2026, 1, 31), al.date(2026, 3, 5)) == ("2026-02-28", "2026-03-30")


# --- QR-106: agreed pause ------------------------------------------------------------------------------

def test_a_pause_states_each_effect_and_waits_for_the_other_party():
    agr = accepted(fresh())
    raises(422, al.propose_pause, PLAN, agr, by=OFFEROR, starts_on="2026-03-01", expected_return_on="2026-04-01",
           effects={"charges": "continue"}, today="2026-02-01")                # slot_held not stated
    agr = al.propose_pause(PLAN, agr, by=OFFEROR, starts_on="2026-03-01", expected_return_on="2026-04-01",
                           effects={"charges": "continue", "slot_held": True}, today="2026-02-01")
    pid = agr["pauses"][0]["id"]
    assert al.state_on(PLAN, agr, "2026-03-10")["state"] == al.ACTIVE      # proposed: no effect
    raises(403, al.decide_pause, agr, pid, by=OFFEROR, accept=True)
    agr = al.decide_pause(agr, pid, by=ACCEPTOR, accept=True)
    paused = al.state_on(PLAN, agr, "2026-03-10")
    assert paused["state"] == al.PAUSED and paused["underlying_state"] == al.ACTIVE
    assert paused["pause"]["effects"] == {"charges": "continue", "slot_held": True}


def test_a_pause_never_moves_the_end_date_unless_agreed_and_stays_until_its_return_is_recorded():
    agr = accepted(fresh())
    agr = al.propose_pause(PLAN, agr, by=OFFEROR, starts_on="2026-03-01", expected_return_on="2026-04-01",
                           effects={"charges": "continue", "slot_held": True}, today="2026-02-01")
    agr = al.decide_pause(agr, agr["pauses"][0]["id"], by=ACCEPTOR, accept=True)
    assert al.state_on(PLAN, agr, "2026-07-01")["state"] == al.ENDED       # end date unchanged
    still = al.state_on(PLAN, agr, "2026-04-05")
    assert still["state"] == al.PAUSED and still["pause"]["return_due"] is True
    raises(422, al.record_return, agr, agr["pauses"][0]["id"], by=ACCEPTOR, returned_on="2026-04-05", review="",
           today="2026-04-05")
    agr = al.record_return(agr, agr["pauses"][0]["id"], by=ACCEPTOR, returned_on="2026-04-05",
                           review="Sound again; slot confirmed", today="2026-04-05")
    assert al.state_on(PLAN, agr, "2026-04-06")["state"] == al.ACTIVE


def test_an_agreed_end_date_effect_moves_the_end_date_by_exactly_those_days():
    agr = accepted(fresh())
    agr = al.propose_pause(PLAN, agr, by=ACCEPTOR, starts_on="2026-03-01", expected_return_on="2026-03-15",
                           effects={"charges": "paused", "slot_held": False}, end_date_effect_days=14,
                           today="2026-02-01")
    agr = al.decide_pause(agr, agr["pauses"][0]["id"], by=OFFEROR, accept=True)
    assert al.state_on(PLAN, agr, "2026-07-10")["ends_on"] == "2026-07-14"
    raises(422, al.propose_pause, PLAN, agr, by=OFFEROR, starts_on="2026-05-01", expected_return_on="2026-05-10",
           effects={"charges": "x", "slot_held": True}, end_date_effect_days=True, today="2026-04-01")


def test_a_pause_needs_an_agreement_in_force_and_sensible_dates():
    agr = fresh()
    raises(409, al.propose_pause, PLAN, agr, by=OFFEROR, starts_on="2026-03-01", expected_return_on="2026-04-01",
           effects={"charges": "x", "slot_held": True}, today="2026-02-01")     # not accepted yet
    agr = accepted(agr)
    raises(422, al.propose_pause, PLAN, agr, by=OFFEROR, starts_on="2026-03-01", expected_return_on="2026-03-01",
           effects={"charges": "x", "slot_held": True}, today="2026-02-01")
    raises(409, al.propose_pause, PLAN, agr, by=OFFEROR, starts_on="2026-08-01", expected_return_on="2026-09-01",
           effects={"charges": "x", "slot_held": True}, today="2026-02-01")     # after it ended


# --- save -----------------------------------------------------------------------------------------------

def test_save_refuses_a_stale_write():
    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_alc_{uuid.uuid4().hex[:8]}"]
        try:
            agr = fresh()
            await db.plans.insert_one(dict(agr))
            first = await al.save(db, "plans", agr, accepted(agr))
            assert first["revision"] == 1 and first["versions"][0]["status"] == al.ACCEPTED
            with pytest.raises(HTTPException) as e:
                await al.save(db, "plans", agr, accepted(agr))                  # read before the first write
            assert e.value.status_code == 409
        finally:
            await client.drop_database(db.name)
            client.close()
    asyncio.run(run())
