"""FF-44-AC001: a final notice whose queue write was interrupted is recovered on the same subscription and period.

Reliability's qualification (5 Dec 2026, on 387cbbfb): a timeout between saving the ``final_notice`` stage and
queuing its notice left the subscription and barn at that stage with no notice, and the next two passes returned
early because the stage already matched (0 -> 0 -> 0). The fix (Finance proposal, same day): the write that first
moves a plan into ``final_notice`` also records a durable intent for that period; the notice key and the
"queued for the dispatcher" marker are written by ONE conditional update, fenced on the original subscription, its
exact ``dunning_started_at``, its stage and eligibility, and the queue slot as read; a later pass at the same stage
recovers a pending intent before it returns.

Every check reads what is stored (the subscription row, the barn, the queue, the dispatcher's history), never a
return value or a log line. The same synthetic subscription and period throughout: 32 to 34 days past due on a fixed
clock. The real dispatcher runs with an in-memory sender; Stripe is a stand-in that fails if called. In-memory only:
no database, network or delivery.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from tests.test_dunning_engine import _FakeDB, _sub_row, dispatcher, dunning  # noqa: F401

QUEUE = "dunning_final_notice"
PERIOD = "dunning_final_notice_period"
STATE = "dunning_final_notice_state"
START = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
STARTED = START.isoformat()
SUB = "sub_dunning_1"


# ---------------------------------------------------------------------------------------------------------------------
# The synthetic subscription, the pass, and what is stored
# ---------------------------------------------------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _no_provider(monkeypatch):
    """No Stripe key, and a Stripe client that fails if anything asks for it: these notice cases make no provider
    call and assess no fee (final notice comes before the fee's stage)."""
    monkeypatch.delenv("STRIPE_API_KEY", raising=False)

    def refuse(*_a, **_k):
        raise AssertionError("no provider call is expected in a final-notice case")

    monkeypatch.setattr(dunning, "stripe_client", refuse)


@pytest.fixture(autouse=True)
def _p01e_audit_store(monkeypatch):
    from audit_test_support import fake_audit_store
    fake_audit_store(monkeypatch)


def _world(**sub):
    """One barn plan, past due since START and at warning, filed on its barn; one barn at warning."""
    db = _FakeDB()
    db.subscriptions.rows.append(_sub_row(**{"dunning_stage": dunning.STAGE_WARNING, "dunning_started_at": STARTED,
                                             "pending_emails": [], **sub}))
    db.barns.rows.append({"id": "barn-dunning-1", "status": "active", "dunning_stage": dunning.STAGE_WARNING,
                          "dunning_restricted": False})
    db.users.rows[0].update({"email": "owner@example.invalid", "full_name": "Synthetic Owner"})
    return db


def _pass(db, day, status="past_due"):
    """One scheduled pass for the subscription, as the tick makes it (with the row's stored status), on a fixed
    clock. A pass that fails is recorded as failed (the loop logs and goes on); what it left stored is what the next
    pass finds."""
    try:
        asyncio.run(dunning.sync_dunning_state(db, subscription_id=SUB, status=status,
                                               now=START + timedelta(days=day)))
        return "ok"
    except TimeoutError:
        return "failed"


def _row(db):
    return next(row for row in db.subscriptions.rows if row.get("stripe_subscription_id") == SUB)


def _stored(db):
    row, barn = _row(db), db.barns.rows[0]
    return {"stage": row.get("dunning_stage"), "barn": barn.get("dunning_stage"),
            "queued": list(row.get("pending_emails") or []).count(QUEUE), "state": row.get(STATE),
            "period": row.get(PERIOD), "started": row.get("dunning_started_at")}


def _no_money(db):
    """No fee reserved, recorded or itemized, and nothing restricted, in a final-notice case."""
    row, barn = _row(db), db.barns.rows[0]
    assert not row.get("dunning_fee_assessing") and not row.get("dunning_fee_cents")
    assert not row.get("dunning_fee_invoice_item_id") and not row.get("dunning_fee_paid_at")
    assert not barn.get("dunning_restricted") and not row.get("dunning_ended_owing")


def _adds_the_notice(update):
    return ((update or {}).get("$addToSet") or {}).get("pending_emails") == QUEUE


def _moves_to_final_notice(update):
    return ((update or {}).get("$set") or {}).get("dunning_stage") == dunning.STAGE_FINAL_NOTICE


def _interrupt(db, monkeypatch, which, *, commit, collection="subscriptions"):
    """The first write ``which`` picks out fails with a timeout: before it is applied, or (``commit``) after it was
    applied, with its acknowledgement lost. Returns the list of writes it picked out."""
    target = getattr(db, collection)
    real, seen = target.update_one, []

    async def update_one(query, update, upsert=False):
        if which(update):
            seen.append(update)
            if len(seen) == 1:
                if commit:
                    await real(query, update, upsert=upsert)
                raise TimeoutError("interrupted")
        return await real(query, update, upsert=upsert)

    monkeypatch.setattr(target, "update_one", update_one)
    return seen


def _committed_notice_writes(db, monkeypatch):
    """Counts the notice writes that were applied (matched), whoever made them."""
    real, applied = db.subscriptions.update_one, []

    async def update_one(query, update, upsert=False):
        result = await real(query, update, upsert=upsert)
        if _adds_the_notice(update) and result.matched_count:
            applied.append(update)
        return result

    monkeypatch.setattr(db.subscriptions, "update_one", update_one)
    return applied


def _dispatch(db, sent):
    async def send(**kwargs):
        sent.append(kwargs)
        # A real send's answer: since FF-29-R007 PR 2, "dev_logged" reached nobody and is recorded as such.
        return {"status": "sent", "id": f"msg-{len(sent)}", "dev": False}
    return asyncio.run(dispatcher.run_subscription_email_pass(db, {"send": send}, now=START + timedelta(days=32)))


# ---------------------------------------------------------------------------------------------------------------------
# The missing notice, recovered
# ---------------------------------------------------------------------------------------------------------------------
def test_a_final_notice_interrupted_before_its_queue_write_is_queued_by_the_next_pass(monkeypatch):
    """The qualification's failing arm: 0 -> 0 -> 0 before the fix, 0 -> 1 -> 1 after it, on the same subscription,
    barn and period, with the intent stored by the pass that reached final notice."""
    db = _world()
    _interrupt(db, monkeypatch, _adds_the_notice, commit=False)
    assert _pass(db, 32) == "failed"
    after_one = _stored(db)
    assert (after_one["stage"], after_one["barn"], after_one["queued"]) == ("final_notice", "final_notice", 0)
    assert _pass(db, 33) == "ok"
    assert _stored(db)["queued"] == 1
    assert _pass(db, 34) == "ok"
    final = _stored(db)
    assert (final["stage"], final["barn"], final["queued"]) == ("final_notice", "final_notice", 1)
    # The durable record: written with the stage, for this period, and marked queued in the notice's own write.
    assert (after_one["state"], after_one["period"]) == ("pending", STARTED)
    assert (final["state"], final["period"], final["started"]) == ("queued", STARTED, STARTED)
    _no_money(db)


def test_a_notice_write_that_committed_with_its_acknowledgement_lost_is_not_queued_again(monkeypatch):
    """The write landed; the worker never heard. The key and the queued marker landed together, so the next two
    passes see an occurrence already handed off and add nothing."""
    db = _world()
    _interrupt(db, monkeypatch, _adds_the_notice, commit=True)
    applied = _committed_notice_writes(db, monkeypatch)
    assert _pass(db, 32) == "failed"
    assert (_stored(db)["queued"], _stored(db)["state"]) == (1, "queued")
    assert _pass(db, 33) == _pass(db, 34) == "ok"
    assert (_stored(db)["queued"], _stored(db)["state"]) == (1, "queued")
    assert applied == []          # nothing after the lost acknowledgement wrote the notice again
    _no_money(db)


@pytest.mark.parametrize("first_pass", ["healthy", "acknowledgement lost"])
def test_a_notice_the_dispatcher_consumed_is_never_queued_again(monkeypatch, first_pass):
    """The dispatcher sends the notice and removes its key before the next tick. The queue is empty after that, and
    the period's handoff marker stays, so no later pass queues the same occurrence again."""
    db = _world()
    if first_pass == "acknowledgement lost":
        _interrupt(db, monkeypatch, _adds_the_notice, commit=True)
    _pass(db, 32)
    sent = []
    _dispatch(db, sent)
    assert [mail["template"] for mail in sent] == [QUEUE]
    assert _stored(db)["queued"] == 0
    assert _pass(db, 33) == _pass(db, 34) == "ok"
    assert (_stored(db)["queued"], _stored(db)["state"], _stored(db)["period"]) == (0, "queued", STARTED)
    _dispatch(db, sent)
    assert len(sent) == 1
    log = [entry for entry in db.subscription_email_log.rows if entry.get("event_key") == QUEUE]
    assert [entry["status"] for entry in log] == ["sent"]
    _no_money(db)


def test_a_barn_an_interrupted_pass_left_behind_is_brought_up_before_the_notice_is_queued(monkeypatch):
    """The pass stopped between saving the stage and stamping the barn. The next pass brings the barn's mirror up
    to final notice, by the same stamp, before it queues the notice."""
    db = _world()
    _interrupt(db, monkeypatch, lambda update: True, commit=False, collection="barns")
    assert _pass(db, 32) == "failed"
    after_one = _stored(db)
    assert (after_one["stage"], after_one["barn"], after_one["queued"]) == ("final_notice", "warning", 0)
    assert _pass(db, 33) == "ok"
    final = _stored(db)
    assert (final["barn"], final["queued"], final["state"]) == ("final_notice", 1, "queued")
    _no_money(db)


# ---------------------------------------------------------------------------------------------------------------------
# The original controls
# ---------------------------------------------------------------------------------------------------------------------
def test_a_healthy_pass_queues_one_notice_and_later_passes_none(monkeypatch):
    db = _world()
    applied = _committed_notice_writes(db, monkeypatch)
    counts = []
    for day in (32, 33, 34):
        assert _pass(db, day) == "ok"
        counts.append(_stored(db)["queued"])
    assert counts == [1, 1, 1] and len(applied) == 1
    assert (_stored(db)["stage"], _stored(db)["barn"], _stored(db)["state"]) == ("final_notice", "final_notice", "queued")
    _no_money(db)


def test_a_pass_that_failed_before_its_scan_is_made_up_by_the_next(monkeypatch):
    db = _world()
    real, calls = db.subscriptions.find_one, []

    async def find_one(query, projection=None):
        calls.append(query)
        if len(calls) == 1:
            raise TimeoutError("interrupted before the scan")
        return await real(query, projection)

    monkeypatch.setattr(db.subscriptions, "find_one", find_one)
    counts = []
    for day in (32, 33, 34):
        _pass(db, day)
        counts.append((_stored(db)["stage"], _stored(db)["queued"]))
    assert counts == [("warning", 0), ("final_notice", 1), ("final_notice", 1)]
    _no_money(db)


# ---------------------------------------------------------------------------------------------------------------------
# Stale work, competing workers, an occupied slot
# ---------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("meanwhile", ["settled", "a newer period"])
def test_a_stale_worker_queues_nothing_for_a_settled_row_or_a_newer_period(monkeypatch, meanwhile):
    """The intent is pending; the next pass reads the row, and before its notice write lands the debt is settled
    (stage none, period cleared) or a newer period has started. The write is fenced on the original period and
    stage, so it changes nothing, and the old notice is never queued."""
    db = _world()
    _interrupt(db, monkeypatch, _adds_the_notice, commit=False)
    _pass(db, 32)
    assert _stored(db)["state"] == "pending"
    real, attempted = db.subscriptions.update_one, []
    newer = (START + timedelta(days=40)).isoformat()

    async def update_one(query, update, upsert=False):
        if _adds_the_notice(update) and not attempted:
            attempted.append(update)
            row = _row(db)
            if meanwhile == "settled":
                row.update(status="active", dunning_stage=dunning.STAGE_NONE, dunning_started_at=None)
            else:
                row.update(dunning_stage=dunning.STAGE_WARNING, dunning_started_at=newer)
        return await real(query, update, upsert=upsert)

    monkeypatch.setattr(db.subscriptions, "update_one", update_one)
    _pass(db, 33)
    assert attempted, "the next pass tried to recover the notice"
    stored = _stored(db)
    assert stored["queued"] == 0 and stored["state"] != "queued"
    assert stored["started"] == (None if meanwhile == "settled" else newer)
    _no_money(db)


@pytest.mark.parametrize("plan", ["a personal plan", "the barn's own plan, after the first one's lease",
                                  "the barn's own plan, within the first one's lease"])
def test_two_workers_recovering_the_same_intent_hand_off_one_notice(monkeypatch, plan):
    """Two passes recover the same pending intent at once: the second worker runs whole between the first worker's
    read and its notice write. Exactly one notice write applies. A personal plan has no barn mirror, so both workers
    reach the handoff and its conditional write lets one through. The barn's own plan is stamped under an exclusive
    mark (the lead's FF-44 round, 5 Dec 2026): a second worker past the first one's lease takes the mark over and
    hands off, and the first one's handoff, bound to its own mark, applies nothing; one within the lease yields before
    stamping and never reaches a handoff of its own."""
    personal = plan == "a personal plan"
    within = plan.endswith("within the first one's lease")
    db = _world(**({"dunning_billing_decided_at": STARTED, "dunning_billing_barn_id": None} if personal else {}))
    _interrupt(db, monkeypatch, _adds_the_notice, commit=False)
    _pass(db, 32)
    applied = _committed_notice_writes(db, monkeypatch)
    real, attempted = db.subscriptions.update_one, []

    async def update_one(query, update, upsert=False):
        if _adds_the_notice(update):
            attempted.append(update)
            if len(attempted) == 1:
                # The other worker, whole, after this one read the row and before its write lands. It runs in a
                # thread of its own (this worker's event loop is waiting here).
                _run_in_thread(lambda: _sync(db, START + timedelta(days=33, minutes=0 if within else 11)))
        return await real(query, update, upsert=upsert)

    monkeypatch.setattr(db.subscriptions, "update_one", update_one)
    assert _pass(db, 33) == "ok"
    assert len(attempted) == (1 if within else 2) and len(applied) == 1
    assert (_stored(db)["queued"], _stored(db)["state"]) == (1, "queued")
    assert _row(db).get("dunning_final_notice_mirror") is None


def _run_in_thread(fn):
    """A nested ``asyncio.run`` needs a thread of its own: the second worker runs while the first one's loop waits."""
    import threading
    errors = []

    def target():
        try:
            fn()
        except BaseException as error:  # pragma: no cover - surfaced below
            errors.append(error)

    thread = threading.Thread(target=target)
    thread.start()
    thread.join()
    if errors:
        raise errors[0]


def test_a_slot_already_holding_a_final_notice_is_held_not_reused(monkeypatch):
    """The queue already holds a final-notice key the period's intent did not write (an earlier period's, not yet
    dispatched, or one written before this change). Nothing binds it to this period, so it is left exactly as it is
    and the new intent is held for scoped reconciliation, never marked queued."""
    db = _world(pending_emails=[QUEUE])
    for day in (32, 33, 34):
        assert _pass(db, day) == "ok"
    stored = _stored(db)
    assert (_row(db)["pending_emails"], stored["state"], stored["period"]) == ([QUEUE], "held", STARTED)
    _no_money(db)


def test_a_transition_raced_by_recovery_records_no_intent_and_queues_nothing(monkeypatch):
    """The pass read the row at warning; before its stage write lands the plan is paid (status active, stage none,
    period cleared). The stage write is fenced on the stage, period and status it read, so a stale worker cannot
    put the recovered row back at final notice or mint an intent for it."""
    db = _world()
    real, attempted = db.subscriptions.update_one, []

    async def update_one(query, update, upsert=False):
        if _moves_to_final_notice(update) and not attempted:
            attempted.append(update)
            _row(db).update(status="active", dunning_stage=dunning.STAGE_NONE, dunning_started_at=None)
        return await real(query, update, upsert=upsert)

    monkeypatch.setattr(db.subscriptions, "update_one", update_one)
    _pass(db, 32)
    assert attempted
    stored = _stored(db)
    assert (stored["stage"], stored["queued"], stored["state"], stored["started"]) == ("none", 0, None, None)
    assert db.barns.rows[0]["dunning_stage"] == dunning.STAGE_WARNING
    _no_money(db)


# ---------------------------------------------------------------------------------------------------------------------
# What stays as it was
# ---------------------------------------------------------------------------------------------------------------------
def test_a_historical_final_notice_row_without_an_intent_is_left_as_it_was(monkeypatch):
    """A row that reached final notice before this change has no intent. Its empty queue alone says nothing (the
    dispatcher removes keys it has handled), so no pass queues anything for it and its history stays as it was."""
    db = _world(dunning_stage=dunning.STAGE_FINAL_NOTICE)
    db.barns.rows[0]["dunning_stage"] = dunning.STAGE_FINAL_NOTICE
    history = {"subscription_id": SUB, "event_key": QUEUE, "status": "sent", "attempt": 1}
    db.subscription_email_log.rows.append(dict(history))
    before = dict(_row(db))
    for day in (32, 33, 34):
        assert _pass(db, day) == "ok"
    assert _row(db) == before
    assert db.subscription_email_log.rows == [history]


def test_a_store_plan_and_an_unrelated_subscription_are_untouched(monkeypatch):
    db = _world()
    store = _sub_row(id="store_1", stripe_subscription_id=None, billing_provider="apple", status="past_due",
                     dunning_stage=dunning.STAGE_FINAL_NOTICE, pending_emails=[])
    other = _sub_row(stripe_subscription_id="sub_other", barn_id="barn-other", status="active", pending_emails=[])
    db.subscriptions.rows.extend([store, other])
    snapshot = [dict(store), dict(other)]
    assert _pass(db, 32) == "ok"
    asyncio.run(dunning.sync_dunning_state(db, subscription_id="store_1", status="past_due",
                                           now=START + timedelta(days=33)))
    assert [dict(store), dict(other)] == snapshot
    assert _stored(db)["queued"] == 1


# ---------------------------------------------------------------------------------------------------------------------
# What only one fence or check stops (each found by a mutant that survived the tests above)
# ---------------------------------------------------------------------------------------------------------------------
def _interrupted_at_final_notice(monkeypatch):
    db = _world()
    _interrupt(db, monkeypatch, _adds_the_notice, commit=False)
    assert _pass(db, 32) == "failed"
    assert (_stored(db)["stage"], _stored(db)["state"], _stored(db)["queued"]) == ("final_notice", "pending", 0)
    return db


def test_a_stale_past_due_event_after_a_cancel_queues_nothing(monkeypatch):
    """The cancel webhook has stored the end (status canceled) and not yet judged the debt (it is not yet marked
    ended owing, and may be settled instead). A stale "past due" event arrives in between. The row is no longer
    delinquent, so its pending notice is not handed off; the period and stage alone would not have stopped it."""
    db = _interrupted_at_final_notice(monkeypatch)
    _row(db)["status"] = "canceled"
    asyncio.run(dunning.sync_dunning_state(db, subscription_id=SUB, status="past_due",
                                           now=START + timedelta(days=33)))
    stored = _stored(db)
    assert (stored["queued"], stored["state"]) == (0, "pending")
    _no_money(db)


def test_a_later_stage_reached_between_read_and_write_queues_no_final_notice(monkeypatch):
    """Two passes overlap at the day-45 boundary: this one read the row at final notice, and before its notice
    write lands the other has moved the same period to suspended. The final notice is not sent after it."""
    db = _interrupted_at_final_notice(monkeypatch)
    real, attempted = db.subscriptions.update_one, []

    async def update_one(query, update, upsert=False):
        if _adds_the_notice(update) and not attempted:
            attempted.append(update)
            _row(db)["dunning_stage"] = dunning.STAGE_SUSPENDED      # same period, a later stage
        return await real(query, update, upsert=upsert)

    monkeypatch.setattr(db.subscriptions, "update_one", update_one)
    _pass(db, 33)
    assert attempted
    stored = _stored(db)
    assert (stored["queued"], stored["state"], stored["started"]) == (0, "pending", STARTED)


def test_a_final_notice_key_another_writer_adds_between_read_and_write_is_held_not_claimed(monkeypatch):
    """Mid-deploy, a worker without this change adds the final-notice key on its own between this worker's read and
    its write. This worker's write was fenced on the queue as read, so it does not claim that key as its handoff;
    the next pass finds a key the intent did not write, and holds the intent."""
    db = _interrupted_at_final_notice(monkeypatch)
    real, attempted = db.subscriptions.update_one, []

    async def update_one(query, update, upsert=False):
        if _adds_the_notice(update) and not attempted:
            attempted.append(update)
            _row(db)["pending_emails"] = [*_row(db)["pending_emails"], QUEUE]   # the other writer's key
        return await real(query, update, upsert=upsert)

    monkeypatch.setattr(db.subscriptions, "update_one", update_one)
    _pass(db, 33)
    assert attempted and (_stored(db)["queued"], _stored(db)["state"]) == (1, "pending")
    _pass(db, 34)
    assert (_row(db)["pending_emails"], _stored(db)["state"]) == ([QUEUE], "held")


@pytest.mark.parametrize("plan", ["the barn's own plan", "a personal plan"])
def test_a_notice_another_worker_queued_and_the_dispatcher_consumed_is_not_queued_again(monkeypatch, plan):
    """This worker read the pending intent. Before its write lands, another worker hands the notice off and the
    dispatcher sends it and removes the key: the queue is empty again, exactly as this worker read it. Only the
    intent, no longer pending, stops a second notice. (For the barn's own plan the other worker comes after this
    one's lease: within it, it would yield to this worker's exclusive mark.)"""
    personal = plan == "a personal plan"
    db = _interrupted_at_final_notice(monkeypatch)
    if personal:
        _row(db).update(dunning_billing_decided_at=STARTED, dunning_billing_barn_id=None)
    sent, real, attempted = [], db.subscriptions.update_one, []

    async def update_one(query, update, upsert=False):
        if _adds_the_notice(update):
            attempted.append(update)
            if len(attempted) == 1:
                _run_in_thread(lambda: (_sync(db, START + timedelta(days=33, minutes=11)), _dispatch(db, sent)))
        return await real(query, update, upsert=upsert)

    monkeypatch.setattr(db.subscriptions, "update_one", update_one)
    assert _pass(db, 33) == "ok"
    assert len(attempted) == 2 and len(sent) == 1
    assert (_stored(db)["queued"], _stored(db)["state"]) == (0, "queued")
    _dispatch(db, sent)
    assert len(sent) == 1


# ---------------------------------------------------------------------------------------------------------------------
# Round two (Finance QA and the acting lead, 5 Dec 2026): a pass works only on the period it started from, and a
# subscription that settles or moves on around recovery's barn stamp leaves the barn true
# ---------------------------------------------------------------------------------------------------------------------
PERIOD_B = (START + timedelta(days=40)).isoformat()
DAY_B = 40 + 32          # 32 days into period B: final notice again


def _period_b_reached_final_notice(db):
    """Period B as its own pass leaves it: the plan was paid, fell behind again from START + 40 days, and reached
    final notice (its stage write and barn stamp landed) with its notice not yet queued. Fully eligible and pending."""
    _row(db).update({"status": "past_due", "dunning_stage": dunning.STAGE_FINAL_NOTICE,
                     "dunning_started_at": PERIOD_B, PERIOD: PERIOD_B, STATE: "pending", "pending_emails": []})
    db.barns.rows[0].update(dunning_stage=dunning.STAGE_FINAL_NOTICE, dunning_restricted=False)


@pytest.mark.parametrize("a_pass", ["its first transition", "its recovery"])
def test_an_older_period_pass_never_hands_off_a_newer_periods_intent(monkeypatch, a_pass):
    """A period A pass reaches the notice handoff; just before the handoff's first read, the same subscription is
    at a fully eligible, pending period B. The A pass leaves B's intent, queue and barn as they are; B's own pass
    then queues B's notice once, and a repeat of it changes nothing."""
    db = _world()
    day = 32
    if a_pass == "its recovery":
        _interrupt(db, monkeypatch, _adds_the_notice, commit=False)
        assert _pass(db, 32) == "failed" and _stored(db)["state"] == "pending"
        day = 33
    real, swapped = dunning._hand_off_final_notice, []

    async def hand_off(*args, **kwargs):
        if not swapped:
            swapped.append(1)
            _period_b_reached_final_notice(db)
        return await real(*args, **kwargs)

    monkeypatch.setattr(dunning, "_hand_off_final_notice", hand_off)
    _pass(db, day)
    assert swapped, "the A pass reached the handoff"
    stored = _stored(db)
    assert (stored["state"], stored["period"], stored["started"], stored["queued"], stored["barn"]) == (
        "pending", PERIOD_B, PERIOD_B, 0, "final_notice")
    assert _row(db)["pending_emails"] == [] and not db.barns.rows[0].get("dunning_restricted")
    monkeypatch.setattr(dunning, "_hand_off_final_notice", real)
    applied = _committed_notice_writes(db, monkeypatch)
    assert _pass(db, DAY_B) == "ok"
    assert (_stored(db)["queued"], _stored(db)["state"], _stored(db)["period"]) == (1, "queued", PERIOD_B)
    assert _pass(db, DAY_B + 1) == "ok"
    assert (_stored(db)["queued"], _stored(db)["state"], len(applied)) == (1, "queued", 1)
    _no_money(db)


def _meanwhile(db, change):
    """The same subscription, changed by its own real paths while recovery is stamping the barn. The webhook stores
    the subscription's new status, then syncs its dunning."""
    if change in ("paid", "a newer period"):
        _row(db)["status"] = "active"
        asyncio.run(dunning.sync_dunning_state(db, subscription_id=SUB, status="active",
                                               now=START + timedelta(days=33)))
    if change == "a newer period":
        _row(db)["status"] = "past_due"
        asyncio.run(dunning.sync_dunning_state(db, subscription_id=SUB, status="past_due",
                                               now=START + timedelta(days=40)))
    if change == "an ended debt settled":
        assert asyncio.run(dunning._settle(db, dict(_row(db)), (START + timedelta(days=33)).isoformat()))


@pytest.mark.parametrize("change, barn_after", [
    ("paid", ("none", False)), ("a newer period", ("warning", False)), ("an ended debt settled", ("none", False))])
def test_a_subscription_that_settles_or_moves_on_around_the_recovery_stamp_leaves_the_barn_true(
        monkeypatch, change, barn_after):
    """The pass that reached final notice stopped before stamping the barn; the next pass recovers the notice and
    stamps the barn first. Around that stamp the same subscription is paid, starts a newer period, or (ended
    owing) has its debt settled, each by its own real path, which writes the barn as it should be. The barn ends
    as that path left it, by the same lift or stamp the transition path uses, and no notice is queued."""
    ended = change == "an ended debt settled"
    status = "canceled" if ended else "past_due"
    db = _world(**({"status": "canceled", "dunning_ended_owing": True} if ended else {}))
    _interrupt(db, monkeypatch, lambda update: True, commit=False, collection="barns")
    assert _pass(db, 32, status=status) == "failed"
    assert (_stored(db)["stage"], _stored(db)["barn"], _stored(db)["state"]) == ("final_notice", "warning", "pending")
    real, hooked = db.barns.update_one, []

    async def barn_write(query, update, upsert=False):
        if not hooked:
            hooked.append(1)
            _run_in_thread(lambda: _meanwhile(db, change))   # lands before this pass's stamp is written
        return await real(query, update, upsert=upsert)

    monkeypatch.setattr(db.barns, "update_one", barn_write)
    _pass(db, 33, status=status)
    assert hooked, "recovery stamped the barn"
    barn = db.barns.rows[0]
    assert (barn.get("dunning_stage"), bool(barn.get("dunning_restricted"))) == barn_after
    assert _stored(db)["queued"] == 0 and _stored(db)["state"] != "queued"
    assert not _row(db).get("dunning_fee_assessing") and not _row(db).get("dunning_fee_invoice_item_id")


def test_a_notice_waits_while_the_barn_could_not_be_brought_up(monkeypatch):
    """Recovery's stamp could not land (``_stamp_barn`` gives up after its attempts when other writers keep
    changing the barn). The notice is not queued over a barn still behind; the next pass brings it up and queues."""
    db = _world()
    _interrupt(db, monkeypatch, lambda update: True, commit=False, collection="barns")
    assert _pass(db, 32) == "failed"
    real = dunning._stamp_barn

    async def could_not_land(*_a, **_k):
        return False

    monkeypatch.setattr(dunning, "_stamp_barn", could_not_land)
    assert _pass(db, 33) == "ok"
    assert (_stored(db)["barn"], _stored(db)["queued"], _stored(db)["state"]) == ("warning", 0, "pending")
    monkeypatch.setattr(dunning, "_stamp_barn", real)
    assert _pass(db, 34) == "ok"
    assert (_stored(db)["barn"], _stored(db)["queued"], _stored(db)["state"]) == ("final_notice", 1, "queued")


def test_a_paid_plan_never_has_its_barn_stamped_by_a_recovery_that_started_after_the_payment(monkeypatch):
    """This pass read the pending intent; before its recovery begins, the plan is paid and its barn lifted. Recovery
    reads its own period first and finds nothing to recover, so the barn is never stamped final notice again, not
    even for a moment."""
    db = _world()
    _interrupt(db, monkeypatch, lambda update: True, commit=False, collection="barns")
    assert _pass(db, 32) == "failed"
    real_recover, real_write, stamped = dunning._recover_final_notice, db.barns.update_one, []

    async def paid_first(*args, **kwargs):
        _run_in_thread(lambda: _meanwhile(db, "paid"))
        return await real_recover(*args, **kwargs)

    async def barn_write(query, update, upsert=False):
        if ((update or {}).get("$set") or {}).get("dunning_stage") == dunning.STAGE_FINAL_NOTICE:
            stamped.append(update)
        return await real_write(query, update, upsert=upsert)

    monkeypatch.setattr(dunning, "_recover_final_notice", paid_first)
    monkeypatch.setattr(db.barns, "update_one", barn_write)
    _pass(db, 33)
    assert stamped == []
    assert (_stored(db)["barn"], _stored(db)["queued"]) == ("none", 0)


def test_a_settled_ended_debts_lift_after_a_stale_stamp_stays_owed_until_it_is_made(monkeypatch):
    """The ended debt is settled around recovery's stamp, and putting the barn right then fails once. The lift is
    marked owed first, as the transition path marks it, so the tick's owed-lift pass makes it later; the barn is
    not left at final notice with nothing owing its lift."""
    db = _world(status="canceled", dunning_ended_owing=True)
    _interrupt(db, monkeypatch, lambda update: True, commit=False, collection="barns")
    assert _pass(db, 32, status="canceled") == "failed"
    real, state = db.barns.update_one, {"settled": False, "stamped": False, "failed": False}

    async def barn_write(query, update, upsert=False):
        stage = ((update or {}).get("$set") or {}).get("dunning_stage")
        if _stamps_final_notice(update) and not state["settled"]:
            state["settled"] = True
            # The settle and its own lift run whole, before this pass's stamp (the settle's lift succeeds).
            _run_in_thread(lambda: _meanwhile(db, "an ended debt settled"))
        elif stage == dunning.STAGE_NONE and state["stamped"] and not state["failed"]:
            state["failed"] = True     # the first lift after this pass's stale stamp landed is interrupted
            raise TimeoutError("the lift after the stale stamp is interrupted")
        written = await real(query, update, upsert=upsert)
        if stage == dunning.STAGE_FINAL_NOTICE and written.matched_count:
            state["stamped"] = True
        return written

    monkeypatch.setattr(db.barns, "update_one", barn_write)
    assert _pass(db, 33, status="canceled") == "failed"
    assert state["failed"] and _row(db).get("dunning_lift_pending") is True
    assert asyncio.run(dunning._lift_owed(db, SUB, raise_errors=False)) is True      # the tick's owed-lift pass
    barn = db.barns.rows[0]
    assert (barn.get("dunning_stage"), bool(barn.get("dunning_restricted"))) == ("none", False)
    assert not _row(db).get("dunning_lift_pending") and _stored(db)["queued"] == 0


# ---------------------------------------------------------------------------------------------------------------------
# Round three (independent Finance HOLD and the acting lead, 5 Dec 2026): the mirror the notice stands on. A pass works
# only on the billing account it read; a notice is handed off only over a barn mirror a fresh read confirms; and a
# final-notice stamp left behind by a subscription that moved on is put right, durably, by whoever comes next.
# ---------------------------------------------------------------------------------------------------------------------
MIRROR = "dunning_final_notice_mirror"
OLD_BARN = "barn-dunning-1"
NEW_BARN = "barn-new-1"


def _barn(db, barn_id=OLD_BARN):
    return next((barn for barn in db.barns.rows if barn.get("id") == barn_id), None)


def _mirror(barn):
    """What a barn shows: its stage (none when it has no mirror at all) and whether it is restricted."""
    return ((barn or {}).get("dunning_stage") or dunning.STAGE_NONE, bool((barn or {}).get("dunning_restricted")))


def _transfer(db):
    """The ordinary barn-plan move (core.barn_plan), as far as dunning sees it, inside one delinquency period: the old
    account's mirrors go to the new barn and leave the account, and the row left on the account holds the new barn
    from then on (#960 R1). The period, stage and intent of the row are untouched."""
    old = _barn(db)
    moved = {key: old.pop(key) for key in ("dunning_stage", "dunning_restricted", "dunning_read_only") if key in old}
    db.barns.rows.append({"id": NEW_BARN, "status": "active", **moved})
    _row(db)[dunning.HOLDS_BARN_FIELD] = NEW_BARN


def _stamps_final_notice(update):
    return ((update or {}).get("$set") or {}).get("dunning_stage") == dunning.STAGE_FINAL_NOTICE


@pytest.mark.parametrize("a_pass", ["its first transition", "its recovery"])
@pytest.mark.parametrize("moment", ["before its barn stamp", "before its handoff"])
def test_a_transfer_in_the_same_period_leaves_the_old_pass_neutral_and_the_new_owner_hands_off_once(
        monkeypatch, a_pass, moment):
    """The plan moves to a new barn in the middle of a pass: its restriction goes with it, the period stays. The pass
    that read the old account hands nothing off and leaves both accounts as the move left them (the old one with
    nothing, the new one with what moved); the next pass, the new account's, brings it to final notice and queues
    the notice once; a repeat changes nothing."""
    db = _world()
    day = 32
    if a_pass == "its recovery":
        _interrupt(db, monkeypatch, lambda update: True, commit=False, collection="barns")
        assert _pass(db, 32) == "failed" and _stored(db)["state"] == "pending"
        day = 33
    moved = []
    collection, which = (("barns", _stamps_final_notice) if moment == "before its barn stamp"
                         else ("subscriptions", _adds_the_notice))
    target = getattr(db, collection)
    real = target.update_one

    async def update_one(query, update, upsert=False):
        if which(update) and not moved:
            moved.append(1)
            _transfer(db)
        return await real(query, update, upsert=upsert)

    monkeypatch.setattr(target, "update_one", update_one)
    _pass(db, day)
    assert moved, "the plan moved during the pass"
    assert _mirror(_barn(db)) == ("none", False)
    assert _mirror(_barn(db, NEW_BARN)) == (
        ("warning", False) if moment == "before its barn stamp" else ("final_notice", False))
    assert (_stored(db)["queued"], _stored(db)["state"], _stored(db)["period"]) == (0, "pending", STARTED)
    applied = _committed_notice_writes(db, monkeypatch)
    assert _pass(db, day + 1) == "ok"
    assert (_stored(db)["queued"], _stored(db)["state"]) == (1, "queued")
    assert (_mirror(_barn(db)), _mirror(_barn(db, NEW_BARN))) == (("none", False), ("final_notice", False))
    assert _pass(db, day + 2) == "ok"
    assert (_stored(db)["queued"], len(applied)) == (1, 1)
    assert _row(db).get(MIRROR) is None
    _no_money(db)


async def _could_not_land(*_a, **_k):
    return False


def test_a_first_transition_whose_barn_stamp_did_not_land_leaves_its_notice_pending(monkeypatch):
    """The first pass into final notice could not write the barn (every compare-and-set lost). Its notice is not
    queued over a barn still at warning; the next pass brings the barn up and queues it."""
    db = _world()
    real = dunning._stamp_barn
    monkeypatch.setattr(dunning, "_stamp_barn", _could_not_land)
    assert _pass(db, 32) == "ok"
    assert (_stored(db)["stage"], _stored(db)["barn"], _stored(db)["queued"], _stored(db)["state"]) == (
        "final_notice", "warning", 0, "pending")
    monkeypatch.setattr(dunning, "_stamp_barn", real)
    assert _pass(db, 33) == "ok"
    assert (_stored(db)["barn"], _stored(db)["queued"], _stored(db)["state"]) == ("final_notice", 1, "queued")


def test_a_same_stage_pass_with_another_field_to_write_queues_only_over_a_confirmed_barn(monkeypatch):
    """At final notice with its notice pending and its barn behind, the next pass also has the read-only flag to
    write (the switch went on). Its barn stamp does not land, so the notice waits; the pass after that queues it."""
    db = _world()
    _interrupt(db, monkeypatch, lambda update: True, commit=False, collection="barns")
    assert _pass(db, 32) == "failed"
    monkeypatch.setattr(dunning, "read_only_enabled", lambda: True)
    real = dunning._stamp_barn
    monkeypatch.setattr(dunning, "_stamp_barn", _could_not_land)
    assert _pass(db, 33) == "ok"
    assert _row(db)["dunning_read_only"] is True          # the other field was written
    assert (_stored(db)["barn"], _stored(db)["queued"], _stored(db)["state"]) == ("warning", 0, "pending")
    monkeypatch.setattr(dunning, "_stamp_barn", real)
    assert _pass(db, 34) == "ok"
    assert (_stored(db)["barn"], _stored(db)["queued"], _stored(db)["state"]) == ("final_notice", 1, "queued")


@pytest.mark.parametrize("a_pass", ["its first transition", "its recovery"])
def test_a_notice_whose_billing_barn_row_is_missing_stays_pending(monkeypatch, a_pass):
    """The plan bills a barn whose row cannot be read. Nothing confirms its mirror, so the notice stays pending. The
    pass that waits leaves no mark behind (its read after the stamp found the notice still pending, so nothing it
    stamped can outlast a later change), and the tick's correction pass changes nothing."""
    db = _world()
    day = 32
    if a_pass == "its recovery":
        _interrupt(db, monkeypatch, _adds_the_notice, commit=False)
        assert _pass(db, 32) == "failed"
        day = 33
    db.barns.rows.clear()
    assert _pass(db, day) == "ok" and _pass(db, day + 1) == "ok"
    assert (_row(db)["dunning_stage"], _stored_queue(db), _row(db)[STATE]) == ("final_notice", 0, "pending")
    asyncio.run(dunning.correct_final_notice_mirrors(db, now=START + timedelta(days=day + 2)))
    assert (_stored_queue(db), _row(db)[STATE], _row(db).get(MIRROR)) == (0, "pending", None)


def _stored_queue(db):
    return list(_row(db).get("pending_emails") or []).count(QUEUE)


@pytest.mark.parametrize("barn_row", ["present", "missing"])
def test_a_personal_plans_notice_is_queued_with_no_barn_mirror(monkeypatch, barn_row):
    """A personal plan attached to a facility never mirrors onto it: its notice is queued as before, with the barn
    untouched (or absent)."""
    db = _world(dunning_billing_decided_at=STARTED, dunning_billing_barn_id=None)
    if barn_row == "missing":
        db.barns.rows.clear()
    assert _pass(db, 32) == "ok" and _pass(db, 33) == "ok"
    assert (_stored_queue(db), _row(db)[STATE]) == (1, "queued")
    if barn_row == "present":
        assert _mirror(_barn(db)) == ("warning", False)


def test_a_barn_another_debt_holds_higher_confirms_the_notice_and_keeps_that_stage(monkeypatch):
    """An older debt of the same barn already holds it at suspended. This plan's stamp keeps the higher stage, and
    that stage confirms the final-notice mirror: the notice is queued once and the barn stays suspended."""
    db = _world()
    db.subscriptions.rows.append(_sub_row(stripe_subscription_id="sub_older", dunning_stage=dunning.STAGE_SUSPENDED,
                                          dunning_started_at=(START - timedelta(days=20)).isoformat(),
                                          pending_emails=[]))
    db.barns.rows[0]["dunning_stage"] = dunning.STAGE_SUSPENDED
    assert _pass(db, 32) == "ok" and _pass(db, 33) == "ok"
    assert (_stored_queue(db), _row(db)[STATE], _mirror(_barn(db))) == (1, "queued", ("suspended", False))


def test_a_stamp_whose_result_was_lost_is_confirmed_by_a_fresh_read(monkeypatch):
    """The stamp landed but reported failure (its acknowledgement was lost). A fresh read of the barn confirms the
    mirror, so the notice is queued in the same pass, once."""
    db = _world()
    real = dunning._stamp_barn

    async def landed_but_lost(*args, **kwargs):
        await real(*args, **kwargs)
        return False

    monkeypatch.setattr(dunning, "_stamp_barn", landed_but_lost)
    assert _pass(db, 32) == "ok"
    assert (_stored(db)["barn"], _stored_queue(db), _row(db)[STATE]) == ("final_notice", 1, "queued")


@pytest.mark.parametrize("change, barn_after", [
    ("paid", ("none", False)), ("a newer period", ("warning", False)), ("an ended debt settled", ("none", False))])
def test_a_subscription_that_settles_or_moves_on_around_the_first_transition_stamp_leaves_the_barn_true(
        monkeypatch, change, barn_after):
    """The first pass into final notice has written its stage and intent; before its barn stamp lands the same
    subscription is paid, is paid and falls behind again (a newer warning period), or (ended owing) is settled, each
    by its own real path. The old final-notice stamp does not outlast that change, and no notice is queued."""
    ended = change == "an ended debt settled"
    status = "canceled" if ended else "past_due"
    db = _world(**({"status": "canceled", "dunning_ended_owing": True} if ended else {}))
    real, hooked = db.barns.update_one, []

    async def barn_write(query, update, upsert=False):
        if not hooked:
            hooked.append(1)
            _run_in_thread(lambda: _meanwhile(db, change))   # lands before this pass's stamp is written
        return await real(query, update, upsert=upsert)

    monkeypatch.setattr(db.barns, "update_one", barn_write)
    _pass(db, 32, status=status)
    assert hooked, "the first transition stamped the barn"
    assert _mirror(_barn(db)) == barn_after
    assert _stored_queue(db) == 0 and _row(db).get(STATE) != "queued"
    assert _row(db).get(MIRROR) is None
    assert not _row(db).get("dunning_fee_assessing") and not _row(db).get("dunning_fee_invoice_item_id")


@pytest.mark.parametrize("a_pass", ["its first transition", "its recovery"])
@pytest.mark.parametrize("failure", ["interrupted", "outlasted by other writers"])
def test_a_failed_correction_after_an_ordinary_plan_is_paid_is_retried_until_the_barn_is_lifted(
        monkeypatch, a_pass, failure):
    """An ordinary plan is paid while a final-notice stamp is on its way to its barn: the stale stamp lands after the
    payment's lift, and the correction that should take it off again fails (interrupted, or every compare-and-set
    lost). The plan is active at stage none, which no scan of past-due plans selects; the mark this pass left before
    stamping is what brings it back. The tick's correction pass leaves it while it may still be the stamping pass's
    own, then lifts the barn and clears the mark; a second pass changes nothing."""
    db = _world()
    day = 32
    if a_pass == "its recovery":
        _interrupt(db, monkeypatch, lambda update: True, commit=False, collection="barns")
        assert _pass(db, 32) == "failed"
        day = 33
    real_write, real_lift = db.barns.update_one, dunning._lift_on_recovery
    state = {"paid": False, "stamped": False, "failed": False}

    async def barn_write(query, update, upsert=False):
        stage = ((update or {}).get("$set") or {}).get("dunning_stage")
        if _stamps_final_notice(update) and not state["paid"]:
            state["paid"] = True
            _run_in_thread(lambda: _meanwhile(db, "paid"))     # the payment and its own lift, before this stamp
        elif (failure == "interrupted" and stage == dunning.STAGE_NONE and state["stamped"]
              and not state["failed"]):
            state["failed"] = True
            raise TimeoutError("the correction's lift is interrupted")
        written = await real_write(query, update, upsert=upsert)
        if stage == dunning.STAGE_FINAL_NOTICE and written.matched_count:
            state["stamped"] = True
        return written

    async def lift(*args, **kwargs):
        if failure != "interrupted" and state["stamped"] and not state["failed"]:
            state["failed"] = True
            return False                                       # every attempt lost to another writer
        return await real_lift(*args, **kwargs)

    monkeypatch.setattr(db.barns, "update_one", barn_write)
    monkeypatch.setattr(dunning, "_lift_on_recovery", lift)
    _pass(db, day)
    assert state["stamped"] and state["failed"]
    assert (_row(db)["status"], _row(db)["dunning_stage"], _mirror(_barn(db))) == ("active", "none", ("final_notice", False))
    assert (_row(db).get(MIRROR) or {}).get("barn_id") == OLD_BARN
    at = START + timedelta(days=day)
    asyncio.run(dunning.correct_final_notice_mirrors(db, now=at + timedelta(minutes=1)))
    assert _mirror(_barn(db)) == ("final_notice", False)       # still the stamping pass's own: left alone
    asyncio.run(dunning.correct_final_notice_mirrors(db, now=at + timedelta(hours=1)))
    assert _mirror(_barn(db)) == ("none", False) and _row(db).get(MIRROR) is None
    before = (dict(_row(db)), dict(_barn(db)))
    asyncio.run(dunning.correct_final_notice_mirrors(db, now=at + timedelta(hours=2)))
    assert (dict(_row(db)), dict(_barn(db))) == before
    assert _stored_queue(db) == 0


def test_the_tick_runs_the_final_notice_mirror_correction(monkeypatch):
    calls = []

    async def correct(db, *, now=None):
        calls.append(db)
        return 0

    monkeypatch.setattr(dunning, "correct_final_notice_mirrors", correct)
    db = _FakeDB()
    asyncio.run(dunning.run_dunning_tick(db))
    assert calls == [db]


def test_an_old_account_a_stopped_pass_left_stamped_is_put_right_before_the_new_owner_stamps(monkeypatch):
    """The plan moved just before this pass's stamp, so the stamp landed on the account it left; putting that account
    right was interrupted, and the pass stopped. Its mark still names the old account, so the new account's next
    pass puts the old account right first, then brings its own barn to final notice and queues the notice once."""
    db = _world()
    real, state = db.barns.update_one, {"moved": False, "stale": False, "failed": False}

    async def barn_write(query, update, upsert=False):
        stage = ((update or {}).get("$set") or {}).get("dunning_stage")
        if _stamps_final_notice(update) and not state["moved"]:
            state["moved"] = True
            _transfer(db)
        elif stage == dunning.STAGE_NONE and state["stale"] and not state["failed"]:
            state["failed"] = True
            raise TimeoutError("putting the old account right is interrupted")
        written = await real(query, update, upsert=upsert)
        if _stamps_final_notice(update) and written.matched_count and query.get("id") == OLD_BARN:
            state["stale"] = True
        return written

    monkeypatch.setattr(db.barns, "update_one", barn_write)
    assert _pass(db, 32) == "failed"
    assert state["failed"] and _mirror(_barn(db)) == ("final_notice", False)
    assert (_row(db).get(MIRROR) or {}).get("barn_id") == OLD_BARN
    assert _pass(db, 33) == "ok"
    assert (_mirror(_barn(db)), _mirror(_barn(db, NEW_BARN))) == (("none", False), ("final_notice", False))
    assert (_stored_queue(db), _row(db)[STATE], _row(db).get(MIRROR)) == (1, "queued", None)


@pytest.mark.parametrize("old_account, shows", [("owing nothing", ("none", False)),
                                                ("with its own plan past due", ("warning", False))])
def test_an_old_account_is_put_right_from_its_own_debts_not_from_the_plan_that_left(monkeypatch, old_account, shows):
    """A stale final-notice stamp is left on the account a plan has since moved from (its pass stopped). The old
    account is no longer this subscription's to stamp or lift: the tick puts it as its own debts leave it, lifted
    when it owes nothing, at its own past-due plan's stage when it has one, never at this plan's stage."""
    db = _world(**{"dunning_stage": dunning.STAGE_FINAL_NOTICE, PERIOD: STARTED, STATE: "pending",
                   dunning.HOLDS_BARN_FIELD: NEW_BARN,
                   MIRROR: {"barn_id": OLD_BARN, "period": STARTED,
                            "at": (START + timedelta(days=32)).isoformat()}})
    db.barns.rows[0]["dunning_stage"] = dunning.STAGE_FINAL_NOTICE
    db.barns.rows.append({"id": NEW_BARN, "status": "active", "dunning_stage": dunning.STAGE_FINAL_NOTICE,
                          "dunning_restricted": False})
    if old_account == "with its own plan past due":
        db.subscriptions.rows.append(_sub_row(stripe_subscription_id="sub_own", dunning_stage=dunning.STAGE_WARNING,
                                              dunning_started_at=(START + timedelta(days=20)).isoformat(),
                                              pending_emails=[]))
        db.barns.rows[0]["subscription_id"] = "sub_own"
    asyncio.run(dunning.correct_final_notice_mirrors(db, now=START + timedelta(days=33)))
    assert (_mirror(_barn(db)), _mirror(_barn(db, NEW_BARN))) == (shows, ("final_notice", False))
    assert (_row(db).get(MIRROR), _row(db)[STATE], _stored_queue(db)) == (None, "pending", 0)


def _marks(update):
    return isinstance(((update or {}).get("$set") or {}).get(MIRROR), dict)


@pytest.mark.parametrize("a_pass", ["its first transition", "its recovery"])
def test_a_move_just_before_the_barn_is_marked_never_stamps_the_old_account(monkeypatch, a_pass):
    """The plan moves to a new barn between this pass's read and the write that marks the barn it is about to stamp.
    That write is bound to the account the pass read, so nothing is marked and the old account is never stamped,
    not even for a moment; the new account's pass then finishes the notice once."""
    db = _world()
    day = 32
    if a_pass == "its recovery":
        _interrupt(db, monkeypatch, lambda update: True, commit=False, collection="barns")
        assert _pass(db, 32) == "failed"
        day = 33
    moved, stamped_old = [], []
    real_sub, real_barn = db.subscriptions.update_one, db.barns.update_one

    async def sub_write(query, update, upsert=False):
        if _marks(update) and not moved:
            moved.append(1)
            _transfer(db)
        return await real_sub(query, update, upsert=upsert)

    async def barn_write(query, update, upsert=False):
        written = await real_barn(query, update, upsert=upsert)
        if _stamps_final_notice(update) and query.get("id") == OLD_BARN and written.matched_count:
            stamped_old.append(update)
        return written

    monkeypatch.setattr(db.subscriptions, "update_one", sub_write)
    monkeypatch.setattr(db.barns, "update_one", barn_write)
    _pass(db, day)
    assert moved, "the plan moved before the barn was marked"
    assert stamped_old == []
    assert (_mirror(_barn(db)), _mirror(_barn(db, NEW_BARN))) == (("none", False), ("warning", False))
    assert (_stored_queue(db), _row(db)[STATE], _row(db).get(MIRROR)) == (0, "pending", None)
    assert _pass(db, day + 1) == "ok"
    assert (_mirror(_barn(db, NEW_BARN)), _stored_queue(db), _row(db)[STATE]) == (("final_notice", False), 1, "queued")
    assert stamped_old == []


def test_a_same_stage_pass_whose_plan_starts_a_newer_period_before_its_stamp_leaves_the_barn_at_the_newer_stage(
        monkeypatch):
    """At final notice with its notice pending, the next pass also has the read-only flag to write. Before its barn
    stamp lands the plan is paid and falls behind again (a newer warning period). That pass's final-notice stamp does
    not outlast the change: the barn ends at the newer period's warning and no final notice is queued."""
    db = _world()
    _interrupt(db, monkeypatch, lambda update: True, commit=False, collection="barns")
    assert _pass(db, 32) == "failed"
    monkeypatch.setattr(dunning, "read_only_enabled", lambda: True)
    real, hooked = db.barns.update_one, []

    async def barn_write(query, update, upsert=False):
        if not hooked:
            hooked.append(1)
            _run_in_thread(lambda: _meanwhile(db, "a newer period"))
        return await real(query, update, upsert=upsert)

    monkeypatch.setattr(db.barns, "update_one", barn_write)
    assert _pass(db, 33) == "ok"
    assert hooked
    assert (_row(db)["dunning_stage"], _row(db)["dunning_started_at"]) == ("warning", PERIOD_B)
    assert _mirror(_barn(db)) == ("warning", False)
    assert (_stored_queue(db), _row(db).get(MIRROR)) == (0, None)


# ---------------------------------------------------------------------------------------------------------------------
# The lead's FF-44 round (5 Dec 2026), answering both signed HOLDs on 8d2a24a2: the same-stage subscription write is
# fenced on the pending intent; one exclusive mark per barn stamp, whose writer the barn can revoke; a correction is
# retired only on the source state it used; the access state the policy requires is confirmed with the stage.
# ---------------------------------------------------------------------------------------------------------------------
def _sync(db, now, status="past_due"):
    asyncio.run(dunning.sync_dunning_state(db, subscription_id=SUB, status=status, now=now))


def _pay(db, now):
    """The ordinary payment, by its own real path: the webhook stores the status, then syncs dunning."""
    _row(db)["status"] = "active"
    _sync(db, now, status="active")


def _writes_read_only_at_final_notice(update):
    fields = (update or {}).get("$set") or {}
    return fields.get("dunning_read_only") is True and fields.get("dunning_stage") == dunning.STAGE_FINAL_NOTICE


def _access(db, barn_id=OLD_BARN):
    barn = _barn(db, barn_id) or {}
    return (*_mirror(barn), bool(barn.get("dunning_read_only")))


@pytest.mark.parametrize("change, row_after, barn_after", [
    ("paid", ("active", "none", None, False), ("none", False, False)),
    ("a newer period", ("past_due", "warning", PERIOD_B, False), ("warning", False, False))])
def test_a_same_stage_read_only_write_yields_to_a_change_that_lands_just_before_it(
        monkeypatch, change, row_after, barn_after):
    """Ordering (c). At final notice with its notice pending, the next pass has the read-only flag to write (the
    switch went on). Just before that subscription write, the plan is paid, or paid and behind again in a newer
    warning period, each by its own real path. The write is fenced on the captured pending intent, period, status and
    billing account, so it changes nothing: the row and the barn stay as the change left them, and no final notice is
    queued."""
    db = _world()
    _interrupt(db, monkeypatch, _adds_the_notice, commit=False)
    assert _pass(db, 32) == "failed" and _stored(db)["state"] == "pending"
    monkeypatch.setattr(dunning, "read_only_enabled", lambda: True)
    real, hooked = db.subscriptions.update_one, []

    async def sub_write(query, update, upsert=False):
        if _writes_read_only_at_final_notice(update) and not hooked:
            hooked.append(1)
            _run_in_thread(lambda: _meanwhile(db, change))   # lands just before this pass's subscription write
        return await real(query, update, upsert=upsert)

    monkeypatch.setattr(db.subscriptions, "update_one", sub_write)
    _pass(db, 33)
    assert hooked, "the same-stage pass wrote the read-only flag"
    row = _row(db)
    assert (row["status"], row["dunning_stage"], row.get("dunning_started_at"), bool(row.get("dunning_read_only"))) \
        == row_after, "the stale same-stage write changed the subscription"
    assert _access(db) == barn_after
    assert _stored_queue(db) == 0 and row.get(STATE) != "queued"
    asyncio.run(dunning.correct_final_notice_mirrors(db, now=START + timedelta(days=41)))   # the interrupted pass's mark
    assert (_access(db), _row(db).get(MIRROR), _stored_queue(db)) == (barn_after, None, 0)
    _no_money(db)


@pytest.mark.parametrize("ending", ["it completes", "it is interrupted after its stamp lands"])
@pytest.mark.parametrize("overlap", ["within its lease", "after its lease ran out"])
def test_a_worker_paused_after_marking_never_leaves_a_stale_stamp_on_a_paid_barn(monkeypatch, overlap, ending):
    """Ordering (a). Worker A holds the mark for the barn and pauses just before its final-notice stamp. Worker B
    overlaps (within A's lease, or after it ran out), then the plan is paid and its barn lifted. A resumes; its stamp
    lands or is refused, and A completes or is interrupted right after a stamp that landed. Within the lease B yields
    to A's mark, and A's own mark stays until the barn is put right; after the lease B revokes A at the barn, queues
    the notice once, and A's stamp can no longer land. Either way a fresh tick leaves the paid barn lifted."""
    db = _world()
    _interrupt(db, monkeypatch, _adds_the_notice, commit=False)
    assert _pass(db, 32) == "failed" and _stored(db)["state"] == "pending"
    a_now = START + timedelta(days=33)
    b_now = a_now + (timedelta(minutes=1) if overlap == "within its lease" else timedelta(minutes=11))
    real, state = db.barns.update_one, {"paused": False, "resumed": False, "landed_after": False}

    async def barn_write(query, update, upsert=False):
        if _stamps_final_notice(update) and not state["paused"]:
            state["paused"] = True                       # A has its mark and is about to stamp; meanwhile:
            _run_in_thread(lambda: _sync(db, b_now))     # worker B, whole
            _run_in_thread(lambda: _pay(db, b_now + timedelta(minutes=1)))   # the payment and its own lift
            state["resumed"] = True
        written = await real(query, update, upsert=upsert)
        if state["resumed"] and _stamps_final_notice(update) and written.matched_count:
            state["landed_after"] = True
            if ending == "it is interrupted after its stamp lands":
                raise TimeoutError("A is interrupted right after its stale stamp")
        return written

    monkeypatch.setattr(db.barns, "update_one", barn_write)
    try:
        _sync(db, a_now)
    except TimeoutError:
        pass
    assert state["resumed"], "A paused before its stamp while B and the payment ran"
    asyncio.run(dunning.correct_final_notice_mirrors(db, now=a_now + timedelta(hours=1)))   # a fresh tick
    row = _row(db)
    assert (row["status"], row["dunning_stage"]) == ("active", "none")
    assert _access(db) == ("none", False, False), "a stale final-notice stamp outlasted the payment"
    assert row.get(MIRROR) is None
    assert _stored_queue(db) == (1 if overlap == "after its lease ran out" else 0)
    if overlap == "after its lease ran out":
        assert not state["landed_after"], "the revoked worker's stamp landed"
    before = (dict(_row(db)), dict(_barn(db)))
    asyncio.run(dunning.correct_final_notice_mirrors(db, now=a_now + timedelta(hours=2)))
    assert (dict(_row(db)), dict(_barn(db))) == before


def test_a_correction_that_read_a_newer_warning_yields_to_a_payment_before_its_corrective_stamp(monkeypatch):
    """Ordering (b). An old period's mark outlived its pass (interrupted before its queue write); the plan was paid
    and fell behind again (a newer warning period). The tick's correction reads that warning; before its corrective
    stamp lands, the plan is paid again and its barn lifted. The correction's stale warning lands, but the mark is
    retired only on the source state the correction used, so the correction runs again from the paid row and the barn
    ends lifted, the mark cleared."""
    db = _world()
    _interrupt(db, monkeypatch, _adds_the_notice, commit=False)
    assert _pass(db, 32) == "failed"
    assert (_row(db).get(MIRROR) or {}).get("period") == STARTED
    _meanwhile(db, "a newer period")
    assert (_row(db)["dunning_stage"], _mirror(_barn(db))) == ("warning", ("warning", False))
    real, hooked = db.barns.update_one, []

    async def barn_write(query, update, upsert=False):
        if ((update or {}).get("$set") or {}).get("dunning_stage") == dunning.STAGE_WARNING and not hooked:
            hooked.append(1)
            _run_in_thread(lambda: _pay(db, START + timedelta(days=41)))   # settles before the corrective stamp
        return await real(query, update, upsert=upsert)

    monkeypatch.setattr(db.barns, "update_one", barn_write)
    asyncio.run(dunning.correct_final_notice_mirrors(db, now=START + timedelta(days=41)))
    assert hooked, "the correction stamped the newer period's warning"
    assert (_row(db)["status"], _row(db)["dunning_stage"]) == ("active", "none")
    assert _access(db) == ("none", False, False), "the correction's stale warning stayed on the paid barn"
    assert _row(db).get(MIRROR) is None
    assert _stored_queue(db) == 0


def test_a_former_accounts_holder_restoration_that_loses_every_write_keeps_its_mark(monkeypatch):
    """Ordering (b), the former-account branch. A stale final-notice stamp is on the account the plan moved from, and
    that account's own plan is past due. Putting its stage back loses every compare-and-set: the obligation is not
    done, so the mark stays; once the writes can land, the next tick puts the account at its own plan's stage."""
    db = _world(**{"dunning_stage": dunning.STAGE_FINAL_NOTICE, PERIOD: STARTED, STATE: "pending",
                   dunning.HOLDS_BARN_FIELD: NEW_BARN,
                   MIRROR: {"barn_id": OLD_BARN, "period": STARTED,
                            "at": (START + timedelta(days=32)).isoformat()}})
    db.barns.rows[0].update(dunning_stage=dunning.STAGE_FINAL_NOTICE, subscription_id="sub_own")
    db.barns.rows.append({"id": NEW_BARN, "status": "active", "dunning_stage": dunning.STAGE_FINAL_NOTICE,
                          "dunning_restricted": False})
    db.subscriptions.rows.append(_sub_row(stripe_subscription_id="sub_own", dunning_stage=dunning.STAGE_WARNING,
                                          dunning_started_at=(START + timedelta(days=20)).isoformat(),
                                          pending_emails=[]))
    real, lost = db.barns.update_one, []

    async def barn_write(query, update, upsert=False):
        if ((update or {}).get("$set") or {}).get("dunning_stage") == dunning.STAGE_WARNING:
            lost.append(update)
            return type("UpdateResult", (), {"matched_count": 0})()   # another writer won every time
        return await real(query, update, upsert=upsert)

    monkeypatch.setattr(db.barns, "update_one", barn_write)
    asyncio.run(dunning.correct_final_notice_mirrors(db, now=START + timedelta(days=33)))
    assert lost, "the holder's stage was put back"
    assert _mirror(_barn(db)) == ("final_notice", False)
    assert (_row(db).get(MIRROR) or {}).get("barn_id") == OLD_BARN, "the mark was retired with the restoration lost"
    monkeypatch.setattr(db.barns, "update_one", real)
    asyncio.run(dunning.correct_final_notice_mirrors(db, now=START + timedelta(days=33, hours=1)))
    assert (_mirror(_barn(db)), _mirror(_barn(db, NEW_BARN))) == (("warning", False), ("final_notice", False))
    assert (_row(db).get(MIRROR), _row(db)[STATE], _stored_queue(db)) == (None, "pending", 0)


@pytest.mark.parametrize("access_write", ["lost", "interrupted", "already read-only"])
def test_a_barn_at_final_notice_is_confirmed_only_with_the_read_only_the_switch_requires(monkeypatch, access_write):
    """Ordering (d). The notice is pending and the barn already shows final notice without read-only (an earlier
    attempt, before the switch went on). The switch now requires read-only. The stamp that would write it is lost
    (every compare-and-set reported no match) or interrupted: the stage alone does not confirm the mirror, the notice
    stays pending, and the next pass writes read-only and queues it once. A barn that already shows read-only (a
    stricter state another debt can hold) confirms it in the same pass."""
    db = _world()
    _interrupt(db, monkeypatch, _adds_the_notice, commit=False)
    assert _pass(db, 32) == "failed"
    assert _access(db) == ("final_notice", False, False) and _stored(db)["state"] == "pending"
    if access_write == "already read-only":
        db.barns.rows[0]["dunning_read_only"] = True
    monkeypatch.setattr(dunning, "read_only_enabled", lambda: True)
    real = db.barns.update_one

    async def barn_write(query, update, upsert=False):
        if _stamps_final_notice(update):
            if access_write == "interrupted":
                raise TimeoutError("the access write is interrupted")
            return type("UpdateResult", (), {"matched_count": 0})()
        return await real(query, update, upsert=upsert)

    monkeypatch.setattr(db.barns, "update_one", barn_write)
    _pass(db, 33)
    assert _row(db)["dunning_read_only"] is True
    if access_write == "already read-only":
        assert (_stored_queue(db), _row(db)[STATE], _access(db)) == (1, "queued", ("final_notice", False, True))
        return
    assert _access(db) == ("final_notice", False, False)
    assert (_stored_queue(db), _row(db)[STATE]) == (0, "pending"), "queued over a barn without the required read-only"
    monkeypatch.setattr(db.barns, "update_one", real)
    # A lost write left nothing on its way, so the waiting pass cleared its own mark and the very next pass (a minute
    # later) goes ahead; an interrupted one may have landed, so its mark stands until its lease runs out.
    next_pass = START + (timedelta(days=33, minutes=1) if access_write == "lost" else timedelta(days=34))
    _sync(db, next_pass)
    assert (_stored_queue(db), _row(db)[STATE], _access(db)) == (1, "queued", ("final_notice", False, True))
    assert _pass(db, 35) == "ok" and _stored_queue(db) == 1
    _no_money(db)


def test_a_revoked_writer_resuming_never_hands_off_over_the_mark_of_the_worker_that_took_over(monkeypatch):
    """Ordering (a), the handoff side. Worker A marked the barn and stalled past its lease. Worker B takes the mark over
    (revoking A at the barn) and is about to stamp. A resumes: its stamp is refused, its read still finds the notice
    pending, and the barn still shows final notice from an earlier attempt, so A tries to hand off. Its handoff is
    bound to its own mark, which is gone, so it applies nothing and leaves B's mark alone. The plan is then paid, B's
    stale stamp lands and B is interrupted; B's mark is what lets a fresh tick lift the paid barn."""
    db = _world()
    _interrupt(db, monkeypatch, _adds_the_notice, commit=False)
    assert _pass(db, 32) == "failed" and _stored(db)["state"] == "pending"
    a_now = START + timedelta(days=33)
    subject = dunning._billing_subject(_row(db))
    a_mark = asyncio.run(dunning._mark_final_notice_mirror(db, SUB, dict(_row(db)), period=STARTED, subject=subject,
                                                           barn_id=OLD_BARN, now=a_now))
    assert a_mark and _row(db)[MIRROR]["token"] == a_mark["token"]

    async def a_resumes():
        refused = await dunning._stamp_barn(db, OLD_BARN, SUB, {"dunning_restricted": False,
                                                                "dunning_stage": dunning.STAGE_FINAL_NOTICE},
                                            new_stage=dunning.STAGE_FINAL_NOTICE, switched_on=False, read_only=False,
                                            fence={dunning.FINAL_NOTICE_FENCE: a_mark["fence"]})
        assert refused is False
        assert await dunning._read_own_pending_notice(db, SUB, STARTED, subject) is not None
        assert await dunning._final_notice_mirror_confirmed(db, OLD_BARN, switched_on=False, read_only=False)
        return await dunning._hand_off_final_notice(db, SUB, period=STARTED, subject=subject,
                                                    now_iso=a_now.isoformat(), mirror=a_mark)

    real, state = db.barns.update_one, {"b_paused": False, "a": None, "b_landed": False}

    async def barn_write(query, update, upsert=False):
        if _stamps_final_notice(update) and not state["b_paused"]:
            state["b_paused"] = True                     # B holds the mark and is about to stamp; meanwhile:
            b_mark = _row(db)[MIRROR]
            _run_in_thread(lambda: state.update(a=asyncio.run(a_resumes())))
            assert _row(db).get(MIRROR) == b_mark, "the revoked writer's handoff retired the new writer's mark"
            _run_in_thread(lambda: _pay(db, a_now + timedelta(minutes=12)))
        written = await real(query, update, upsert=upsert)
        if state["b_paused"] and _stamps_final_notice(update) and written.matched_count:
            state["b_landed"] = True                     # B's stale stamp lands (its first attempt lost to the lift)
            raise TimeoutError("B is interrupted right after its stale stamp")
        return written

    monkeypatch.setattr(db.barns, "update_one", barn_write)
    with pytest.raises(TimeoutError):
        _sync(db, a_now + timedelta(minutes=11))
    assert state["b_landed"] and state["a"] == "raced"
    assert _access(db) == ("final_notice", False, False)   # the stale stamp, before any correction
    assert _stored_queue(db) == 0
    asyncio.run(dunning.correct_final_notice_mirrors(db, now=a_now + timedelta(hours=1)))   # a fresh tick
    assert (_row(db)["status"], _row(db)["dunning_stage"]) == ("active", "none")
    assert _access(db) == ("none", False, False), "a stale final-notice stamp outlasted the payment"
    assert (_row(db).get(MIRROR), _stored_queue(db)) == (None, 0)


# ---------------------------------------------------------------------------------------------------------------------
# The lead's round on 1c5a7061 (5 Dec 2026): two correctors of one mark, a read-only write that yields to a live mark,
# and a holder's stage a correction could not put back.
# ---------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("moment", ["before its corrective stamp", "before its first barn write"])
@pytest.mark.parametrize("first_corrector", ["a tick", "the pass's own correction"])
def test_two_correctors_of_one_mark_never_leave_a_paid_barn_at_the_older_ones_corrective_stamp(
        monkeypatch, first_corrector, moment):
    """Item 1. An old period's mark outlived its pass; the plan was paid and fell behind again (a newer warning
    period). The first corrector (the hourly tick, or the pass's own correction, which takes no lease) has read that
    warning and is about to write on the barn: its corrective warning, or (earlier) its first barn write of any kind.
    Meanwhile the plan is paid, its barn lifted, and a second corrector (another instance, or the admin endpoint) takes
    the expired mark over, lifts the barn from the paid row and retires the mark. The first corrector's warning was read
    from a row that no longer stands: it may not land, whatever barn state it reads next, and a later correction pass
    leaves the paid barn lifted."""
    db = _world()
    _interrupt(db, monkeypatch, _adds_the_notice, commit=False)
    assert _pass(db, 32) == "failed"
    old_mark = dict(_row(db).get(MIRROR) or {})
    assert old_mark.get("period") == STARTED
    _meanwhile(db, "a newer period")
    assert (_row(db)["dunning_stage"], _mirror(_barn(db))) == ("warning", ("warning", False))
    real, hooked = db.barns.update_one, []

    async def barn_write(query, update, upsert=False):
        warning = ((update or {}).get("$set") or {}).get("dunning_stage") == dunning.STAGE_WARNING
        if (warning or moment == "before its first barn write") and not hooked:
            hooked.append(1)
            _run_in_thread(lambda: _pay(db, START + timedelta(days=41)))
            _run_in_thread(lambda: asyncio.run(dunning.correct_final_notice_mirrors(
                db, now=START + timedelta(days=41, minutes=1))))                          # the second corrector
        return await real(query, update, upsert=upsert)

    monkeypatch.setattr(db.barns, "update_one", barn_write)
    now = START + timedelta(days=41)
    if first_corrector == "a tick":
        asyncio.run(dunning.correct_final_notice_mirrors(db, now=now))
    else:
        asyncio.run(dunning._correct_final_notice_mirror(db, SUB, now=now, own=old_mark))
    assert hooked, "the first corrector was about to write its warning"
    assert (_row(db)["status"], _row(db)["dunning_stage"], _row(db).get(MIRROR)) == ("active", "none", None)
    assert _access(db) == ("none", False, False), "the older corrector's warning landed on the paid barn"
    monkeypatch.setattr(db.barns, "update_one", real)
    asyncio.run(dunning.correct_final_notice_mirrors(db, now=START + timedelta(days=42)))
    asyncio.run(dunning.run_dunning_tick(db))
    assert (_access(db), _row(db).get(MIRROR), _stored_queue(db)) == (("none", False, False), None, 0)


def _reads_barn_access(projection):
    return projection == {"_id": 0, "dunning_stage": 1, "dunning_read_only": 1}


@pytest.mark.parametrize("moment", ["before the marked pass's stamp", "after the marked pass's confirmation"])
def test_a_read_only_write_that_yields_to_a_live_mark_is_never_lost(monkeypatch, moment):
    """Item 2. Pass X holds the mark for a pending notice (an instance with the read-only switch still off, e.g. mid
    deploy). Pass Y, with the switch on, writes read-only on the row and then yields to X's live mark. X's stamp
    carries no read-only, and X's own policy would confirm the barn without it: the notice is not handed off over a
    barn that lacks the read-only the row as stored now carries. Whether Y wrote just before X's stamp or just after
    X's confirmation, the notice stays pending, and the next pass (its switch on) stamps read-only and queues it once;
    a later pass changes nothing."""
    db = _world(**{"dunning_stage": dunning.STAGE_FINAL_NOTICE, PERIOD: STARTED, STATE: "pending"})
    db.barns.rows[0].update(dunning_stage=dunning.STAGE_FINAL_NOTICE)
    t = START + timedelta(days=33)
    hooked = []

    def y_writes_read_only_and_yields():
        hooked.append(1)
        monkeypatch.setattr(dunning, "read_only_enabled", lambda: True)          # Y runs with the switch on
        _run_in_thread(lambda: _sync(db, t + timedelta(minutes=1)))
        assert _row(db)["dunning_read_only"] is True and _row(db)[STATE] == "pending"

    if moment == "before the marked pass's stamp":
        real_write = db.barns.update_one

        async def barn_write(query, update, upsert=False):
            if _stamps_final_notice(update) and not hooked:
                y_writes_read_only_and_yields()
            return await real_write(query, update, upsert=upsert)
        monkeypatch.setattr(db.barns, "update_one", barn_write)
    else:
        real_read = db.barns.find_one

        async def barn_read(query, projection=None, *args, **kwargs):
            found = await real_read(query, projection, *args, **kwargs)
            if _reads_barn_access(projection) and not hooked:
                y_writes_read_only_and_yields()                                   # X has just confirmed the barn
            return found
        monkeypatch.setattr(db.barns, "find_one", barn_read)
    sub = dict(_row(db))
    out = asyncio.run(dunning._recover_final_notice(db, sub, SUB, period=STARTED, subject=dunning._billing_subject(sub),
                                                    barn_id=OLD_BARN, switched_on=False, read_only=False, now=t))
    assert hooked
    assert (_stored_queue(db), _row(db)[STATE]) == (0, "pending"), "queued over a barn without the row's read-only"
    # Before the stamp: the confirmation finds the row's read-only and waits. After the confirmation: the handoff,
    # fenced on the read-only flag it confirmed against, applies nothing.
    assert out == ("waiting" if moment == "before the marked pass's stamp" else "raced")
    _sync(db, t + timedelta(hours=1))
    assert (_stored_queue(db), _row(db)[STATE], _access(db)) == (1, "queued", ("final_notice", False, True))
    assert _row(db).get(MIRROR) is None
    _sync(db, t + timedelta(days=5))
    assert (_stored_queue(db), _access(db)) == (1, ("final_notice", False, True))
    _no_money(db)


@pytest.mark.parametrize("the_plan", ["a paid plan", "a settled ended debt"])
def test_a_correction_whose_holder_restoration_loses_every_write_keeps_its_mark(monkeypatch, the_plan):
    """Item 3. A stale final-notice stamp is on the barn of a plan that has since been paid (or, ended, settled). The
    barn's own other plan, which it points at, is past due at warning, so the correction does not lift the barn: it
    puts that plan's stage back (recovery's rule, or the settle's relift). Every write of that restoration loses its
    compare-and-set: the barn is not yet right, so the mark stays. Once the writes can land, the next tick puts the
    barn at the other plan's stage and clears the mark."""
    ended = the_plan == "a settled ended debt"
    db = _world(**{"status": "canceled" if ended else "active", "dunning_stage": dunning.STAGE_NONE,
                   "dunning_started_at": None, "dunning_ended_owing": False, PERIOD: STARTED, STATE: "pending",
                   MIRROR: {"barn_id": OLD_BARN, "period": STARTED, "at": (START + timedelta(days=32)).isoformat()}})
    db.barns.rows[0].update(dunning_stage=dunning.STAGE_FINAL_NOTICE, subscription_id="sub_own")
    db.subscriptions.rows.append(_sub_row(stripe_subscription_id="sub_own", dunning_stage=dunning.STAGE_WARNING,
                                          dunning_started_at=(START + timedelta(days=20)).isoformat(),
                                          pending_emails=[]))
    real, lost = db.barns.update_one, []

    async def barn_write(query, update, upsert=False):
        if ((update or {}).get("$set") or {}).get("dunning_stage") == dunning.STAGE_WARNING:
            lost.append(update)
            return type("UpdateResult", (), {"matched_count": 0})()   # another writer won every time
        return await real(query, update, upsert=upsert)

    monkeypatch.setattr(db.barns, "update_one", barn_write)
    asyncio.run(dunning.correct_final_notice_mirrors(db, now=START + timedelta(days=33)))
    assert lost, "the holder's stage was put back"
    assert _mirror(_barn(db)) == ("final_notice", False)
    assert (_row(db).get(MIRROR) or {}).get("barn_id") == OLD_BARN, "the mark was retired with the restoration lost"
    monkeypatch.setattr(db.barns, "update_one", real)
    asyncio.run(dunning.correct_final_notice_mirrors(db, now=START + timedelta(days=33, hours=1)))
    assert (_mirror(_barn(db)), _row(db).get(MIRROR), _stored_queue(db)) == (("warning", False), None, 0)
    assert not _row(db).get("dunning_lift_pending")


@pytest.mark.parametrize("the_plan", ["paid", "moved to another barn", "paid while its barn still showed warning"])
def test_a_corrective_lift_never_lands_after_the_plan_falls_behind_and_a_newer_corrector_takes_over(
        monkeypatch, the_plan):
    """Item 1, the lifts. A stale stamp is on the barn of a plan that has since been paid (or whose debt moved to
    another barn; or that was paid while its barn showed a newer period's warning, the payment's own lift interrupted).
    The tick's correction reads that and is about to lift the barn. Meanwhile the plan is paid (which ends its hold on
    the other barn), falls behind on its own barn (a newer warning period, which its own sync stamps there), and a
    second corrector takes the expired mark over, stamps the warning and retires the mark. The first corrector's lift
    was decided from a row that no longer stands: it may not land, however it reads the barn next, so the barn keeps
    the warning its plan now owes. In the third case the barn showed warning all along, so the stale lift's
    compare-and-set on the mirrors would still match: only the correction's fence refuses it."""
    moved, warned = the_plan == "moved to another barn", the_plan == "paid while its barn still showed warning"
    stale_mark = {"barn_id": OLD_BARN, "period": STARTED, "at": (START + timedelta(days=32)).isoformat()}
    corrects_at, behind_at = START + timedelta(days=33), START + timedelta(days=40)
    if moved:
        db = _world(**{"dunning_stage": dunning.STAGE_FINAL_NOTICE, PERIOD: STARTED, STATE: "pending",
                       dunning.HOLDS_BARN_FIELD: NEW_BARN, MIRROR: stale_mark})
        db.barns.rows.append({"id": NEW_BARN, "status": "active", "dunning_stage": dunning.STAGE_FINAL_NOTICE,
                              "dunning_restricted": False})
        db.barns.rows[0].update(dunning_stage=dunning.STAGE_FINAL_NOTICE)      # the stale stamp
    elif warned:
        db = _world()
        _interrupt(db, monkeypatch, _adds_the_notice, commit=False)
        assert _pass(db, 32) == "failed"
        _meanwhile(db, "a newer period")
        clean = db.barns.update_one
        _interrupt(db, monkeypatch, lambda update: ((update or {}).get("$set") or {}).get("dunning_stage")
                   == dunning.STAGE_NONE, commit=False, collection="barns")
        with pytest.raises(TimeoutError):
            _pay(db, START + timedelta(days=41))                               # its lift is interrupted
        monkeypatch.setattr(db.barns, "update_one", clean)
        assert (_row(db)["dunning_stage"], _mirror(_barn(db))) == ("none", ("warning", False))
        assert (_row(db).get(MIRROR) or {}).get("period") == STARTED
        corrects_at, behind_at = START + timedelta(days=42), START + timedelta(days=45)
    else:
        db = _world(**{"status": "active", "dunning_stage": dunning.STAGE_NONE, "dunning_started_at": None,
                       PERIOD: STARTED, STATE: "pending", MIRROR: stale_mark})
        db.barns.rows[0].update(dunning_stage=dunning.STAGE_FINAL_NOTICE)      # the stale stamp
    real, hooked = db.barns.update_one, []

    def the_plan_falls_behind_and_a_newer_corrector_takes_over():
        if moved:
            _pay(db, START + timedelta(days=34))                               # lifts the other barn, ends the hold
        _row(db)["status"] = "past_due"
        _sync(db, behind_at)                                                   # a newer period: warning, stamped
        assert (_row(db)["dunning_stage"], _mirror(_barn(db))) == ("warning", ("warning", False))
        asyncio.run(dunning.correct_final_notice_mirrors(db, now=behind_at + timedelta(minutes=1)))
        assert _row(db).get(MIRROR) is None

    async def barn_write(query, update, upsert=False):
        if (((update or {}).get("$set") or {}).get("dunning_stage") == dunning.STAGE_NONE and query.get("id") == OLD_BARN
                and not hooked):
            hooked.append(1)
            _run_in_thread(the_plan_falls_behind_and_a_newer_corrector_takes_over)
        return await real(query, update, upsert=upsert)

    monkeypatch.setattr(db.barns, "update_one", barn_write)
    asyncio.run(dunning.correct_final_notice_mirrors(db, now=corrects_at))
    assert hooked, "the first corrector was about to lift the barn"
    assert (_row(db)["status"], _row(db)["dunning_stage"], _row(db).get(MIRROR)) == ("past_due", "warning", None)
    assert _access(db) == ("warning", False, False), "the older corrector's lift landed over the plan's new warning"
    monkeypatch.setattr(db.barns, "update_one", real)
    asyncio.run(dunning.correct_final_notice_mirrors(db, now=behind_at + timedelta(hours=1)))
    _sync(db, behind_at + timedelta(hours=1))
    assert (_access(db), _row(db).get(MIRROR), _stored_queue(db)) == (("warning", False, False), None, 0)


# ---------------------------------------------------------------------------------------------------------------------
# The lead's round on a2ab22e1 (5 Dec 2026): "the mark is gone" is not proof the barn is right. An older corrector's
# retire, or a revoked pass's "waiting" clear, removed the mark while the newest corrector's write from a stale read
# was still on its way; that write landed and nothing was left to put it right.
# ---------------------------------------------------------------------------------------------------------------------
CLAIM = "dunning_final_notice_claim"
FENCE = "dunning_final_notice_fence"


class _Stopped(Exception):
    """A corrector that stops (its worker dies) right after a write of its own landed."""


def _retires_a_mark(update):
    """A corrector's retire of a mark: the mark cleared (with its claim), nothing else written."""
    fields = (update or {}).get("$set") or {}
    return MIRROR in fields and fields[MIRROR] is None and set(fields) <= {MIRROR, CLAIM}


def _sets_stage(stage):
    return lambda query, update: ((update or {}).get("$set") or {}).get("dunning_stage") == stage


def _two_correctors(db, monkeypatch, *, c1, c2_now, at_c2_write, then, c2_stops=False):
    """Two correctors of one expired mark (the reviewer's route A). C1 (``c1``) runs here. As C1 is about to retire the
    mark, C2 (a takeover tick at ``c2_now``) runs whole in a thread of its own: it takes the mark up and reads the row.
    At C2's first corrective barn write matching ``at_c2_write``, C1's retire is applied (as it would land at that
    moment), then ``then()`` runs (the plan's own real path), then C2's write proceeds. With ``c2_stops`` C2 stops
    right after a write of its own lands. C1 is handed its retire's real result."""
    real_sub, real_barn = db.subscriptions.update_one, db.barns.update_one
    state = {"in_c2": False, "c1_retire": None, "c1_result": None, "c2_hooked": False, "fences": []}

    async def sub_write(query, update, upsert=False):
        if _retires_a_mark(update) and state["c1_retire"] is None and not state["in_c2"]:
            state["c1_retire"] = (query, update)

            def c2():
                state["in_c2"] = True
                try:
                    state["c2_returned"] = asyncio.run(dunning._correct_final_notice_mirror(db, SUB, now=c2_now))
                except _Stopped:
                    state["c2_returned"] = "stopped"
                finally:
                    state["in_c2"] = False

            _run_in_thread(c2)
            if state["c1_result"] is None:      # C2 never reached its write: C1's retire lands now
                state["c1_result"] = await real_sub(query, update, upsert=upsert)
            return state["c1_result"]
        return await real_sub(query, update, upsert=upsert)

    async def barn_write(query, update, upsert=False):
        installed = ((update or {}).get("$set") or {}).get(FENCE)
        if installed:
            state["fences"].append(("C2" if state["in_c2"] else "C1", installed))
        if state["in_c2"] and at_c2_write(query, update):
            if not state["c2_hooked"]:
                state["c2_hooked"], state["c2_write_fence"] = True, query.get(FENCE)
                q, u = state["c1_retire"]
                state["c1_result"] = await real_sub(q, u)        # C1's retire, as it lands at this moment
                _run_in_thread(then)                              # the plan's own real path
            written = await real_barn(query, update, upsert=upsert)
            if c2_stops and written.matched_count:
                raise _Stopped("the newer corrector stops right after its write landed")
            return written
        return await real_barn(query, update, upsert=upsert)

    monkeypatch.setattr(db.subscriptions, "update_one", sub_write)
    monkeypatch.setattr(db.barns, "update_one", barn_write)
    state["c1_returned"] = asyncio.run(c1())
    monkeypatch.setattr(db.subscriptions, "update_one", real_sub)
    monkeypatch.setattr(db.barns, "update_one", real_barn)
    # The interleaving as it ran: C2 reached its write after C1's retire was due; C1 installed its fence first, C2 the
    # newer one, and C2's write carried C2's.
    assert state["c2_hooked"], "C2 reached its corrective write after C1's retire was due"
    assert [who for who, _ in state["fences"]] == ["C1", "C2"], state["fences"]
    assert state["c2_write_fence"] == state["fences"][1][1]
    return state


def _first_corrector(db, which, t):
    if which == "a tick":
        return lambda: dunning._correct_final_notice_mirror(db, SUB, now=t)
    mark = dict(_row(db).get(MIRROR) or {})
    return lambda: dunning._correct_final_notice_mirror(db, SUB, now=t, own=mark)


def _old_mark_and_a_newer_warning(monkeypatch):
    """An old period's mark outlived its pass (day 32, interrupted); the plan was paid and fell behind again: a newer
    warning period, the barn (pointing at the plan) at warning."""
    db = _world()
    db.barns.rows[0]["subscription_id"] = SUB
    _interrupt(db, monkeypatch, _adds_the_notice, commit=False)
    assert _pass(db, 32) == "failed"
    assert (_row(db).get(MIRROR) or {}).get("period") == STARTED
    _meanwhile(db, "a newer period")
    assert (_row(db)["dunning_stage"], _mirror(_barn(db))) == ("warning", ("warning", False))
    return db


@pytest.mark.parametrize("first_corrector", ["a tick", "the pass's own correction"])
def test_a_newer_correctors_stale_warning_never_stays_on_a_barn_paid_after_an_older_corrector_retired(
        monkeypatch, first_corrector):
    """Route A, the stamp. C1 and C2 both read the newer warning. C1 stamps it and would retire the mark; then the plan
    is paid and its barn lifted; then C2's corrective warning, made from its stale read, lands. Only C2 (the newest
    claim) may retire the mark, and only once the row it decided from is unchanged after its last write: it reads the
    paid row again and lifts the barn."""
    db = _old_mark_and_a_newer_warning(monkeypatch)
    t = START + timedelta(days=41)
    _two_correctors(db, monkeypatch, c1=_first_corrector(db, first_corrector, t), c2_now=t + timedelta(minutes=1),
                    at_c2_write=_sets_stage(dunning.STAGE_WARNING), then=lambda: _pay(db, t + timedelta(minutes=2)))
    assert (_row(db)["status"], _row(db)["dunning_stage"]) == ("active", "none")
    assert _access(db) == ("none", False, False), (
        f"the newer corrector's stale warning stayed on the paid barn ({first_corrector} first)")
    assert (_row(db).get(MIRROR), _row(db).get(CLAIM), _stored_queue(db)) == (None, None, 0)
    asyncio.run(dunning.correct_final_notice_mirrors(db, now=t + timedelta(hours=1)))
    assert _access(db) == ("none", False, False)


@pytest.mark.parametrize("first_corrector", ["a tick", "the pass's own correction"])
def test_a_newer_correctors_stale_lift_never_stays_over_a_new_warning_after_an_older_corrector_retired(
        monkeypatch, first_corrector):
    """Route A, the lift. A stale final-notice stamp is on the barn of a plan since paid. C1 and C2 both read the paid
    row. C1 lifts and would retire the mark; then the plan falls behind (a newer warning period, stamped by its own
    sync); then C2's corrective lift lands over that warning. C2 reads the past-due row again and stamps its warning."""
    stale_mark = {"barn_id": OLD_BARN, "period": STARTED, "at": (START + timedelta(days=32)).isoformat()}
    db = _world(**{"status": "active", "dunning_stage": dunning.STAGE_NONE, "dunning_started_at": None,
                   PERIOD: STARTED, STATE: "pending", MIRROR: stale_mark})
    db.barns.rows[0].update(dunning_stage=dunning.STAGE_FINAL_NOTICE)     # the stale stamp
    t, behind_at = START + timedelta(days=33), START + timedelta(days=40)

    def falls_behind():
        _row(db)["status"] = "past_due"
        _sync(db, behind_at)
        assert (_row(db)["dunning_stage"], _mirror(_barn(db))) == ("warning", ("warning", False))

    _two_correctors(db, monkeypatch, c1=_first_corrector(db, first_corrector, t), c2_now=t + timedelta(minutes=1),
                    at_c2_write=_sets_stage(dunning.STAGE_NONE), then=falls_behind)
    assert (_row(db)["status"], _row(db)["dunning_stage"]) == ("past_due", "warning")
    assert _access(db) == ("warning", False, False), (
        f"the newer corrector's stale lift stayed over the plan's new warning ({first_corrector} first)")
    assert (_row(db).get(MIRROR), _row(db).get(CLAIM), _stored_queue(db)) == (None, None, 0)
    asyncio.run(dunning.correct_final_notice_mirrors(db, now=behind_at + timedelta(hours=1)))
    _sync(db, behind_at + timedelta(hours=1))           # the plan's next scheduled pass, same stage
    assert _access(db) == ("warning", False, False)


def test_a_corrector_that_stops_after_its_stale_write_leaves_its_mark_for_the_next_tick(monkeypatch):
    """The repair (and a claimant that dies). As route A's stamp, but C2 stops right after its stale warning lands on
    the paid barn. C1's retire may not remove the mark C2 has claimed, so the mark stays; the next correction pass
    takes it over (C2's claim never blocks it) and lifts the paid barn."""
    db = _old_mark_and_a_newer_warning(monkeypatch)
    t = START + timedelta(days=41)
    state = _two_correctors(db, monkeypatch, c1=_first_corrector(db, "a tick", t), c2_now=t + timedelta(minutes=1),
                            at_c2_write=_sets_stage(dunning.STAGE_WARNING),
                            then=lambda: _pay(db, t + timedelta(minutes=2)), c2_stops=True)
    assert state["c2_returned"] == "stopped" and _access(db) == ("warning", False, False)   # C2's stale write stands
    asyncio.run(dunning.correct_final_notice_mirrors(db, now=t + timedelta(hours=1)))         # the next tick's pass
    asyncio.run(dunning.run_dunning_tick(db))                                                  # and a whole tick
    assert (_row(db)["status"], _row(db)["dunning_stage"]) == ("active", "none")
    assert _access(db) == ("none", False, False), (
        "nothing was left to take up the stopped corrector's stale warning on the paid barn")
    assert (_row(db).get(MIRROR), _row(db).get(CLAIM), _stored_queue(db)) == (None, None, 0)
    assert not _row(db).get("dunning_lift_pending")


# A pass and a corrector as two tasks on one event loop: each hook below pauses one of them at a real write or read
# of its own, so both run their own code in the order the case needs.
_ACTOR = __import__("contextvars").ContextVar("ff44_actor", default=None)
_CONFIRMATION_READ = {"_id": 0, "dunning_stage": 1, "dunning_read_only": 1}


async def _as(name, make):
    _ACTOR.set(name)
    return await make()


async def _until(event):
    await asyncio.wait_for(event.wait(), timeout=10)


def _a_stalled_pass_and_a_corrector(db, monkeypatch, *, p_now, c_now, after_c_fence, at_c_write, before_p, after_p):
    """Pass P (a scheduled pass at ``p_now``) marks the barn and stalls at its stamp past its lease. Corrector C (a
    tick at ``c_now``) takes the mark over. Once C's fence lands, P resumes (its stamp is refused, its read still finds
    the notice pending) and stops at its confirmation; ``after_c_fence()`` runs, and C reads the row. At C's first
    write matching ``at_c_write``, ``before_p()`` runs, P finishes (confirms, and clears or hands off what it may),
    ``after_p()`` runs, and C's write proceeds. Returns what each recorded."""
    real_update, real_find = db.barns.update_one, db.barns.find_one
    seen, ev = {}, {}

    async def barn_update(query, update, upsert=False):
        who, fields = _ACTOR.get(), (update or {}).get("$set") or {}
        if who == "P" and fields.get("dunning_stage") == dunning.STAGE_FINAL_NOTICE and "p_stamp" not in seen:
            seen["p_stamp"] = True
            ev["p_at_stamp"].set()
            await _until(ev["c_fenced"])                          # P stalls here, past its lease
            written = await real_update(query, update, upsert=upsert)
            seen["p_stamp_landed"] = written.matched_count
            return written
        if who == "C" and fields.get(FENCE) and "c_fence" not in seen:
            written = await real_update(query, update, upsert=upsert)
            seen["c_fence"] = fields[FENCE]
            ev["c_fenced"].set()                                  # P resumes
            await _until(ev["p_confirming"])
            after_c_fence()
            return written                                        # then C reads the row
        if who == "C" and query.get(FENCE) == seen.get("c_fence") and at_c_write(query, update) \
                and "c_write" not in seen:
            seen["c_write"] = True
            before_p()
            ev["c_writing"].set()                                 # P confirms and finishes
            seen["p_done"] = await asyncio.wait_for(seen["p_task"], timeout=10)
            after_p()
        return await real_update(query, update, upsert=upsert)

    async def barn_find(query, projection=None):
        if _ACTOR.get() == "P" and projection == _CONFIRMATION_READ and "p_confirm" not in seen:
            seen["p_confirm"] = True
            ev["p_confirming"].set()
            await _until(ev["c_writing"])
        return await real_find(query, projection)

    real_sub = db.subscriptions.update_one

    async def sub_update(query, update, upsert=False):
        written = await real_sub(query, update, upsert=upsert)
        if _ACTOR.get() == "P" and ((update or {}).get("$set") or {}).get(MIRROR, "unset") is None:
            seen["p_cleared"] = written.matched_count             # P's own clear (handoff or "waiting")
        if _ACTOR.get() == "P" and _adds_the_notice(update):
            seen["p_queued"] = written.matched_count
        return written

    async def scenario():
        ev.update({name: asyncio.Event() for name in ("p_at_stamp", "c_fenced", "p_confirming", "c_writing")})
        seen["p_task"] = asyncio.create_task(_as("P", lambda: dunning.sync_dunning_state(
            db, subscription_id=SUB, status="past_due", now=p_now)))
        await _until(ev["p_at_stamp"])
        seen["c_returned"] = await asyncio.create_task(_as("C", lambda: dunning._correct_final_notice_mirror(
            db, SUB, now=c_now)))
        await seen["p_task"]

    monkeypatch.setattr(db.barns, "update_one", barn_update)
    monkeypatch.setattr(db.barns, "find_one", barn_find)
    monkeypatch.setattr(db.subscriptions, "update_one", sub_update)
    asyncio.run(scenario())
    monkeypatch.setattr(db.barns, "update_one", real_update)
    monkeypatch.setattr(db.barns, "find_one", real_find)
    monkeypatch.setattr(db.subscriptions, "update_one", real_sub)
    assert seen.get("p_stamp_landed") == 0, "P's stamp was refused by C's fence"
    assert seen.get("p_confirm") and seen.get("c_write"), "P reached its confirmation and C its write"
    return seen


def test_a_revoked_pass_never_clears_the_mark_a_corrector_has_claimed(monkeypatch):
    """Route B. P marked the barn and stalled past its lease; C takes the mark over and reads the row after the plan
    is paid (its own lift put the barn at none). P resumes: its stamp is refused, its confirmation finds the barn
    behind, and it would clear its mark ("waiting"). The plan falls behind again (a newer warning, stamped by its own
    sync) before C's lift lands. P may clear only an unclaimed mark, so C keeps it, reads the past-due row again and
    stamps its warning."""
    db = _world()
    _interrupt(db, monkeypatch, _adds_the_notice, commit=False)
    assert _pass(db, 32) == "failed"
    p_now = START + timedelta(days=33)
    behind_at = START + timedelta(days=40)

    def falls_behind():
        _row(db)["status"] = "past_due"
        _sync(db, behind_at)
        assert (_row(db)["dunning_stage"], _access(db)) == ("warning", ("warning", False, False))

    seen = _a_stalled_pass_and_a_corrector(
        db, monkeypatch, p_now=p_now, c_now=p_now + timedelta(minutes=11),
        after_c_fence=lambda: _run_in_thread(lambda: _pay(db, p_now + timedelta(minutes=12))),
        at_c_write=_sets_stage(dunning.STAGE_NONE), before_p=lambda: None,
        after_p=lambda: _run_in_thread(falls_behind))
    assert "p_cleared" in seen, "P tried to clear its mark: its confirmation found the paid barn behind"
    assert (_row(db)["status"], _row(db)["dunning_stage"]) == ("past_due", "warning")
    assert _access(db) == ("warning", False, False), (
        "the corrector's stale lift stayed over the plan's new warning after the revoked pass cleared the mark")
    assert (_row(db).get(MIRROR), _row(db).get(CLAIM), _stored_queue(db)) == (None, None, 0)
    asyncio.run(dunning.correct_final_notice_mirrors(db, now=behind_at + timedelta(hours=1)))
    _sync(db, behind_at + timedelta(hours=1))           # the plan's next scheduled pass, same stage
    assert _access(db) == ("warning", False, False)


def _move_back(db):
    """A hand-built state: the plan's barn-plan move undone within the same period, the mirrors back on the old
    account and the row's hold cleared. No current path writes this: the hold is written only from None to the barn
    (core.barn_plan) and cleared only by core.dunning._end_hold on recovery, with the stage none; nothing moves the
    mirrors back."""
    new = _barn(db, NEW_BARN)
    _barn(db).update({key: new.pop(key) for key in ("dunning_stage", "dunning_restricted", "dunning_read_only")
                      if key in new})
    _row(db)[dunning.HOLDS_BARN_FIELD] = None


def test_a_pass_never_hands_off_its_notice_over_a_barn_a_corrector_has_claimed(monkeypatch):
    """The handoff side of the claim, on a HAND-BUILT state that no current path writes (``_move_back``). It is not
    proof of a reachable case. P marked the barn and stalled past its lease; C takes the mark over. The plan moves to
    another barn, so C reads a former account and lifts it; before that lift lands the test puts the old account's
    mirrors back and clears the row's hold by hand, so P's confirmation finds the old barn at final notice again and
    P's handoff filter (which binds the account as P read it) matches. In production the hold, once written, stays
    until recovery clears it with the stage none, so P's handoff misses on the account or the stage, and no reachable
    interleaving was found in which a claimed mark is the only thing that stops a handoff. The handoff's claim
    condition (``_unclaimed``) stays as defence in depth: it costs at most a one-pass delay of the notice, and it
    keeps the claimant the only writer that retires a claimed mark. This test pins that condition: P may hand off only
    over an unclaimed mark, so the notice stays pending, and the next pass stamps the barn, confirms it and queues the
    notice once."""
    db = _world()
    _interrupt(db, monkeypatch, _adds_the_notice, commit=False)
    assert _pass(db, 32) == "failed" and _stored(db)["state"] == "pending"
    p_now = START + timedelta(days=33)
    seen = _a_stalled_pass_and_a_corrector(
        db, monkeypatch, p_now=p_now, c_now=p_now + timedelta(minutes=11), after_c_fence=lambda: _transfer(db),
        at_c_write=lambda query, update: query.get("id") == OLD_BARN and _sets_stage(dunning.STAGE_NONE)(query, update),
        before_p=lambda: _move_back(db), after_p=lambda: None)
    assert "p_cleared" in seen, "P tried to hand off: its confirmation found the old barn at final notice again"
    assert _row(db).get(dunning.HOLDS_BARN_FIELD) is None and _stored(db)["state"] in ("pending", "queued")
    _sync(db, p_now + timedelta(minutes=20))            # the plan's next scheduled pass
    assert _access(db) == ("final_notice", False, False), (
        "the notice was handed off over a barn the corrector's lift left without final notice")
    assert (_stored_queue(db), _row(db).get(MIRROR), _row(db).get(CLAIM)) == (1, None, None)


S2 = "sub_resubscribed"


def _s2(db):
    return next(row for row in db.subscriptions.rows if row.get("stripe_subscription_id") == S2)


def test_a_settled_ended_debts_stale_relift_never_lands_after_a_newer_corrector_put_the_holder_back(monkeypatch):
    """The reviewer's N6 probe (surviving mutant N6 on a2ab22e1: the settle relift passed no fence). A settled ended
    debt (S1) left a stale final-notice stamp on its barn; the barn has since re-subscribed (S2, active, its pointer).
    C1 takes the expired mark over and, in the settle's relift, decides to lift. Before that lift lands, S2 falls past
    due (its sync stamps warning) and C2 takes the mark over, puts S2's stage back and retires the mark. C1's lift
    must be refused by C2's fence: it would leave the barn at none while S2 is past due."""
    stale_mark = {"barn_id": OLD_BARN, "period": STARTED, "at": (START + timedelta(days=32)).isoformat()}
    db = _world(**{"status": "canceled", "dunning_stage": dunning.STAGE_NONE, "dunning_started_at": None,
                   "dunning_ended_owing": False, PERIOD: STARTED, STATE: "pending", MIRROR: stale_mark})
    db.subscriptions.rows.append(_sub_row(stripe_subscription_id=S2, status="active", pending_emails=[]))
    db.barns.rows[0].update(dunning_stage=dunning.STAGE_FINAL_NOTICE, subscription_id=S2)   # the stale stamp
    t = START + timedelta(days=50)
    real_barn, hooked = db.barns.update_one, []

    def s2_falls_behind_and_a_newer_corrector_takes_over():
        _s2(db)["status"] = "past_due"
        asyncio.run(dunning.sync_dunning_state(db, subscription_id=S2, status="past_due", now=t))
        assert (_s2(db)["dunning_stage"], _access(db)) == ("warning", ("warning", False, False))
        asyncio.run(dunning._correct_final_notice_mirror(db, SUB, now=t + timedelta(minutes=1)))   # C2
        assert _row(db).get(MIRROR) is None and _access(db) == ("warning", False, False)

    async def barn_write(query, update, upsert=False):
        lifts = ((update or {}).get("$set") or {}).get("dunning_stage") == dunning.STAGE_NONE and "$or" in query
        if lifts and not hooked:
            hooked.append(query.get(FENCE))
            _run_in_thread(s2_falls_behind_and_a_newer_corrector_takes_over)
        return await real_barn(query, update, upsert=upsert)

    monkeypatch.setattr(db.barns, "update_one", barn_write)
    returned = asyncio.run(dunning._correct_final_notice_mirror(db, SUB, now=t))                  # C1
    monkeypatch.setattr(db.barns, "update_one", real_barn)
    assert hooked, "C1 reached the settle relift's lift"
    assert _access(db) == ("warning", False, False), "C1's stale relift landed after C2 put S2's warning back"
    assert hooked[0] is not None and returned is False, "C1's lift carried its fence, which C2's refused"
    assert (_s2(db)["status"], _s2(db)["dunning_stage"]) == ("past_due", "warning")
    asyncio.run(dunning.correct_final_notice_mirrors(db, now=t + timedelta(hours=1)))
    assert _access(db) == ("warning", False, False) and _row(db).get(MIRROR) is None


def test_of_two_ticks_racing_for_one_mark_the_first_claimant_finishes_and_the_other_installs_nothing(monkeypatch):
    """Two ticks take up the same expired mark at once: both read it unclaimed. C1's claim lands first; C2's claim
    then finds the claim changed and C2 stops before installing any fence, so C1 (which installs its fence only after
    its claim) lifts the paid barn and retires the mark in this same tick. A corrector that installed its fence before
    claiming, or claimed without a compare-and-set, would leave the newest fence and the claim with different
    correctors: each stops, and the mark waits a lease for the next tick."""
    import threading
    stale_mark = {"barn_id": OLD_BARN, "period": STARTED, "at": (START + timedelta(days=32)).isoformat()}
    db = _world(**{"status": "active", "dunning_stage": dunning.STAGE_NONE, "dunning_started_at": None,
                   PERIOD: STARTED, STATE: "pending", MIRROR: stale_mark})
    db.barns.rows[0].update(dunning_stage=dunning.STAGE_FINAL_NOTICE)     # the stale stamp
    t = START + timedelta(days=33)
    ev = {name: threading.Event() for name in (
        "C1_at_claim", "go_C1_claim", "C2_at_claim", "go_C2_claim", "C1_at_fence", "go_C1_fence", "C2_at_write",
        "go_C2_write")}
    seen = {"fences": []}
    real_sub, real_barn = db.subscriptions.update_one, db.barns.update_one

    def wait(event):
        assert event.wait(timeout=10), "the race did not reach its next step"

    async def sub_write(query, update, upsert=False):
        who, fields = threading.current_thread().name, (update or {}).get("$set") or {}
        if who in ("C1", "C2") and set(fields) == {CLAIM} and fields[CLAIM]:
            ev[f"{who}_at_claim"].set()
            wait(ev[f"go_{who}_claim"])
            written = await real_sub(query, update, upsert=upsert)
            seen[f"{who}_claimed"] = written.matched_count
            return written
        return await real_sub(query, update, upsert=upsert)

    async def barn_write(query, update, upsert=False):
        who, fields = threading.current_thread().name, (update or {}).get("$set") or {}
        if fields.get(FENCE):
            seen["fences"].append(who)
            if who == "C1" and seen.get("C1_claimed"):
                ev["C1_at_fence"].set()
                wait(ev["go_C1_fence"])
        elif who == "C2" and query.get(FENCE) and "dunning_stage" in fields and "C2_wrote" not in seen:
            seen["C2_wrote"] = True
            ev["C2_at_write"].set()
            wait(ev["go_C2_write"])
        return await real_barn(query, update, upsert=upsert)

    def corrector(name):
        def run():
            seen[f"{name}_returned"] = asyncio.run(dunning._correct_final_notice_mirror(db, SUB, now=t))
        thread = threading.Thread(target=run, name=name)
        thread.start()
        return thread

    def until(event, *threads):
        for _ in range(1000):
            if event.is_set() or not any(thread.is_alive() for thread in threads):
                return
            event.wait(timeout=0.01)
        raise AssertionError("the race did not reach its next step")

    monkeypatch.setattr(db.subscriptions, "update_one", sub_write)
    monkeypatch.setattr(db.barns, "update_one", barn_write)
    c1 = corrector("C1")
    until(ev["C1_at_claim"], c1)
    c2 = corrector("C2")
    until(ev["C2_at_claim"], c2)                  # both read the mark unclaimed
    ev["go_C1_claim"].set()
    until(ev["C1_at_fence"], c1)                  # C1's claim landed; it is about to install its fence
    ev["go_C2_claim"].set()
    until(ev["C2_at_write"], c2)                  # C2's claim is tried (and, if it lands, C2 reads and writes)
    ev["go_C1_fence"].set()
    c1.join(timeout=10)
    ev["go_C2_write"].set()
    c2.join(timeout=10)
    monkeypatch.setattr(db.subscriptions, "update_one", real_sub)
    monkeypatch.setattr(db.barns, "update_one", real_barn)
    assert not c1.is_alive() and not c2.is_alive()
    assert _row(db).get(MIRROR) is None, "of two ticks racing for one mark, neither finished it"
    assert _access(db) == ("none", False, False)
    assert seen["fences"] == ["C1"], f"the corrector that lost the claim installed a fence: {seen['fences']}"
    assert (seen.get("C1_returned"), seen.get("C2_returned"), seen.get("C2_claimed")) == (True, False, 0)


def test_a_claim_lands_only_on_the_mark_its_corrector_read(monkeypatch):
    """A tick (C1) reads an expired mark. Before its claim lands, another tick (C0) takes that mark up and retires it,
    and the next pass (P) marks the barn again and is about to stamp. C1's claim is bound to the mark it read, so it
    misses the new mark and C1 installs nothing: P stamps, confirms and hands off its notice once. A claim on P's mark
    would have refused P's stamp and held its handoff back until the mark's lease ran out."""
    import threading
    db = _world()
    _interrupt(db, monkeypatch, _adds_the_notice, commit=False)
    assert _pass(db, 32) == "failed" and _stored(db)["state"] == "pending"
    t = START + timedelta(days=33)
    p_at_stamp, go_p = threading.Event(), threading.Event()
    seen = {}
    real_sub, real_barn = db.subscriptions.update_one, db.barns.update_one

    async def sub_write(query, update, upsert=False):
        fields = (update or {}).get("$set") or {}
        if threading.current_thread().name == "MainThread" and set(fields) == {CLAIM} and "C1" not in seen:
            seen["C1"] = True                                     # C1's claim, about to land; meanwhile:
            _run_in_thread(lambda: asyncio.run(dunning._correct_final_notice_mirror(db, SUB, now=t)))   # C0
            assert _row(db).get(MIRROR) is None, "C0 retired the mark C1 read"
            p = threading.Thread(target=lambda: _sync(db, t + timedelta(minutes=1)), name="P")
            p.start()
            assert p_at_stamp.wait(timeout=10), "P marked the barn and reached its stamp"
            seen["p"] = p
            written = await real_sub(query, update, upsert=upsert)
            seen["C1_claimed"] = written.matched_count
            return written
        return await real_sub(query, update, upsert=upsert)

    async def barn_write(query, update, upsert=False):
        if threading.current_thread().name == "P" and _stamps_final_notice(update) and "P" not in seen:
            seen["P"] = True
            p_at_stamp.set()
            assert go_p.wait(timeout=10)
        return await real_barn(query, update, upsert=upsert)

    monkeypatch.setattr(db.subscriptions, "update_one", sub_write)
    monkeypatch.setattr(db.barns, "update_one", barn_write)
    seen["C1_returned"] = asyncio.run(dunning._correct_final_notice_mirror(db, SUB, now=t))
    go_p.set()
    seen["p"].join(timeout=10)
    monkeypatch.setattr(db.subscriptions, "update_one", real_sub)
    monkeypatch.setattr(db.barns, "update_one", real_barn)
    assert not seen["p"].is_alive() and seen.get("P"), "P stamped after C1 returned"
    assert _stored_queue(db) == 1, "a claim on the newer pass's mark held its notice back"
    assert (_stored(db)["state"], _access(db)) == ("queued", ("final_notice", False, False))
    assert (_row(db).get(MIRROR), _row(db).get(CLAIM), seen["C1_claimed"]) == (None, None, 0)


def test_an_older_claimant_whose_fence_lands_late_never_lifts_over_a_new_warning(monkeypatch):
    """The independent reviewer's K7 probe (surviving mutant K7 on 9e830cba: the claim check at the loop top removed).
    Two ticks take up one expired mark of a paid plan whose barn kept a stale final-notice stamp. C1 claims the mark
    and stalls before installing its fence. C2 claims over it, installs its fence, lifts the paid barn and is about to
    retire. C1's fence then lands, after C2's, so the barn now accepts C1's writes and refuses C2's; C1 reads the row,
    which shows C2's claim. C2 retires the mark, and the plan falls behind: its own sync stamps warning. C1 must stop
    on seeing another claim: a lift decided from the paid row it read would land over the new warning (its fence
    holds), and with no mark left nothing would put the barn right."""
    import threading
    stale_mark = {"barn_id": OLD_BARN, "period": STARTED, "at": (START + timedelta(days=32)).isoformat()}
    db = _world(**{"status": "active", "dunning_stage": dunning.STAGE_NONE, "dunning_started_at": None,
                   PERIOD: STARTED, STATE: "pending", MIRROR: stale_mark})
    db.barns.rows[0].update(dunning_stage=dunning.STAGE_FINAL_NOTICE)     # the stale stamp
    t, behind_at = START + timedelta(days=33), START + timedelta(days=40)
    ev = {name: threading.Event() for name in (
        "C1_at_fence", "go_C1_fence", "C2_at_retire", "go_C2_retire", "C1_at_write", "go_C1_write")}
    seen = {"order": []}
    real_sub, real_barn = db.subscriptions.update_one, db.barns.update_one

    def wait(event):
        assert event.wait(timeout=10), "the interleaving did not reach its next step"

    async def sub_write(query, update, upsert=False):
        who, fields = threading.current_thread().name, (update or {}).get("$set") or {}
        if who in ("C1", "C2") and set(fields) == {CLAIM} and fields[CLAIM]:
            written = await real_sub(query, update, upsert=upsert)
            seen["order"].append((who, "claim", written.matched_count))
            return written
        if who == "C2" and MIRROR in fields and fields[MIRROR] is None and "C2_retire" not in seen:
            seen["C2_retire"] = True
            ev["C2_at_retire"].set()
            wait(ev["go_C2_retire"])
            written = await real_sub(query, update, upsert=upsert)
            seen["order"].append(("C2", "retire", written.matched_count))
            return written
        return await real_sub(query, update, upsert=upsert)

    async def barn_write(query, update, upsert=False):
        who, fields = threading.current_thread().name, (update or {}).get("$set") or {}
        if who == "C1" and fields.get(FENCE) and "C1_fence" not in seen:
            seen["C1_fence"] = True
            ev["C1_at_fence"].set()
            wait(ev["go_C1_fence"])                                # C1 stalls between its claim and its fence
            written = await real_barn(query, update, upsert=upsert)
            seen["order"].append(("C1", "fence", written.matched_count))
            return written
        if who == "C2" and fields.get(FENCE):
            written = await real_barn(query, update, upsert=upsert)
            seen["order"].append(("C2", "fence", written.matched_count))
            return written
        if who == "C1" and query.get(FENCE) and fields.get("dunning_stage") == dunning.STAGE_NONE \
                and "C1_write" not in seen:
            seen["C1_write"] = True
            ev["C1_at_write"].set()
            wait(ev["go_C1_write"])
        return await real_barn(query, update, upsert=upsert)

    def corrector(name, now):
        def run():
            seen[f"{name}_returned"] = asyncio.run(dunning._correct_final_notice_mirror(db, SUB, now=now))
        thread = threading.Thread(target=run, name=name)
        thread.start()
        return thread

    def until(event, thread):
        for _ in range(1000):
            if event.is_set() or not thread.is_alive():
                return
            event.wait(timeout=0.01)
        raise AssertionError("the interleaving did not reach its next step")

    monkeypatch.setattr(db.subscriptions, "update_one", sub_write)
    monkeypatch.setattr(db.barns, "update_one", barn_write)
    c1 = corrector("C1", t)
    until(ev["C1_at_fence"], c1)                     # 1. C1 claimed; it stalls before its fence
    c2 = corrector("C2", t + timedelta(minutes=1))
    until(ev["C2_at_retire"], c2)                    # 2. C2 claimed over it, fenced, read, lifted; about to retire
    ev["go_C1_fence"].set()
    until(ev["C1_at_write"], c1)                     # 3. C1's fence lands late and C1 reads the row
    ev["go_C2_retire"].set()
    c2.join(timeout=10)                              # 4. C2 retires the mark
    _row(db)["status"] = "past_due"
    _sync(db, behind_at)                             # 5. the plan falls behind: a newer warning, stamped
    assert (_row(db)["dunning_stage"], _access(db)) == ("warning", ("warning", False, False))
    ev["go_C1_write"].set()
    c1.join(timeout=10)                              # 6. C1 finishes
    monkeypatch.setattr(db.subscriptions, "update_one", real_sub)
    monkeypatch.setattr(db.barns, "update_one", real_barn)
    assert not c1.is_alive() and not c2.is_alive()
    assert _access(db) == ("warning", False, False), (
        "the older claimant, whose fence landed after the newer one's, lifted the barn over the plan's new warning "
        "after the newer claimant retired the mark")
    assert "C1_write" not in seen and seen["C1_returned"] is False, (
        "the older claimant wrote after seeing another claim")
    claims = [(who, ok) for who, what, ok in seen["order"] if what == "claim"]
    fences = [who for who, what, _ in seen["order"] if what == "fence"]
    assert claims == [("C1", 1), ("C2", 1)] and fences == ["C2", "C1"], seen["order"]
    assert ("C2", "retire", 1) in seen["order"] and seen["C2_returned"] is True
    assert (_row(db)["status"], _row(db)["dunning_stage"], _row(db).get(MIRROR)) == ("past_due", "warning", None)
    asyncio.run(dunning.correct_final_notice_mirrors(db, now=behind_at + timedelta(hours=1)))
    _sync(db, behind_at + timedelta(hours=1))        # the plan's next scheduled pass, same stage
    assert (_access(db), _row(db).get(MIRROR), _stored_queue(db)) == (("warning", False, False), None, 0)
