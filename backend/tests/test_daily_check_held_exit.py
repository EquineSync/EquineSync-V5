"""The daily check's way out of a held command (#1700, the lead's word 7883259487), on #1888's held-save exit.

A daily check saves its private draft holding the queued command (`submission`), hands the command to the device's write
queue, then completes the draft. If the tab closes after the queue sent it but before the draft completed, the draft
reopens holding the command. The queue has by then retired it (a synced item, after 60 seconds), so Record Check is
refused ("already completed or dismissed"), and Delete Draft is refused while the draft holds a submission. The person
could only save the draft or stay.

The exit, asked by the drawer's own context, says what is known of the command from the server's records:
- saved: this person's check with the command's id is on the ledger (or its amendment was applied), or staff wrote it
  from the duplicate review;
- not confirmed: it is held for staff review as a possible duplicate;
- not saved: none of these.
With ``clear`` it also tombstones the draft, as for the care plan, so the drawer opens empty. It records nothing.

Fake DB (the private-recovery harness of test_input_recovery), the recovery routes in process, no Mongo, no network.
"""
import pytest

from core.input_recovery import COLLECTION as DRAFTS
# config: input recovery on, with test keys (autouse).
from test_input_recovery import client, config, encrypted, open_draft, put  # noqa: F401

HELD = "/api/recovery-drafts/held-save"
NEW = {"adapter": "care_daily_check", "subject_id": "horse", "record_id": None, "source_version": "check_type:general"}
AMEND = {"adapter": "care_daily_check", "subject_id": "horse", "record_id": "check", "source_version": "original"}
COMMAND = {"id": "command-one", "kind": "daily_check", "path": "/horse-ledger/horse/daily-checks",
           "body": {"status": "ok", "client_write_id": "command-one", "check_type": "general",
                    "checked_at": "2026-12-20T07:00:00Z", "notes": "Hay net private note"}}
AMENDMENT = {"id": "amend-one", "kind": "daily_check_amend", "path": "/horse-ledger/horse/daily-checks/check",
             "body": {"status": "needs_attention", "client_write_id": "amend-one", "base_amended_at": None,
                      "notes": "Water private note"}}


def _held(context=NEW, command=COMMAND, user=None):
    """The drawer's draft holding its queued command, as `save()` preserves it before the queue handoff."""
    c, db, actor = client(user=user)
    db.horses.rows.append({"id": "horse", "barn_id": "barn"})
    db.horse_daily_check_logs.rows.append({"id": "check", "horse_id": "horse", "barn_id": "barn",
                                           "checked_by_user_id": "someone", "check_type": "water"})
    opened = open_draft(c, **context)
    form = {"check_type": "general", "status": "ok", "notes": command["body"]["notes"], "submission_id": command["id"],
            "submission": command}
    assert put(c, opened, encrypted(opened, form)).status_code == 200
    return c, db, actor, opened


def _ask(c, context=NEW, clear=False):
    return c.post(HELD, json={**context, "clear": clear})


def _recorded(db, actor, client_write_id="command-one", check_id="check-recorded"):
    db.horse_daily_check_logs.rows.append({"id": check_id, "horse_id": "horse", "barn_id": "barn",
                                           "client_write_id": client_write_id, "checked_by_user_id": actor["id"]})


def _private_words_absent(*answers):
    for answer in answers:
        for private in ("Hay net private note", "Water private note", "command-one", "amend-one", "ciphertext_b64",
                        "key_b64", "submission"):
            assert private not in answer.text, (private, answer.text)


@pytest.mark.parametrize("outcome", ["saved", "not_saved"])
def test_a_held_daily_check_is_answered_cleared_and_the_drawer_opens_empty(outcome):
    c, db, actor, opened = _held()
    if outcome == "saved":
        _recorded(db, actor)
    asked = _ask(c)
    assert asked.status_code == 200 and asked.json() == {"change": outcome, "cleared": False}, asked.text
    row = next(r for r in db[DRAFTS].rows if r["draft_id"] == opened["draft_id"])
    assert row["state"] == "active"   # asking clears nothing
    cleared = _ask(c, clear=True)
    assert cleared.status_code == 200 and cleared.json() == {"change": outcome, "cleared": True}, cleared.text
    # The answer to the clear can be lost: asked again, by Check or by Clear, it is answered as it was.
    for clear in (False, True):
        again = _ask(c, clear=clear)
        assert again.status_code == 200 and again.json() == cleared.json(), (clear, again.text)
    row = next(r for r in db[DRAFTS].rows if r["draft_id"] == opened["draft_id"])
    assert row["state"] == "discarded" and row["held_save_cleared"] == {"change": outcome}, row
    # The fake applies `$set` keys as written, so the tombstone's lifecycle fields read by their dotted names here; on
    # MongoDB the same clear is checked by test_ff11_r005_b12_recheck (the care plan's held save).
    assert row["lifecycle.unresolved_command"] is False and row["lifecycle.outcome"] == "held_save_cleared", row
    reopened = open_draft(c, **NEW)
    assert reopened["snapshot"] is None and reopened["draft_id"] != opened["draft_id"]
    _private_words_absent(asked, cleared, again)
    # It records nothing: the ledger holds what it held.
    assert len([r for r in db.horse_daily_check_logs.rows if r.get("client_write_id") == "command-one"]) == (
        1 if outcome == "saved" else 0)


