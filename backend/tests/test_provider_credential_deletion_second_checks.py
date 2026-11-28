"""A deleted provider's licence checks (board #1708, PR #1711): the checks that sit beside a second check.

Three places in this change have two checks doing one job, so the tests in
test_provider_credential_account_deletion.py passed with either check alone (the heavy run of 27 Nov 2026 at c39be4c8
left one of each pair standing as a surviving mutant). Each test here sets up the case only one of the pair decides:

- a decision on a kept record is refused as a deleted account's first, before any other reason the request gives;
- a support admin's list leaves out an account deleted while the list was being read;
- a legal hold stops the deletion only for the notice the deletion would change, not for another notice about the
  same request.

Tests only: no source file and no other test file changes with this file.
"""
from __future__ import annotations

import pytest

import test_provider_credential_account_deletion as deletion
import test_provider_credentials as tpc
from core import provider_booking_requests as pbr
from core import provider_credentials as pc
from test_legal_hold_blocks_deletion import _place
from test_provider_credential_account_deletion import (
    GONE, SUPPORT_ADMIN, _claim, _delete_the_vet, _listed, _three, _warned_request_and_its_notice)
from test_provider_credential_rejection_answer import ADMIN2, _h, _row, _verify

# The same application, database and stood-in step-up as the deletion tests use.
db = deletion.db
step_ups = deletion.step_ups


# ---- the decision: the account's deletion is the reason given, whatever else is wrong with the request ---------------

@pytest.mark.parametrize("wrong", ["a revision read before the deletion", "a decision its status doesn't allow",
                                   "no reason given"])
def test_a_decision_on_a_kept_record_is_refused_as_a_deleted_accounts_before_any_other_reason(
        client, db, step_ups, wrong):
    """The decision reads the account twice: when the request arrives, and again just before its write. The second
    read alone still refuses a well-formed request, but a request with something else wrong would be answered with
    that other reason ("changed since you loaded it", "that decision can't be made on it", "A reason is required"),
    and the reviewer would never be told the account was deleted. The first read answers first."""
    verified, _, _ = _three(client, db)
    loaded = _row(db, verified)["revision"]                          # what a reviewer's open page holds
    _delete_the_vet(client, db)
    kept = _row(db, verified)
    assert kept["status"] == pc.VERIFIED and kept["revision"] != loaded
    body = {"a revision read before the deletion": {"action": "suspend", "reason": "Board notice",
                                                    "expected_revision": loaded},
            "a decision its status doesn't allow": {"action": "verify", **tpc.VERIFY, "expires_at": tpc.future(),
                                                    "expected_revision": kept["revision"]},
            "no reason given": {"action": "suspend", "expected_revision": kept["revision"]}}[wrong]
    out = client.post(f"/api/admin/provider-credentials/{verified}/decision", headers=_h(ADMIN2), json=body)
    assert out.status_code == 409 and out.json()["detail"] == GONE, out.text
    assert _row(db, verified) == kept


# ---- the support admin's list: an account deleted while the list is being read --------------------------------------

@pytest.mark.parametrize("status", ["pending_review", "verified"])
def test_an_account_deleted_while_the_list_is_read_is_left_out_of_a_support_admins_list(
        client, db, step_ups, monkeypatch, status):
    """The list's query leaves out the providers whose account is deleted, as read before the query runs. An account
    deleted after that read still has its rows in what the query returns, so the rows are checked against the
    accounts once more before they are shown. Here the account is deleted between the two reads."""
    theirs = _claim(client, "SYN-1101")
    if status == "verified":
        _verify(client, db, theirs)
    real, calls = pc.deleted_provider_ids, []

    async def deleted_just_after_the_first_read(database, ids):
        found = await real(database, ids)
        calls.append(sorted(found))
        if len(calls) == 1:
            db.users.update_one({"id": tpc.VET}, {"$set": {"account_status": "deleted"}})
        return found

    monkeypatch.setattr(pc, "deleted_provider_ids", deleted_just_after_the_first_read)
    assert _listed(client, SUPPORT_ADMIN, status) == ({}, 0)
    assert calls == [[], [tpc.VET]]                                  # alive when the query was built, deleted after
    assert "provider_deleted_at" not in _row(db, theirs)             # and nothing had been closed yet
    monkeypatch.setattr(pc, "deleted_provider_ids", real)
    assert _listed(client, ADMIN2, status)[1] == 1                   # a decider still reads it


# ---- legal holds: only the notice the deletion would change ---------------------------------------------------------

def test_a_hold_on_another_notice_about_the_same_request_does_not_stop_the_deletion(client, db, step_ups):
    """The deletion changes one kind of notice: the owner side's notice that a request was sent, which is the one
    that carries the credential warning. The hold check reads the same notices and no others, so a hold on a
    different notice about the same request, even one that quotes the warning word for word, keeps nothing waiting
    and that notice is left exactly as it was. (No other notice quotes the warning today; the notice here is seeded,
    as it is in test_a_delivered_notice_keeps_its_warning_without_the_label_the_provider_typed.)"""
    asked = _warned_request_and_its_notice(db, tpc.VET, tpc.OWNER)
    other = {**asked, "id": "n-accepted", "event_type": "provider_booking_request.accepted",
             "title": "Dr Synthetic accepted the request about Comet"}
    db.notifications.insert_one(dict(other))
    _place(db, collection="notifications", record_id=other["id"])
    _delete_the_vet(client, db)                                      # not refused: the held notice isn't changed
    assert db.notifications.find_one({"id": other["id"]}, {"_id": 0}) == other
    rewritten = db.notifications.find_one({"id": asked["id"]})["summary"]
    assert "Dr S, DVM" not in rewritten and rewritten.endswith("Warning: Veterinary licence (US-KY) reads suspended.")
    assert pbr.SHARE_ASKED_EVENT == asked["event_type"] != other["event_type"]
