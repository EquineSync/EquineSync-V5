"""R008-a: a decision about one pending amendment through the mounted training/billing APIs."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from threading import Barrier, Event
from unittest.mock import AsyncMock

import pytest

from core import trainer_billing_authority as tba
from .test_lesson_booking_requests import db, h, ok  # noqa: F401 (shared native db fixture)
from .test_trainer_billing_authority import terms

ROOT = "/api/billing/trainer-bindings"
TRAINER, PAYER = "trainer_br", "rider_br"


def propose(client, request_id, **fields):
    payload = terms(payer_user_id=PAYER, beneficiary={"kind": "rider", "id": "r_a"},
                    request_id=request_id, **fields)
    return ok(client.post(ROOT, headers=h(TRAINER), json=payload))


def workspace(client, who):
    return ok(client.get(ROOT, headers=h(who)))["agreements"]


def respond(client, row, version, accept=True):
    return client.post(f"{ROOT}/agreements/{row['id']}/respond", headers=h(PAYER),
                       json={"version": version, "accept": accept, "confirmed": True})


def reviewed_comparison(row):
    # Orthogonal route tests exercise the advertised wire shape on both sides of the
    # schema change. The comparison contract tests send fixed payloads independently.
    from routes.trainer_billing_authority import WithdrawIn
    if "comparison_version" in WithdrawIn.model_fields:
        return {"comparison_version": row.get("current_version")}
    return {}


def withdraw(client, row, who=TRAINER, **changes):
    return client.post(f"{ROOT}/agreements/{row['id']}/withdraw", headers=h(who), json={
        "request_id": "withdraw-amendment-002", "revision": row["revision"], "version": 2,
        "confirmed": True, **reviewed_comparison(row), **changes,
    })


def both_read(client, initial, status):
    for who in (TRAINER, PAYER):
        row, = workspace(client, who)
        assert (row["id"], row["status"], row["revision"]) == (initial["id"], "active", initial["revision"] + 1)
        original, proposal = row["versions"]
        assert original == initial["versions"][0]
        expected = initial["versions"][1]
        assert {k: proposal[k] for k in expected if k != "status"} == {k: v for k, v in expected.items() if k != "status"}
        assert (proposal["version"], proposal["status"]) == (2, status)
        assert proposal["responded_by"] == (TRAINER if status == "withdrawn" else PAYER)
        assert datetime.fromisoformat(proposal["responded_at"]).tzinfo is not None


def financial_records(db):
    return {name: list(db[name].find().sort("_id", 1)) for name in (
        "invoices", "trainer_invoice_schedules", "lessons", "lesson_allowance_uses",
        "trainer_package_purchases", "notifications",
    )}


@pytest.fixture
def pending(client, db, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,agreement_changes")
    start = date.today().replace(day=1)
    next_month = (start + timedelta(days=32)).replace(day=1)
    end = next_month - timedelta(days=1)
    first = propose(client, "initial-contract-001", price_cents=12000, allowance_count=4,
                    allowance_period="monthly", effective_from=start.isoformat(), effective_through=end.isoformat())
    row, = workspace(client, PAYER)
    ok(respond(client, row, 1))
    ids = {"program_id": first["program_id"], "agreement_id": first["agreement_id"]}
    propose(client, "revised-contract-002", **ids, source_version="2", price_cents=30000, allowance_count=5,
            allowance_period="monthly", effective_from=next_month.isoformat(),
            reviewed_terms="Five private lessons each calendar month for the named rider.")
    row, = workspace(client, TRAINER)
    assert [v["status"] for v in row["versions"]] == ["accepted", "pending"]
    accepted = row["versions"][0]
    assert accepted["accepted_source_hash"] == accepted["source_hash"]
    assert accepted["accepted_pricing_disclosure_hash"] == accepted["pricing_disclosure"]["hash"]

    # Real authorized records. Only the issued invoice's delivery boundary is intercepted.
    notification = AsyncMock(return_value={"inbox": False, "email": {"status": "disabled"}})
    monkeypatch.setattr("routes.billing.notify_owner_billing", notification)
    invoice = ok(client.post("/api/billing/trainer-invoices", headers=h(TRAINER), json={
        **ids, "agreement_version": 1, "request_id": "issue-existing-invoice",
        "service_from": start.isoformat(), "service_through": end.isoformat(), "due_date": end.isoformat(),
        "confirmed": True}))
    adjustment = {"kind": "discount", "amount_cents": 4000, "evidence_reference": "synthetic-discount-001"}
    path = f"/api/invoices/{invoice['id']}"
    preview = ok(client.get(path + "/financial-adjustment-preview", headers=h(TRAINER), params=adjustment))
    ok(client.post(path + "/financial-adjustments", headers=h(TRAINER), json={
        **adjustment, "confirmed": True, "reason": "Reviewed synthetic discount", "request_id": "discount-record-001",
        "preview_token": preview["preview_token"]}))
    ok(client.post("/api/billing/trainer-invoice-schedules", headers=h(TRAINER), json={
        **ids, "agreement_version": 1, "request_id": "pin-original-schedule", "starts_on": start.isoformat(),
        "due_day": 15, "enabled": True, "confirmed": True}))
    lesson = ok(client.post("/api/lessons", headers=h(TRAINER), json={
        "rider_id": "r_a", "start_time": (next_month + timedelta(days=5)).isoformat() + "T12:00:00+00:00",
        "duration_min": 45}))
    before = financial_records(db)
    assert before["invoices"][0]["financial_ledger"]["entries"][0]["amount_cents"] == 4000
    assert before["trainer_invoice_schedules"][0]["source_hash"] == accepted["source_hash"]
    assert before["lessons"][0]["id"] == lesson["id"]
    yield row
    assert financial_records(db) == before
    notification.assert_awaited_once()


def test_trainer_withdraws_only_reviewed_amendment_and_both_parties_read_it(client, pending):
    family = ok(client.get("/api/my-lessons", headers=h(PAYER)))
    assert [a["count"] for a in family["allowances"] if a["kind"] == "contract_allowance"] == [4]
    assert [lesson["status"] for lesson in family["lessons"]] == ["scheduled"]
    response = withdraw(client, pending)
    assert response.status_code == 200, response.text
    both_read(client, pending, "withdrawn")
    assert respond(client, pending, 2).status_code == 409
    after = ok(client.get("/api/my-lessons", headers=h(PAYER)))
    assert (after["lessons"], after["allowances"]) == (family["lessons"], family["allowances"])
    invoice, = ok(client.get("/api/billing/trainer-invoices", headers=h(PAYER)))
    assert invoice["financial_projection"]["remaining_service_amount_cents"] == 8000


def test_lost_reply_recovers_original_withdrawal_even_after_another_proposal(client, pending, monkeypatch):
    sent = withdraw(client, pending)
    assert sent.status_code == 200, sent.text  # Simulate losing this HTTP result at the client boundary.
    key = "withdraw-amendment-002"
    path = f"{ROOT}/receipts/{key}?operation=withdraw_proposal"
    receipt = ok(client.get(path, headers=h(TRAINER)))
    assert (receipt["state"], receipt["request_id"], receipt["agreement_id"], receipt["version"]) == (
        "complete", key, pending["id"], 2)
    propose(client, "replacement-proposal-003", agreement_id=pending["id"], program_id=pending["program_id"],
            source_version="3", effective_from=pending["versions"][1]["effective_from"])
    before = workspace(client, TRAINER)
    assert [(v["version"], v["status"]) for v in before[0]["versions"]] == [(1, "accepted"), (2, "withdrawn"), (3, "pending")]
    assert ok(withdraw(client, pending)) == sent.json()
    assert ok(client.get(path, headers=h(TRAINER))) == receipt
    wrong_command = withdraw(client, before[0], request_id="new-key-for-decided-amendment")
    assert wrong_command.status_code == 409, wrong_command.text
    assert withdraw(client, pending, revision=before[0]["revision"]).status_code == 409
    assert withdraw(client, pending, version=3).status_code == 409
    for outsider in (PAYER, "trainer_2"):
        assert client.get(path, headers=h(outsider)).status_code in (403, 404)
        assert withdraw(client, pending, outsider).status_code in (403, 404)
    assert workspace(client, TRAINER) == before
    monkeypatch.setenv("TRAINING_FEATURES", "lessons")
    assert withdraw(client, pending).status_code == 404
    assert workspace(client, TRAINER)[0]["versions"] == before[0]["versions"]


@pytest.mark.parametrize("case", ["stale", "accepted-original", "unconfirmed", "switch-off", "payer", "other-trainer"])
def test_refused_withdrawal_keeps_the_reviewed_versions(client, pending, monkeypatch, case):
    original = workspace(client, PAYER)
    if case == "switch-off":
        monkeypatch.setenv("TRAINING_FEATURES", "lessons")
    changes = {"stale": {"revision": pending["revision"] - 1}, "accepted-original": {"version": 1},
               "unconfirmed": {"confirmed": False}}.get(case, {})
    who = {"payer": PAYER, "other-trainer": "trainer_2"}.get(case, TRAINER)
    result = withdraw(client, pending, who, **changes)
    expected = {"stale": (409,), "accepted-original": (409,), "unconfirmed": (422,), "switch-off": (404,)}
    assert result.status_code in expected.get(case, (403, 404)), result.text
    assert workspace(client, PAYER)[0]["versions"] == original[0]["versions"]
    assert workspace(client, TRAINER)[0]["revision"] == pending["revision"]


def test_payer_acceptance_wins_and_rejects_withdrawal_with_fresh_revision(client, pending):
    ok(respond(client, pending, 2))
    current, = workspace(client, TRAINER)
    result = withdraw(client, current)
    assert result.status_code == 409, result.text
    both_read(client, pending, "accepted")
    ok(respond(client, current, 2))
    assert workspace(client, TRAINER) == [current]


def test_withdrawal_wins_while_payer_has_already_read_pending_version(client, pending, monkeypatch):
    # Stop after the payer's real subject check. The payer has read revision N but holds no program lock.
    checked, resume = Event(), Event()
    original = tba.subject

    async def pause_payer(db, user, *args, **kw):
        authorized = await original(db, user, *args, **kw)
        if user["id"] == PAYER and not checked.is_set():
            checked.set()
            if not await asyncio.to_thread(resume.wait, 15):
                raise RuntimeError("Test did not release payer response")
        return authorized

    monkeypatch.setattr(tba, "subject", pause_payer)
    with ThreadPoolExecutor(max_workers=1) as pool:
        acceptance = pool.submit(respond, client, pending, 2)
        try:
            assert checked.wait(10), "Payer did not reach the pre-write subject check"
            winner = withdraw(client, pending)
        finally:
            resume.set()
        loser = acceptance.result(timeout=15)
    assert winner.status_code == 200, winner.text
    assert loser.status_code == 409, loser.text
    both_read(client, pending, "withdrawn")


def test_two_submissions_of_one_command_settle_one_version_once(client, pending):
    barrier = Barrier(2, timeout=10)

    def submit():
        barrier.wait()
        return withdraw(client, pending)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(submit) for _ in range(2)]
        replies = [future.result(timeout=20) for future in futures]
    assert 200 in [r.status_code for r in replies], [r.text for r in replies]
    assert all(r.status_code in (200, 409) for r in replies)
    both_read(client, pending, "withdrawn")
    assert ok(withdraw(client, pending)) == next(r.json() for r in replies if r.status_code == 200)
    both_read(client, pending, "withdrawn")


def test_pending_first_version_is_not_an_amendment(client, db, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "agreement_changes")
    propose(client, "initial-not-amendment")
    row, = workspace(client, TRAINER)
    result = withdraw(client, row, version=1)
    assert result.status_code == 409, result.text
    assert workspace(client, TRAINER) == [row]
    ok(respond(client, row, 1))  # the ordinary first-version response is still available


def test_workspace_offers_withdrawal_only_to_the_proposing_program_owner(client, pending):
    grant = client.post(f"{ROOT}/programs/{pending['program_id']}/grants", headers=h(TRAINER), json={
        "grantee_user_id": "trainer_2", "actions": ["read_issuer"], "effective_from": date.today().isoformat(),
        "source_reference": "Synthetic delegated program reader", "confirmed": True})
    ok(grant)
    delegated, = workspace(client, "trainer_2")
    assert delegated["id"] == pending["id"] and delegated["versions"] == pending["versions"]
    assert pending.get("can_withdraw_proposal") is True
    assert not delegated.get("can_withdraw_proposal") and not workspace(client, PAYER)[0].get("can_withdraw_proposal")
    assert withdraw(client, pending, "trainer_2").status_code in (403, 404)
    assert workspace(client, TRAINER) == [pending]


def test_withdrawal_cannot_use_the_request_key_of_the_original_proposal(client, pending):
    path = ROOT + "/receipts/revised-contract-002"
    before = ok(client.get(path, headers=h(TRAINER)))
    refused = withdraw(client, pending, request_id="revised-contract-002")
    assert refused.status_code == 409, refused.text
    assert ok(client.get(path, headers=h(TRAINER))) == before
    assert workspace(client, TRAINER) == [pending]


def test_an_old_proposal_number_cannot_withdraw_its_pending_replacement(client, pending):
    ok(respond(client, pending, 2, accept=False))
    propose(client, "replacement-after-decline", agreement_id=pending["id"], program_id=pending["program_id"],
            source_version="3", effective_from=pending["versions"][1]["effective_from"])
    current, = workspace(client, TRAINER)
    assert [(v["version"], v["status"]) for v in current["versions"]] == [(1, "accepted"), (2, "declined"), (3, "pending")]
    refused = withdraw(client, current, version=2)
    assert refused.status_code == 409, refused.text
    assert workspace(client, TRAINER) == [current]
    assert workspace(client, PAYER)[0]["versions"] == current["versions"]
