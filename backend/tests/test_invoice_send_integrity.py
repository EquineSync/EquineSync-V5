"""Billing audit regressions: real routes, fake persistence and no provider calls."""
import hashlib

import pytest
from pymongo.errors import DuplicateKeyError

import routes.billing as billing
from test_barn_invoice_payments import _admin, _billing_client, _Collection, _FakeDB, _invoice_body, _owner


class UniqueAttempts(_Collection):
    async def insert_one(self, doc):
        if any(row.get("_id") == doc.get("_id") for row in self.rows):
            raise DuplicateKeyError("duplicate send command")
        await super().insert_one(doc)


@pytest.fixture
def setup(monkeypatch):
    db = _FakeDB()
    db.invoice_send_attempts = UniqueAttempts()
    db.users.rows.append({"id": "owner-1", "full_name": "Synthetic Owner", "role": "horse_owner", "barn_id": "barn-1", "minor_status": "adult"})
    calls = []

    async def resolve(*args, **kwargs):
        return {"deliveries": [{"user_id": "owner-1", "address": "owner@example.invalid"}], "held": []}

    async def send(*args, **kwargs):
        calls.append(args)
        return {"status": "sent", "id": "synthetic-provider-receipt", "dev": False}

    async def audit(**kwargs):
        db.audit_log.rows.append({k: v for k, v in kwargs.items() if k not in {"_db", "request"}})

    monkeypatch.setattr(billing, "resolve_delivery_recipients", resolve)
    monkeypatch.setattr(billing, "mailer_send", send)
    monkeypatch.setattr(billing.audit, "record", audit)
    client, _ = _billing_client(_admin(), db)
    return db, client, calls


def create_draft(client, **kwargs):
    response = client.post("/api/invoices", json=_invoice_body(status="draft", **kwargs))
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("value", [None, "", "   "])
def test_missing_due_date_is_allowed_only_as_private_draft(setup, value):
    db, client, calls = setup
    draft = create_draft(client, due_date=value)
    assert draft["due_date"] is None
    denied = client.post(f"/api/invoices/{draft['id']}/send", json={"request_id": "missing-date"})
    assert denied.status_code == 422
    assert db.invoices.rows[0]["status"] == "draft"
    assert db.invoices.rows[0]["items"] == draft["items"]
    assert not db.invoice_send_attempts.rows and not calls and not db.notifications.rows
    assert client.post("/api/invoices", json=_invoice_body(due_date=value)).status_code == 422
    assert _billing_client(_owner(), db)[0].get("/api/invoices").json() == []


@pytest.mark.parametrize("value", ["2026-02-30", "10/20/2026", "20261020", "2026-10-20T00:00:00Z", " 2026-10-20", "2026-1-2"])
def test_invalid_supplied_due_date_never_creates_an_invoice(setup, value):
    db, client, _ = setup
    assert client.post("/api/invoices", json=_invoice_body(status="draft", due_date=value)).status_code == 422
    assert not db.invoices.rows and not db.counters.rows


def test_legacy_invalid_due_date_blocks_send_and_explicit_date_repairs_draft(setup):
    db, client, calls = setup
    draft = create_draft(client)
    db.invoices.rows[0]["due_date"] = "2026-02-30"
    url = f"/api/invoices/{draft['id']}/send"
    assert client.post(url, json={"request_id": "legacy-date"}).status_code == 422
    response = client.post(url, json={"request_id": "legacy-date", "due_date": "2026-10-31"})
    assert response.status_code == 200
    assert response.json()["due_date"] == "2026-10-31"
    assert len(calls) == 1
    assert client.post(url, json={"request_id": "redate-issued", "due_date": "2026-11-30"}).status_code == 409


@pytest.mark.parametrize("result, expected, accepted", [
    ({"status": "sent", "id": "provider-1", "dev": False}, "provider_accepted", 1),
    ({"status": "dev_logged", "dev": True}, "disabled", 0),
    ({"status": "sandbox", "dev": True, "error": "private provider text"}, "sandbox", 0),
    ({"status": "error", "error": "private provider text"}, "failed", 0),
    ({"status": "sent", "id": None}, "unknown", 0),
    ({"status": "sent", "id": "dev-id", "dev": True}, "unknown", 0),
    ({"ok": True}, "unknown", 0),
])
def test_mailer_outcome_controls_response_persistence_and_audit(setup, monkeypatch, result, expected, accepted):
    db, client, _ = setup

    async def send(*args, **kwargs):
        return result

    monkeypatch.setattr(billing, "mailer_send", send)
    draft = create_draft(client)
    response = client.post(f"/api/invoices/{draft['id']}/send", json={"request_id": "outcome"})
    assert response.status_code == 200, response.text
    receipt = response.json()["delivery"]
    assert receipt["inbox"] is True and receipt["in_app"]["status"] == "created"
    assert receipt["emails"] == accepted
    assert receipt["email"]["status"] == expected
    assert receipt["email"]["delivered"] == 0
    assert db.invoices.rows[0]["last_delivery"] == receipt
    entry = next(row for row in db.audit_log.rows if row["action"] == "invoice.sent")
    assert entry["metadata"]["emails"] == accepted
    assert entry["metadata"]["delivery"] == receipt
    assert "private provider text" not in response.text
    assert "owner@example.invalid" not in response.text