def test_a_held_daily_check_awaiting_staff_review_as_a_possible_duplicate_is_not_confirmed():
    c, db, actor, _ = _held()
    db.sync_conflicts.rows.append({"id": "conflict-1", "barn_id": "barn", "kind": "daily_check", "status": "open",
                                   "incoming_client_write_id": "command-one", "queued_by_user_id": actor["id"]})
    asked = _ask(c)
    assert asked.status_code == 200 and asked.json() == {"change": "not_confirmed", "cleared": False}, asked.text


@pytest.mark.parametrize("decision, change", [
    # Staff kept the existing record: this one was not added, and recording it again only opens another review, so
    # the answer sends the person to the ledger rather than to record it again.
    ("keep_existing", "not_confirmed"),
    # Named by the review but no such check here (moved to another barn, or removed): not proven either way.
    ("write_incoming", "not_confirmed"),
])
def test_a_reviewed_duplicate_not_on_the_ledger_is_not_confirmed(decision, change):
    c, db, actor, _ = _held()
    db.sync_conflicts.rows.append({"id": "conflict-1", "barn_id": "barn", "kind": "daily_check", "status": "resolved",
                                   "decision": decision,
                                   "written_id": None if decision == "keep_existing" else "check-gone",
                                   "incoming_client_write_id": "command-one", "queued_by_user_id": actor["id"]})
    asked = _ask(c)
    assert asked.status_code == 200 and asked.json() == {"change": change, "cleared": False}, asked.text


@pytest.mark.parametrize("decision", ["write_incoming", "both_distinct"])
def test_a_check_staff_wrote_from_the_duplicate_review_is_saved(decision):
    """As routes/sync_conflicts._write_held_daily_check writes it: the queued id and its author on the check."""
    c, db, actor, _ = _held()
    db.sync_conflicts.rows.append({"id": "conflict-1", "barn_id": "barn", "kind": "daily_check", "status": "resolved",
                                   "decision": decision, "written_id": "check-written",
                                   "incoming_client_write_id": "command-one", "queued_by_user_id": actor["id"]})
    db.horse_daily_check_logs.rows.append({"id": "check-written", "horse_id": "horse", "barn_id": "barn",
                                           "client_write_id": "command-one", "checked_by_user_id": actor["id"],
                                           "written_from_sync_conflict_id": "conflict-1"})
    asked = _ask(c)
    assert asked.status_code == 200 and asked.json() == {"change": "saved", "cleared": False}, asked.text


def test_someone_elses_check_or_review_under_the_same_id_is_not_this_persons_save():
    c, db, actor, _ = _held()
    db.horse_daily_check_logs.rows.append({"id": "theirs", "horse_id": "horse", "barn_id": "barn",
                                           "client_write_id": "command-one", "checked_by_user_id": "another-person"})
    db.sync_conflicts.rows.append({"id": "conflict-2", "barn_id": "barn", "kind": "daily_check", "status": "open",
                                   "incoming_client_write_id": "command-one", "queued_by_user_id": "another-person"})
    asked = _ask(c)
    assert asked.status_code == 200 and asked.json() == {"change": "not_saved", "cleared": False}, asked.text


def test_another_barns_check_under_the_same_id_is_not_this_persons_save():
    c, db, actor, _ = _held()
    db.horse_daily_check_logs.rows.append({"id": "elsewhere", "horse_id": "horse", "barn_id": "other-barn",
                                           "client_write_id": "command-one", "checked_by_user_id": actor["id"]})
    asked = _ask(c)
    assert asked.status_code == 200 and asked.json() == {"change": "not_saved", "cleared": False}, asked.text


