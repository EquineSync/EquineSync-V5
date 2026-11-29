"""#1768: a trainer-package refund command whose answer was lost is settled only by a refund on its own purchase.

The editor-command path keeps a receipt per command (`registered_editor_command_receipts`). When a command's answer is
lost, its receipt stays pending, and reading it again runs `reconcile` (`core/finance_editor_commands.py`), which looks
for the financial effect the command made. For a trainer-package refund it matched a completed `refund` effect by the
command's request id and the trainer alone, on any of the trainer's purchases: given a completed refund on purchase X
under request id R, a pending command R on purchase Y read "completed" with X's id (the independent read of #1765).

No path today leaves that state: the receipt key is the trainer, adapter, action and request id, a second command under
R with other input is refused (`editor_command_mismatch`), receipts are never removed, and a direct refund claims under
a fresh id. So this is defence in depth: the receipt is settled by its own purchase's effect because the query says so,
not because nothing else could share its request id.

A trainer-package refund command always carries its purchase: the screens open the editor with `recordId` = the
purchase (`TrainerPackagesPanel.jsx`, `TrainerRefundDue.jsx`), and the editor's own check refuses a command whose
`record_id` is not one of the trainer's purchases (`core/recovery_finance.authorize`). `reconcile` now matches that
purchase too.

Each test stores a pending command receipt and the purchases' effects directly, as a lost answer leaves them, then reads
the receipt through the real editor-command route on a real MongoDB. The provider-invoice rail is not covered here: its
commands carry no invoice id to match (#1768 stays open for it)."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from test_onboarding_recovery_commands import run_db  # noqa: E402

TRAINER = {"id": "trainer-1768", "role": "trainer", "barn_id": "barn-1768", "full_name": "Trainer 1768",
           "email": "trainer-1768@fixtures.equinesync.invalid", "minor_status": "adult", "birthdate": "1980-01-01",
           "account_status": "active"}
ADAPTER, ACTION = "trainer_package_refund", "refund"
REQUEST = "editor-1768-refund"
THIS, OTHER = "purchase-1768-this", "purchase-1768-other"
SOURCE_VERSION = "everyday-editor:v1"


def _purchase(purchase_id, effects=()):
    return {"id": purchase_id, "barn_id": TRAINER["barn_id"], "trainer_user_id": TRAINER["id"], "status": "active",
            "amount_cents": 10000, "financial_effects": list(effects)}


def _completed_refund(request_id=REQUEST):
    return {"id": f"effect-{request_id}", "request_id": request_id, "actor_id": TRAINER["id"], "kind": "refund",
            "state": "completed", "started_at": "2026-11-28T23:00:00+00:00", "completed_at": "2026-11-28T23:00:01+00:00",
            "provider_id": "re_test_1768"}


async def _pending_receipt(db, record_id):
    """The receipt a refund command on `record_id` leaves when its answer is lost."""
    from core.editor_commands import identity
    key = identity(TRAINER, ADAPTER, ACTION, REQUEST)
    await db.registered_editor_command_receipts.insert_one({
        **key, "context": {"adapter": ADAPTER, "subject_id": record_id, "record_id": record_id,
                           "source_version": SOURCE_VERSION},
        "fingerprint": "fingerprint-1768", "base_version": "base-1768", "state": "pending",
        "started_at": datetime.now(timezone.utc).isoformat()})
    return key


def _client(db):
    from routes import trainer_billing_packages

    async def current():
        return dict(TRAINER)

    app = FastAPI()
    app.include_router(trainer_billing_packages.build_router(db=db, get_current_user=current), prefix="/api")
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


async def _read_receipt(db):
    async with _client(db) as c:
        return await c.get(f"/api/editor-commands/{ADAPTER}/{ACTION}/{REQUEST}")


@pytest.mark.requires_mongo
def test_a_completed_refund_on_another_purchase_is_not_this_commands_receipt(_require_mongo):
    async def check(db):
        await db.users.insert_one(dict(TRAINER))
        await db.trainer_package_purchases.insert_many([_purchase(THIS), _purchase(OTHER, [_completed_refund()])])
        key = await _pending_receipt(db, THIS)
        r = await _read_receipt(db)
        assert r.status_code == 200, r.text[:300]
        assert r.json()["state"] == "pending", r.json()
        stored = await db.registered_editor_command_receipts.find_one({"_id": key["_id"]})
        assert stored["state"] == "pending" and "result" not in stored, stored

    run_db(check)


@pytest.mark.requires_mongo
def test_a_lost_answer_on_its_own_purchase_still_reconciles(_require_mongo):
    async def check(db):
        await db.users.insert_one(dict(TRAINER))
        await db.trainer_package_purchases.insert_many([_purchase(THIS, [_completed_refund()]), _purchase(OTHER)])
        key = await _pending_receipt(db, THIS)
        r = await _read_receipt(db)
        assert r.status_code == 200, r.text[:300]
        assert r.json()["state"] == "completed", r.json()
        assert r.json()["result"]["id"] == THIS
        stored = await db.registered_editor_command_receipts.find_one({"_id": key["_id"]})
        assert stored["state"] == "completed" and stored["result"]["id"] == THIS

    run_db(check)


@pytest.mark.requires_mongo
def test_with_a_completed_refund_on_both_purchases_the_receipt_names_its_own(_require_mongo):
    """Both purchases carry a completed refund under the same request id (a state seeded directly; see the module
    docstring): the receipt is settled by its own purchase's effect, never by the other's, whichever row the database
    returns first."""
    async def check(db):
        await db.users.insert_one(dict(TRAINER))
        await db.trainer_package_purchases.insert_many([_purchase(OTHER, [_completed_refund()]),
                                                        _purchase(THIS, [_completed_refund()])])
        await _pending_receipt(db, THIS)
        r = await _read_receipt(db)
        assert r.status_code == 200, r.text[:300]
        assert (r.json()["state"], r.json()["result"]["id"]) == ("completed", THIS), r.json()

    run_db(check)