def test_actual_no_key_mailer_is_not_counted_as_sent(setup, monkeypatch):
    import mailer
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    monkeypatch.setattr(billing, "mailer_send", mailer.send)
    _, client, _ = setup
    draft = create_draft(client)
    result = client.post(f"/api/invoices/{draft['id']}/send").json()
    assert result["delivery"]["emails"] == 0
    assert result["delivery"]["email"]["status"] == "disabled"


def test_each_channel_is_independent_when_in_app_creation_fails(setup, monkeypatch):
    db, client, calls = setup

    async def fail(*args, **kwargs):
        raise RuntimeError("injected notification storage failure")

    monkeypatch.setattr(db.notifications, "insert_one", fail)
    draft = create_draft(client)
    response = client.post(f"/api/invoices/{draft['id']}/send", json={"request_id": "inbox-fail"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "open"
    assert body["delivery"]["inbox"] is False
    assert body["delivery"]["in_app"]["status"] == "unknown"
    assert body["delivery"]["email"]["provider_accepted"] == 1
    assert len(calls) == 1 and len(db.invoices.rows) == 1


def test_recipient_failure_does_not_discard_other_channel_or_recipient_outcomes(setup, monkeypatch):
    db, client, calls = setup

    async def resolve(*args, **kwargs):
        return {"deliveries": [{"user_id": "one", "address": "one@example.invalid"},
                               {"user_id": "two", "address": "two@example.invalid"}],
                "held": [{"user_id": "three", "reason": "no_address"}]}

    async def send(address, *args, **kwargs):
        calls.append(address)
        if address.startswith("one"):
            raise TimeoutError("ambiguous provider timeout")
        return {"status": "sent", "id": "receipt-two"}

    monkeypatch.setattr(billing, "resolve_delivery_recipients", resolve)
    monkeypatch.setattr(billing, "mailer_send", send)
    draft = create_draft(client)
    body = client.post(f"/api/invoices/{draft['id']}/send").json()
    email = body["delivery"]["email"]
    assert (email["status"], email["attempted"], email["provider_accepted"], email["unknown"], email["held"]) == ("partial", 2, 1, 1, 1)
    assert len(calls) == 2 and len(db.notifications.rows) == 1


def test_same_command_replays_receipt_without_any_new_notification_even_after_payment(setup):
    db, client, calls = setup
    draft = create_draft(client)
    url = f"/api/invoices/{draft['id']}/send"
    command = {"request_id": "stable-command"}
    first = client.post(url, json=command)
    db.invoices.rows[0]["status"] = "paid"
    again = client.post(url, json=command)
    assert first.status_code == again.status_code == 200
    assert first.json() == again.json()
    assert len(calls) == len(db.notifications.rows) == 1
    assert len([e for e in db.audit_log.rows if e["action"] == "invoice.sent"]) == 1
    assert client.post(url, json={**command, "issue_date": "2026-10-13"}).status_code == 409


def test_explicit_new_command_can_retry_a_failed_email_with_truthful_receipt(setup, monkeypatch):
    db, client, calls = setup

    async def send(*args, **kwargs):
        calls.append(args)
        return {"status": "error"} if len(calls) == 1 else {"status": "sent", "id": "accepted-second"}

    monkeypatch.setattr(billing, "mailer_send", send)
    draft = create_draft(client)
    url = f"/api/invoices/{draft['id']}/send"
    first = client.post(url, json={"request_id": "first"}).json()
    replay = client.post(url, json={"request_id": "first"}).json()
    assert replay == first and len(calls) == 1
    second = client.post(url, json={"request_id": "explicit-resend"}).json()
    assert first["delivery"]["emails"] == 0
    assert second["delivery"]["emails"] == 1
    assert second["delivery"]["email"]["delivered"] == 0
    assert len(db.invoices.rows) == 1 and len(calls) == 2


def test_claimed_interrupted_command_is_not_reexecuted(setup):
    db, client, calls = setup
    draft = create_draft(client)
    key = hashlib.sha256(f"barn-1:{draft['id']}:interrupted".encode()).hexdigest()
    db.invoice_send_attempts.rows.append({"_id": key, "status": "processing",
                                        "command": {"issue_date": None, "due_date": None, "actor_id": "admin-1"}})
    response = client.post(f"/api/invoices/{draft['id']}/send", json={"request_id": "interrupted"})
    assert response.status_code == 409
    assert not calls and not db.notifications.rows


def test_lost_receipt_write_after_email_acceptance_does_not_resend(setup, monkeypatch):
    db, client, calls = setup
    draft = create_draft(client)
    client._transport.raise_server_exceptions = False

    async def fail(*args, **kwargs):
        raise RuntimeError("injected receipt write failure")

    monkeypatch.setattr(db.invoice_send_attempts, "update_one", fail)
    url = f"/api/invoices/{draft['id']}/send"
    assert client.post(url, json={"request_id": "lost-receipt"}).status_code == 500
    assert client.post(url, json={"request_id": "lost-receipt"}).status_code == 409
    assert len(calls) == len(db.notifications.rows) == 1
    assert db.invoices.rows[0]["last_delivery"]["email"]["provider_accepted"] == 1


def test_send_command_remains_barn_and_role_scoped(setup):
    db, client, calls = setup
    draft = create_draft(client)
    url = f"/api/invoices/{draft['id']}/send"
    assert _billing_client(_owner(), db)[0].post(url, json={"request_id": "scoped"}).status_code == 403
    assert _billing_client(_admin(barn_id="barn-2"), db)[0].post(url, json={"request_id": "scoped"}).status_code == 404
    assert not calls and not db.invoice_send_attempts.rows


def test_invoice_paid_after_claim_is_never_reopened_or_notified(setup, monkeypatch):
    db, client, calls = setup
    draft = create_draft(client)
    original_claim = db.invoice_send_attempts.insert_one

    async def claim_then_pay(doc):
        await original_claim(doc)
        db.invoices.rows[0]["status"] = "paid"

    monkeypatch.setattr(db.invoice_send_attempts, "insert_one", claim_then_pay)
    url = f"/api/invoices/{draft['id']}/send"
    first = client.post(url, json={"request_id": "payment-race"})
    retry = client.post(url, json={"request_id": "payment-race"})
    assert first.status_code == retry.status_code == 409
    assert first.json() == retry.json()
    assert db.invoices.rows[0]["status"] == "paid"
    assert not calls and not db.notifications.rows


def test_failure_of_auxiliary_audit_cannot_lose_a_completed_receipt(setup, monkeypatch):
    db, client, calls = setup
    draft = create_draft(client)
    client._transport.raise_server_exceptions = False

    async def fail(**kwargs):
        raise RuntimeError("injected audit failure")

    monkeypatch.setattr(billing.audit, "record", fail)
    url = f"/api/invoices/{draft['id']}/send"
    assert client.post(url, json={"request_id": "audit-outage"}).status_code == 200
    replay = client.post(url, json={"request_id": "audit-outage"})
    assert replay.status_code == 200
    assert replay.json()["delivery"]["email"]["provider_accepted"] == 1
    assert len(calls) == len(db.notifications.rows) == 1


def test_invoice_notice_and_email_target_exact_invoice_without_expanding_recipient_authority(setup, monkeypatch):
    from urllib.parse import parse_qs, urlsplit
    db, client, _ = setup
    urls = []
    async def mail(*args, **kwargs):
        urls.append(kwargs['variables']['invoice_url'])
        return {"status": "sent", "id": "synthetic-provider-receipt", "dev": False}
    monkeypatch.setattr(billing, 'mailer_send', mail)
    draft = create_draft(client)
    sent = client.post(f"/api/invoices/{draft['id']}/send", json={"request_id": "exact-deep-link"})
    assert sent.status_code == 200, sent.text
    notice = db.notifications.rows[0]
    assert notice['user_id'] == 'owner-1'
    assert urlsplit(notice['link']).path == '/my-bills'
    assert parse_qs(urlsplit(notice['link']).query) == {'invoice_id': [draft['id']], 'facility_id': ['barn-1']}
    assert parse_qs(urlsplit(urls[0]).query) == parse_qs(urlsplit(notice['link']).query)
    assert _billing_client(_owner(id='other-owner'), db)[0].get('/api/invoices').json() == []
    assert _billing_client(_owner(barn_id='barn-2'), db)[0].get('/api/invoices').json() == []