@pytest.mark.parametrize("where", ["last", "applied", "neither"])
def test_a_held_amendment_is_answered_after_the_check_changed(where):
    """As PATCH /horse-ledger/{horse}/daily-checks/{check} writes an applied amendment: a new amended_at, the id as the
    last amendment's, and in the applied list. The drawer asks by the context it opened, the check as it was then, so
    the exit answers although the check has changed since; opening the draft would not (recovery_source_changed)."""
    c, db, actor, _ = _held(AMEND, AMENDMENT)
    check = next(r for r in db.horse_daily_check_logs.rows if r["id"] == "check")
    if where == "last":
        check.update(amended_at="2026-12-20T07:05:00Z", last_amend_client_write_id="amend-one",
                     applied_amend_client_write_ids=["amend-one"])
    elif where == "applied":
        check.update(amended_at="2026-12-20T07:30:00Z", last_amend_client_write_id="amend-later",
                     applied_amend_client_write_ids=["amend-one", "amend-later"])
    else:   # another amendment changed the check; this one never applied
        check.update(amended_at="2026-12-20T07:30:00Z", last_amend_client_write_id="amend-later",
                     applied_amend_client_write_ids=["amend-later"])
    assert c.post("/api/recovery-drafts/open", json=AMEND).status_code == 409   # the form itself can't open it
    asked = _ask(c, AMEND)
    expected = "not_saved" if where == "neither" else "saved"
    assert asked.status_code == 200 and asked.json() == {"change": expected, "cleared": False}, asked.text
    cleared = _ask(c, AMEND, clear=True)
    assert cleared.status_code == 200 and cleared.json() == {"change": expected, "cleared": True}, cleared.text
    _private_words_absent(asked, cleared)


@pytest.mark.parametrize("whose, change", [("mine", "not_confirmed"), ("theirs", "not_saved")])
def test_an_amendment_held_for_review_after_a_newer_edit_is_not_confirmed(whose, change):
    """FF-39-R006 D5: an amendment that arrived after a newer edit is held for staff review and was not applied. Only
    this person's review under the command's id counts."""
    c, db, actor, _ = _held(AMEND, AMENDMENT)
    check = next(r for r in db.horse_daily_check_logs.rows if r["id"] == "check")
    check.update(amended_at="2026-12-20T07:30:00Z", last_amend_client_write_id="amend-later",
                 applied_amend_client_write_ids=["amend-later"])
    db.sync_conflicts.rows.append({"id": "conflict-3", "barn_id": "barn", "kind": "daily_check_amend", "status": "open",
                                   "existing_id": "check", "incoming_client_write_id": "amend-one",
                                   "queued_by_user_id": actor["id"] if whose == "mine" else "another-person"})
    asked = _ask(c, AMEND)
    assert asked.status_code == 200 and asked.json() == {"change": change, "cleared": False}, asked.text
    _private_words_absent(asked)


def test_the_held_exit_still_refuses_someone_who_may_not_amend_the_check():
    c, db, actor, _ = _held(AMEND, AMENDMENT)
    check = next(r for r in db.horse_daily_check_logs.rows if r["id"] == "check")
    check.update(amended_at="2026-12-20T07:05:00Z", last_amend_client_write_id="amend-one")
    actor.update(role="groom")   # no longer management, and the check is someone else's
    asked = _ask(c, AMEND)
    assert asked.status_code == 404 and asked.json()["detail"]["code"] == "recovery_denied", asked.text


def test_the_exit_is_only_for_a_daily_check_draft_that_holds_a_command():
    c, db, actor = client()
    db.horses.rows.append({"id": "horse", "barn_id": "barn"})
    assert _ask(c).status_code == 404   # no draft
    opened = open_draft(c, **NEW)
    typed = {"check_type": "general", "status": "ok", "notes": "typed"}
    assert put(c, opened, encrypted(opened, typed)).status_code == 200
    plain = _ask(c)
    assert plain.status_code == 409 and plain.json()["detail"]["code"] == "held_check_not_held", plain.text
    assert _ask(c, clear=True).status_code == 409
    row = next(r for r in db[DRAFTS].rows if r["draft_id"] == opened["draft_id"])
    assert row["state"] == "active"   # nothing cleared
    # Another form's adapter is still refused, as before.
    other = c.post(HELD, json={"adapter": "invoice_composer", "subject_id": None, "record_id": None,
                               "source_version": None, "clear": False})
    assert other.status_code == 404 and other.json()["detail"]["code"] == "recovery_not_found", other.text
