"""FC-9 through the assembled facility Billing routes with fictional tax sources."""
import ast
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path
import re
from threading import Event
from unittest.mock import AsyncMock

import pytest
from motor.motor_asyncio import AsyncIOMotorCollection

from core import invoice_documents
from core.auth import create_token
from test_invoice_documents import pdf_text

BARN = "tc-barn"
HOME = "issuer-home"
FLAG = "facility_invoice_tax_details"
ISSUE = "2026-10-17"
DUE = "2026-11-02"
INVOICES = "/api/invoices"
TAX_VERSIONS = "facility_invoice_tax_versions"
EXEMPTION_EVIDENCE = "facility_tax_exemption_evidence"
RESPONSIBILITIES = "/api/billing/responsibilities"


@pytest.fixture
def billing(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    monkeypatch.setenv("FINANCE_FEATURES", FLAG)
    from routes import billing as routes

    notify = AsyncMock(return_value={"emails": 0, "inbox": False})
    notify.original_notifier = routes.notify_owner_barn_invoice
    monkeypatch.setattr("routes.billing.notify_owner_barn_invoice", notify)
    def no_payment_provider(*args, **kwargs):
        pytest.fail("No payment provider belongs in tax review or issuance")

    monkeypatch.setattr("routes.billing.stripe_client", no_payment_provider)
    db.barns.insert_many([
        {"id": BARN, "name": "TC Barn", "status": "active", "timezone": "America/Chicago", "profile_in_barns": True},
        {"id": HOME, "name": "Issuer home", "status": "active", "timezone": "UTC", "profile_in_barns": True},
    ])
    actors = {
        "issuer": ("horse_owner", HOME), "owner": ("barn_owner", BARN),
        "payer": ("horse_owner", BARN), "preparer": ("groom", BARN),
        "minor": ("barn_manager", BARN),
    }
    db.users.insert_many([
        {"id": user, "barn_id": barn, "role": role, "full_name": user.title(),
         "email": f"{user}@example.invalid", "email_verified": True,
         "minor_status": "minor_13_to_17" if user == "minor" else "adult",
         "account_status": "active", "role_status": "active"}
        for user, (role, barn) in actors.items()
    ])
    db.account_memberships.insert_one({
        "id": "tc-issuer-membership", "compatibility_key": f"invite:{BARN}:issuer:barn_manager",
        "user_id": "issuer", "source": "invite", "account_type": "facility", "account_id": BARN,
        "barn_id": BARN, "role": "barn_manager", "membership_status": "active", "role_status": "active",
        "is_primary": False,
    })
    db.horses.insert_one({"id": "tc-horse", "name": "Fictional Horse", "barn_id": BARN, "owner_id": "payer"})
    headers = {user: {"Authorization": f"Bearer {create_token(user, role, barn)}"}
               for user, (role, barn) in actors.items()}
    headers["active"] = {**headers["issuer"], "X-Active-Barn": BARN}
    return client, db, headers, notify


def source(db, **changes):
    # Fixture stands in for a version published by an authorized facility issuer.
    row = {
        "id": "tc-tax-v1", "version": 1, "barn_id": BARN, "issuer_kind": "facility", "issuer_id": BARN,
        "status": "active", "effective_from": "2026-01-01", "effective_through": "2027-12-31",
        "jurisdiction_code": "TC-FICTION", "jurisdiction_label": "Fictional TC jurisdiction",
        "category_code": "tc-board", "category_label": "Fictional boarding",
        "treatment": "taxable", "rate_basis_points": 625, "currency": "USD",
        "approved_by_user_id": "owner", "approved_by_role": "barn_owner",
        "approved_at": "2026-01-01T00:00:00Z", **changes,
    }
    db[TAX_VERSIONS].insert_one(row)
    return row


def replace_source(db, first):
    db[TAX_VERSIONS].update_one({"id": first["id"]}, {"$set": {"status": "superseded"}})
    source(db, id="tc-tax-v2", version=2, rate_basis_points=800, category_label="Later boarding category")


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def payload(status="draft", **changes):
    return {"request_id": "tc-draft-0001", "status": status, "owner_id": "payer", "horse_id": "tc-horse",
            "issue_date": ISSUE, "due_date": DUE,
            "items": [{"description": "Fictional board", "quantity": 1, "unit_amount": 110}],
            "discount": 10, **changes}


def draft_review(client, headers, draft):
    return client.get(f"{INVOICES}/{draft['id']}/tax-review", headers=headers)


def tax_display(treatment="taxable", rate=625, tax=625):
    return {"jurisdiction_code": "TC-FICTION", "jurisdiction_label": "Fictional TC jurisdiction",
            "category_code": "tc-board", "category_label": "Fictional boarding",
            "treatment": treatment, "rate_basis_points": rate, "taxable_base_cents": 0 if treatment == "exempt" else 10000,
            "tax_cents": tax, "total_cents": 10000 + tax, "currency": "USD"}


def exemption_evidence(horse_id="tc-horse"):
    return {"reference": "private-tc-evidence", "digest": "a" * 64, "issuer_id": BARN, "barn_id": BARN,
            "payer_user_id": "payer", "horse_id": horse_id, "jurisdiction_code": "TC-FICTION",
            "category_code": "tc-board", "effective_from": ISSUE, "effective_through": ISSUE}


def effects(db):
    return {name: list(db[name].find().sort("_id", 1)) for name in (
        "invoices", invoice_documents.COLLECTION, "invoice_create_receipts", "invoice_send_attempts",
        TAX_VERSIONS, EXEMPTION_EVIDENCE, "billing_responsibilities", "notifications",
        "invoice_email_deliveries", "barn_invoice_billing_events", "payment_transactions",
    )}


def test_mongo_invoice_message_projection_preserves_explicit_id(mongo_db):
    messages = mongo_db.invoice_email_messages
    message = {"_id": "test-projection-message", "dispatch_id": "test-projection-dispatch", "extra": "omit"}
    scope = {"_id": {"$in": [message["_id"]]}}
    assert messages.insert_one(message).inserted_id == message["_id"]
    assert messages.find_one(scope) == message
    assert messages.find_one({"_id": "test-unmatched-message"}) is None
    assert list(messages.find(scope, {"_id": 0, "dispatch_id": 1}).limit(1)) == [
        {"dispatch_id": message["dispatch_id"]}
    ]
    assert list(messages.find(scope, {"_id": 1, "dispatch_id": 1}).limit(1)) == [
        {"_id": message["_id"], "dispatch_id": message["dispatch_id"]}
    ]


@pytest.mark.parametrize("mode", ["direct", "send"])
def test_facility_tax_review_issue_and_exact_replay_freeze_original(billing, mode):
    client, db, headers, notify = billing
    issuer = headers["active"]
    actor = ok(client.get("/api/auth/me", headers=issuer))
    assert (actor["role"], actor["barn_id"]) == ("barn_manager", BARN)
    first = source(db)
    basis = ok(client.get("/api/billing/aging-basis", headers=issuer))["basis_version"]
    if mode == "direct":
        url = INVOICES
        command = payload("open", request_id="tc-direct-0001", aging_basis_version=basis, tax_rate=99, total=1)
        before = effects(db)
        # Baseline reaches the existing first-issue writer without the required tax review.
        assert client.post(url, headers=issuer, json=command).status_code == 409
        assert effects(db) == before
        preview = client.post(f"{INVOICES}/tax-review", headers=issuer, json=command)
    else:
        draft = ok(client.post(INVOICES, headers=issuer, json=payload(tax_rate=99, total=1)))
        assert draft["status"] == "draft"
        assert ok(client.get("/api/billing/my-invoices", headers=headers["payer"])) == []
        url = f"{INVOICES}/{draft['id']}/send"
        command = {"request_id": "tc-first-send", "aging_basis_version": basis}
        before = effects(db)
        preview = draft_review(client, issuer, draft)
    review = ok(preview)
    assert preview.headers["cache-control"] == "no-store, private"
    assert review["tax_details"] == tax_display()
    assert effects(db) == before
    notify.assert_not_awaited()

    command["tax_review_version"] = review["tax_review_version"]
    issued = ok(client.post(url, headers=issuer, json=command))
    assert (issued["status"], issued["subtotal"], issued["discount"], issued["tax_rate"],
            issued["tax_amount"], issued["total"]) == ("open", 110, 10, 6.25, 6.25, 106.25)
    assert issued["tax_details"] == tax_display()
    if mode == "send":
        attempt = db.invoice_send_attempts.find_one({
            "barn_id": BARN, "invoice_id": issued["id"], "request_id": command["request_id"],
        })
        assert attempt["status"] == "complete"
        assert attempt["evidence"]["amount_cents"] == 10625
    else:
        saved = db.invoices.find_one({"barn_id": BARN, "id": issued["id"]})
        assert saved["creation_evidence"]["amount_cents"] == 10625

    ref = issued[invoice_documents.REFERENCE]
    [original] = list(db[invoice_documents.COLLECTION].find())
    frozen_payload = {key: value for key, value in original.items() if key not in {"_id", "sha256"}}
    canonical = json.dumps(frozen_payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    digest = hashlib.sha256(canonical).hexdigest()
    assert original["sha256"] == ref["sha256"] == digest
    assert original["_id"] == ref["id"] == f"invoice_document_{digest}"
    assert original["body"]["tax_details"] == tax_display()
    assert original["actor_id"] == "issuer"
    provenance = original["tax_provenance"]
    assert {key: provenance[key] for key in (
        "issuer_kind", "issuer_id", "barn_id", "source_id", "source_version", "actor_role", "review_version",
    )} == {
        "issuer_kind": "facility", "issuer_id": BARN, "barn_id": BARN, "source_id": first["id"],
        "source_version": 1, "actor_role": "barn_manager", "review_version": review["tax_review_version"],
    }
    replace_source(db, first)

    assert ok(client.post(url, headers=issuer, json=command)) == issued
    assert client.post(url, headers=issuer, json={**command, "tax_review_version": "f" * 64}).status_code == 409
    assert db.invoices.count_documents({}) == 1
    assert list(db[invoice_documents.COLLECTION].find()) == [original]
    assert notify.await_count == (1 if mode == "send" else 0)
    before_read = effects(db)
    [payer_bill] = ok(client.get("/api/billing/my-invoices", headers=headers["payer"]))
    assert payer_bill["tax_details"] == tax_display()
    assert "tax_provenance" not in payer_bill and first["id"] not in str(payer_bill)
    text = pdf_text(client.get(f"{INVOICES}/{issued['id']}/document", headers=headers["payer"]))
    for expected in ("Fictional TC jurisdiction", "Fictional boarding", "106.25", "6.25"):
        assert expected in text
    assert "Later boarding category" not in text and first["id"] not in text
    assert effects(db) == before_read


def review_issue_and_read_small_tax_invoice(
    billing, mode, key, subtotal_cents, discount_cents, *, expected=None, check_pdf=False, replay_after_source=None,
):
    client, db, headers, _ = billing
    issuer = headers["active"]
    basis = ok(client.get("/api/billing/aging-basis", headers=issuer))["basis_version"]
    prices = {
        "discount": discount_cents / 100,
        "items": [{"description": "Fictional board", "quantity": 1, "unit_amount": subtotal_cents / 100}],
    }
    command = {"request_id": f"tc-small-issue-{key}", "aging_basis_version": basis}
    if mode == "direct":
        url = INVOICES
        command = payload("open", **prices, **command)
        review = ok(client.post(f"{url}/tax-review", headers=issuer, json=command))
    else:
        draft = ok(client.post(INVOICES, headers=issuer, json=payload(request_id=f"tc-small-draft-{key}", **prices)))
        url = f"{INVOICES}/{draft['id']}/send"
        review = ok(draft_review(client, issuer, draft))
    details = review["tax_details"]
    assert (details["taxable_base_cents"], details["rate_basis_points"]) == (subtotal_cents - discount_cents, 500)
    assert details["total_cents"] == details["taxable_base_cents"] + details["tax_cents"]
    amounts = details["tax_cents"], details["total_cents"]
    if expected is not None:
        assert amounts == expected
    command["tax_review_version"] = review["tax_review_version"]
    issued = ok(client.post(url, headers=issuer, json=command))
    assert issued["status"] == "open" and issued["tax_details"] == details
    bill = next(row for row in ok(client.get("/api/billing/my-invoices", headers=headers["payer"]))
                if row["id"] == issued["id"])
    document = db[invoice_documents.COLLECTION].find_one({"_id": issued[invoice_documents.REFERENCE]["id"]})
    assert bill["tax_details"] == document["body"]["tax_details"] == details
    for saved in (issued, bill, document["body"]):
        assert (saved["tax_amount"], saved["total"]) == (details["tax_cents"] / 100, details["total_cents"] / 100)
    if replay_after_source is not None:
        receipt_scope = {"barn_id": BARN, "invoice_id": issued["id"], "request_id": command["request_id"]}
        if mode == "direct":
            receipt = db.invoice_create_receipts.find_one(receipt_scope)
            assert receipt["state"] == "complete" and receipt["issued_response"] == issued
        else:
            receipt = db.invoice_send_attempts.find_one(receipt_scope)
            assert receipt["status"] == "complete" and receipt["response"] == issued
        assert document["sha256"] == issued[invoice_documents.REFERENCE]["sha256"]
        before = effects(db)
        assert ok(client.post(url, headers=issuer, json=command)) == issued
        assert effects(db) == before

        replace_source(db, replay_after_source)
        before = effects(db)
        assert ok(client.post(url, headers=issuer, json=command)) == issued
        assert effects(db) == before
    if check_pdf:
        text = pdf_text(client.get(f"{INVOICES}/{issued['id']}/document", headers=headers["payer"]))
        assert re.findall(r"(?<!\S)(Tax|Original invoice total)\s+(\d+\.\d{2})(?!\S)", text) == [
            ("Tax", f"{details['tax_cents'] / 100:.2f}"),
            ("Original invoice total", f"{details['total_cents'] / 100:.2f}"),
        ]
    return amounts


@pytest.mark.parametrize("mode", ["direct", "send"])
def test_governed_tax_equal_normalized_bases_have_equal_tax_and_total(billing, mode):
    _, db, _, _ = billing
    source(db, rate_basis_points=500)
    plain = review_issue_and_read_small_tax_invoice(billing, mode, "plain", 10, 0)
    discounted = review_issue_and_read_small_tax_invoice(billing, mode, "discounted", 30, 20)
    assert plain == discounted


@pytest.mark.parametrize("mode", ["direct", "send"])
@pytest.mark.parametrize("key,subtotal_cents,discount_cents,expected", [
    pytest.param("plain", 10, 0, (1, 11), id="10-cents"),
    pytest.param("discounted", 30, 20, (1, 11), id="30-less-20-cents"),
    pytest.param("larger", 50, 0, (3, 53), id="50-cents"),
])
def test_governed_tax_rounds_exact_half_cent_up(billing, mode, key, subtotal_cents, discount_cents, expected):
    _, db, _, _ = billing
    first = source(db, rate_basis_points=500)
    review_issue_and_read_small_tax_invoice(
        billing, mode, key, subtotal_cents, discount_cents, expected=expected, check_pdf=True, replay_after_source=first,
    )


@pytest.mark.parametrize("mode", ["direct", "send"])
def test_governed_tax_rounds_values_on_either_side_of_half_cent(billing, mode):
    _, db, _, _ = billing
    source(db, rate_basis_points=500)
    assert review_issue_and_read_small_tax_invoice(billing, mode, "below", 9, 0) == (0, 9)
    assert review_issue_and_read_small_tax_invoice(billing, mode, "above", 11, 0, check_pdf=mode == "send") == (1, 12)


@pytest.mark.parametrize("treatment", ["zero", "exempt"])
def test_facility_tax_distinguishes_configured_zero_and_scoped_exemption(billing, treatment):
    client, db, headers, _ = billing
    issuer = headers["active"]
    expected = tax_display(treatment, 0, 0)
    if treatment == "exempt":
        evidence = publish_exemption(client, db, issuer)
        expected["exemption_label"] = "Documented fictional exemption"
    else:
        source(db, treatment="zero", rate_basis_points=0)
    draft = ok(client.post(INVOICES, headers=issuer, json=payload()))
    review = ok(draft_review(client, issuer, draft))
    assert review["tax_details"] == expected
    basis = ok(client.get("/api/billing/aging-basis", headers=issuer))["basis_version"]
    issued = ok(client.post(f"{INVOICES}/{draft['id']}/send", headers=issuer,
                            json={"request_id": "tc-zero-or-exempt", "aging_basis_version": basis,
                                  "tax_review_version": review["tax_review_version"]}))
    assert issued["tax_details"] == expected
    for path in ("/api/billing/my-invoices", INVOICES):
        [bill] = ok(client.get(path, headers=headers["payer"]))
        assert bill["tax_details"] == expected
        assert "tax_provenance" not in bill
        assert all(private not in str(bill) for private in ("private-tc-evidence", "a" * 64))
    text = pdf_text(client.get(f"{INVOICES}/{draft['id']}/document", headers=headers["payer"]))
    assert "100.00" in text and "Tax details were not recorded" not in text
    assert "private-tc-evidence" not in text and "a" * 64 not in text
    if treatment == "exempt":
        assert expected["exemption_label"] in text
        assert "private-tc-evidence" not in str(issued) and "a" * 64 not in str(issued)
        document = db[invoice_documents.COLLECTION].find_one({"_id": issued[invoice_documents.REFERENCE]["id"]})
        assert document["tax_provenance"]["exemption_reference"] == evidence["reference"]
        assert document["tax_provenance"]["exemption_digest"] == evidence["digest"]
        assert document["body"]["tax_details"] == expected
        assert evidence["reference"] not in str(document["body"])


@pytest.mark.parametrize("reason", ["missing", "expired", "ambiguous", "unproved-exemption", "wrong-exemption-subject"])
def test_unresolved_facility_tax_holds_ordinary_first_send(billing, reason):
    client, db, headers, notify = billing
    issuer = headers["owner"]
    subject_fields, reviewed_token = {}, {}
    if reason == "expired":
        source(db, effective_through="2026-10-16")
    elif reason == "ambiguous":
        source(db)
        source(db, id="tc-competing-v1", rate_basis_points=800)
    elif reason == "unproved-exemption":
        source(db, treatment="exempt", rate_basis_points=0, exemption_label="Unverified fixture")
    elif reason == "wrong-exemption-subject":
        db.horses.insert_one({
            "id": "tc-second-horse", "name": "Second Fictional Horse", "barn_id": BARN, "owner_id": "payer",
        })
        publish_exemption(client, db, issuer)
        matching_url, matching_command = round4_send(client, issuer, request_id="tc-matching-horse")
        matched = ok(client.post(matching_url, headers=issuer, json=matching_command))
        assert matched["horse_id"] == "tc-horse" and matched["tax_details"]["treatment"] == "exempt"
        notify.assert_awaited_once()
        notify.reset_mock()
        subject_fields = {"horse_id": "tc-second-horse"}
        reviewed_token = {"tax_review_version": matching_command["tax_review_version"]}
    draft = ok(client.post(INVOICES, headers=issuer, json=payload(**subject_fields)))
    basis = ok(client.get("/api/billing/aging-basis", headers=issuer))["basis_version"]
    before = effects(db)
    # The review reaches the subject comparison without any Send-token prerequisite.
    review = draft_review(client, issuer, draft)
    assert review.status_code == 409 and review.json()["detail"]["code"] == "invoice_tax_review_required", review.text
    assert effects(db) == before
    refused = client.post(f"{INVOICES}/{draft['id']}/send", headers=issuer,
                          json={"request_id": "tc-missing-source", "aging_basis_version": basis, **reviewed_token})
    assert refused.status_code == 409, refused.text
    assert effects(db) == before
    notify.assert_not_awaited()


@pytest.mark.parametrize("change", ["source", "draft", "date", "membership"])
def test_first_send_rechecks_review_and_authority(billing, change):
    client, db, headers, notify = billing
    first = source(db)
    issuer = headers["active"]
    draft = ok(client.post(INVOICES, headers=issuer, json=payload()))
    basis = ok(client.get("/api/billing/aging-basis", headers=issuer))["basis_version"]
    review = ok(draft_review(client, issuer, draft))
    command = {"request_id": "tc-stale-review", "aging_basis_version": basis,
               "tax_review_version": review["tax_review_version"]}
    if change == "source":
        replace_source(db, first)
    elif change == "draft":
        db.invoices.update_one({"id": draft["id"], "status": "draft"},
                               {"$set": {"items.0.description": "Different reviewed line"}})
    elif change == "date":
        command["issue_date"] = "2026-10-18"
    else:
        db.account_memberships.update_one({"id": "tc-issuer-membership"}, {"$set": {"membership_status": "revoked"}})
    before = effects(db)
    refused = client.post(f"{INVOICES}/{draft['id']}/send", headers=issuer, json=command)
    assert refused.status_code == (403 if change == "membership" else 409), refused.text
    assert effects(db) == before
    notify.assert_not_awaited()


def test_draft_preparer_can_save_but_only_current_adult_facility_issuer_can_review_and_send(billing):
    client, db, headers, notify = billing
    source(db)
    grant = client.post("/api/barn-grants/invoice-draft-preparation", headers=headers["owner"],
                        json={"trainer_user_id": "preparer"})
    assert grant.status_code == 201, grant.text
    draft = ok(client.post(INVOICES, headers=headers["preparer"], json=payload()))
    assert draft["status"] == "draft"
    basis = ok(client.get("/api/billing/aging-basis", headers=headers["owner"]))["basis_version"]
    before = effects(db)
    for actor in ("issuer", "preparer", "payer", "minor"):
        assert draft_review(client, headers[actor], draft).status_code in {403, 404}
        assert client.post(f"{INVOICES}/{draft['id']}/send", headers=headers[actor],
                           json={"request_id": "tc-forbidden-send", "aging_basis_version": basis}).status_code in {403, 404}
    assert effects(db) == before
    notify.assert_not_awaited()
    review = ok(draft_review(client, headers["active"], draft))
    assert review["tax_details"] == tax_display()


def test_direct_issue_rejects_stale_tax_review_before_creating_invoice(billing):
    client, db, headers, notify = billing
    issuer = headers["owner"]
    first = source(db)
    basis = ok(client.get("/api/billing/aging-basis", headers=issuer))["basis_version"]
    body = payload("open", request_id="tc-stale-direct", aging_basis_version=basis)
    review = ok(client.post(f"{INVOICES}/tax-review", headers=issuer, json=body))
    replace_source(db, first)
    before = effects(db)
    rejected = client.post(INVOICES, headers=issuer, json={**body, "tax_review_version": review["tax_review_version"]})
    assert rejected.status_code == 409, rejected.text
    assert effects(db) == before
    notify.assert_not_awaited()


@pytest.mark.parametrize("enable_after_issue", [False, True], ids=["switch-off", "historical-read"])
def test_legacy_issue_and_historical_document_hash(billing, monkeypatch, enable_after_issue):
    client, db, headers, notify = billing
    monkeypatch.delenv("FINANCE_FEATURES")
    issuer = headers["owner"]
    basis = ok(client.get("/api/billing/aging-basis", headers=issuer))["basis_version"]
    command = payload("open", request_id="tc-legacy-direct", tax_rate=6.25, aging_basis_version=basis)
    legacy = ok(client.post(INVOICES, headers=issuer, json=command))
    [original] = list(db[invoice_documents.COLLECTION].find())
    assert legacy["tax_amount"] == 6.25 and legacy["total"] == 106.25
    assert not legacy.get("tax_details")
    assert ok(client.post(INVOICES, headers=issuer, json=command)) == legacy

    if enable_after_issue:
        source(db)
        monkeypatch.setenv("FINANCE_FEATURES", FLAG)
    before = effects(db)
    assert ok(client.post(INVOICES, headers=issuer, json=command)) == legacy
    text = pdf_text(client.get(f"{INVOICES}/{legacy['id']}/document", headers=headers["payer"]))
    assert "106.25" in text and "6.25" in text
    if enable_after_issue:
        assert "Tax details were not recorded" in " ".join(text.split())
    assert list(db[invoice_documents.COLLECTION].find()) == [original]
    assert effects(db) == before
    notify.assert_not_awaited()
    if not enable_after_issue:
        draft = ok(client.post(INVOICES, headers=issuer, json=payload(tax_rate=6.25)))
        sent = ok(client.post(f"{INVOICES}/{draft['id']}/send", headers=issuer,
                              json={"request_id": "tc-legacy-send", "aging_basis_version": basis}))
        assert (sent["status"], sent["tax_amount"], sent["total"]) == ("open", 6.25, 106.25)
        notify.assert_awaited_once()
        # Legacy request-less first issue still follows the ordinary path with the switch off.
        requestless = {key: value for key, value in command.items() if key != "request_id"}
        assert ok(client.post(INVOICES, headers=issuer, json=requestless))["total"] == 106.25
        next_draft = ok(client.post(INVOICES, headers=issuer, json=payload(request_id="tc-legacy-draft-2")))
        next_send = ok(client.post(f"{INVOICES}/{next_draft['id']}/send", headers=issuer,
                                   json={"aging_basis_version": basis}))
        assert next_send["status"] == "open" and notify.await_count == 2


TAX_SOURCE = "/api/billing/facility-tax-source"


def publication(**changes):
    details = tax_display()
    return {**{key: details[key] for key in ("jurisdiction_code", "jurisdiction_label", "category_code",
                "category_label", "treatment", "rate_basis_points", "currency")},
            "effective_from": "2026-01-01", "effective_through": "2027-12-31",
            "request_id": "tc-tax-publish-v1", "expected_version": None, **changes}


def publish_exemption(client, db, issuer):
    evidence = {**exemption_evidence(), "issuer_kind": "facility", "status": "active"}
    db[EXEMPTION_EVIDENCE].insert_one(evidence)
    published = ok(client.post(TAX_SOURCE, headers=issuer, json=publication(
        treatment="exempt", rate_basis_points=0, effective_from=ISSUE, effective_through=ISSUE,
        exemption_label="Documented fictional exemption", exemption_reference=evidence["reference"],
    )))
    assert (published["barn_id"], published["version"], published["treatment"]) == (BARN, 1, "exempt")
    assert evidence["reference"] not in str(published) and evidence["digest"] not in str(published)
    return evidence


def test_current_facility_issuer_publishes_and_supersedes_tax_source_without_repricing(billing):
    client, db, headers, notify = billing
    issuer = headers["active"]
    assert db[TAX_VERSIONS].count_documents({}) == 0
    command = publication()
    first = ok(client.post(TAX_SOURCE, headers=issuer, json=command))
    assert (first["version"], first["barn_id"]) == (1, BARN)
    assert ok(client.get(TAX_SOURCE, headers=issuer)) == first
    old = db[TAX_VERSIONS].find_one({"barn_id": BARN, "version": 1})
    assert (old["issuer_id"], old["approved_by_user_id"], old["approved_by_role"]) == (BARN, "issuer", "barn_manager")

    draft = ok(client.post(INVOICES, headers=issuer, json=payload()))
    basis = ok(client.get("/api/billing/aging-basis", headers=issuer))["basis_version"]
    review = ok(draft_review(client, issuer, draft))
    issued = ok(client.post(f"{INVOICES}/{draft['id']}/send", headers=issuer, json={
        "request_id": "tc-published-tax-send", "aging_basis_version": basis,
        "tax_review_version": review["tax_review_version"],
    }))
    assert issued["tax_details"] == tax_display()
    original = db[invoice_documents.COLLECTION].find_one({"_id": issued[invoice_documents.REFERENCE]["id"]})
    assert original["tax_provenance"]["source_id"] == old["id"]

    update = publication(request_id="tc-tax-publish-v2", expected_version=1, rate_basis_points=800,
                         category_label="Revised fictional boarding")
    second = ok(client.post(TAX_SOURCE, headers=issuer, json=update))
    assert (second["version"], second["rate_basis_points"]) == (2, 800)
    assert ok(client.post(TAX_SOURCE, headers=issuer, json=update)) == second
    assert ok(client.post(TAX_SOURCE, headers=issuer, json=command)) == first
    assert ok(client.get(TAX_SOURCE, headers=issuer)) == second
    assert db[TAX_VERSIONS].count_documents({"barn_id": BARN}) == 2
    prior = db[TAX_VERSIONS].find_one({"_id": old["_id"]})
    assert {key: prior[key] for key in old if key != "status"} == {key: old[key] for key in old if key != "status"}

    before = effects(db)
    for rejected in ({**update, "request_id": "tc-stale-publication"}, {**update, "rate_basis_points": 900}):
        assert client.post(TAX_SOURCE, headers=issuer, json=rejected).status_code == 409
    assert effects(db) == before

    later = ok(client.post(INVOICES, headers=issuer, json=payload(request_id="tc-post-update-draft")))
    latest_review = ok(draft_review(client, issuer, later))
    assert latest_review["tax_details"] == {
        **tax_display(rate=800, tax=800), "category_label": "Revised fictional boarding",
    }
    [bill] = ok(client.get("/api/billing/my-invoices", headers=headers["payer"]))
    assert bill["tax_details"] == tax_display() and "tax_provenance" not in bill
    assert client.get(TAX_SOURCE, headers=headers["payer"]).status_code in {403, 404}
    text = pdf_text(client.get(f"{INVOICES}/{draft['id']}/document", headers=headers["payer"]))
    assert "Fictional boarding" in text and "106.25" in text
    assert "Revised fictional boarding" not in text
    assert db[invoice_documents.COLLECTION].find_one({"_id": original["_id"]}) == original
    notify.assert_awaited_once()


def test_tax_source_publication_rechecks_authority_and_validates_scope(billing):
    client, db, headers, notify = billing
    grant = client.post("/api/barn-grants/invoice-draft-preparation", headers=headers["owner"],
                        json={"trainer_user_id": "preparer"})
    assert grant.status_code == 201, grant.text
    assert ok(client.post(INVOICES, headers=headers["preparer"], json=payload()))["status"] == "draft"
    db.users.insert_one({"id": "other-owner", "barn_id": HOME, "role": "barn_owner", "minor_status": "adult",
                         "email": "other-owner@example.invalid", "email_verified": True, "account_status": "active"})
    other = {"Authorization": f"Bearer {create_token('other-owner', 'barn_owner', HOME)}", "X-Active-Barn": BARN}
    before = effects(db)
    draft_only, minor, other_barn = [
        client.post(TAX_SOURCE, headers=actor, json=publication()).status_code
        for actor in (headers["preparer"], headers["minor"], other)
    ]
    grant = client.post("/api/barn-grants/invoice-authority", headers=headers["owner"],
                        json={"trainer_user_id": "preparer"})
    assert grant.status_code == 201, grant.text
    item_six = client.post(TAX_SOURCE, headers=headers["preparer"], json=publication()).status_code
    assert (draft_only, minor, other_barn, item_six) == (403, 403, 403, 403)
    bad_inputs = [
        publication(barn_id=HOME, issuer_id=HOME),
        publication(effective_from="2028-01-01"),
        publication(treatment="exempt", rate_basis_points=0, exemption_label="Fictional exemption",
                    exemption_reference="unknown-restricted-evidence"),
    ]
    for body in bad_inputs:
        assert client.post(TAX_SOURCE, headers=headers["active"], json=body).status_code in {409, 422}
    assert effects(db) == before
    notify.assert_not_awaited()


def legacy_tax_profile(db):
    profile = {"id": BARN, "name": "Legacy TC Barn", "status": "active", "timezone": "America/Chicago"}
    db.barn.insert_one(profile)
    assert db.barns.delete_one({"id": BARN}).deleted_count == 1


def ordinary_tax_issue(client, issuer, mode, key, **fields):
    basis = ok(client.get("/api/billing/aging-basis", headers=issuer))["basis_version"]
    command = {"request_id": f"tc-tax-issue-{key}", "aging_basis_version": basis}
    if mode == "direct":
        url = INVOICES
        command = payload("open", **fields, **command)
        review = ok(client.post(f"{url}/tax-review", headers=issuer, json=command))
    else:
        draft = ok(client.post(INVOICES, headers=issuer, json=payload(request_id=f"tc-tax-draft-{key}", **fields)))
        url = f"{INVOICES}/{draft['id']}/send"
        review = ok(draft_review(client, issuer, draft))
    return url, {**command, "tax_review_version": review["tax_review_version"]}, review


@pytest.mark.parametrize("mode", ["direct", "send"])
def test_tax_publication_and_first_issue_share_facility_write_across_profile_migration(billing, monkeypatch, mode):
    client, db, headers, notify = billing
    owner, manager = headers["owner"], headers["active"]
    legacy_tax_profile(db)
    assert ok(client.get("/api/barn", headers=owner))["name"] == "Legacy TC Barn"
    writes = []

    def observe(method_name):
        method = getattr(AsyncIOMotorCollection, method_name)

        async def write(collection, *args, **kwargs):
            session = kwargs.get("session")
            key = None
            in_transaction = session is not None and session.in_transaction
            if in_transaction and method_name != "insert_one":
                selector = args[0] if args else kwargs["filter"]
                prior = await collection.find_one(selector, {"_id": 1}, session=session)
                key = prior["_id"] if prior else None
            result = await method(collection, *args, **kwargs)
            if in_transaction:
                key = (getattr(result, "inserted_id", None) or getattr(result, "upserted_id", None)
                       or (result.get("_id") if isinstance(result, dict) else None) or key)
                if key is not None:
                    writes.append((collection.name, key, session))
            return result
        return write

    def transaction_rows(anchor, response):
        writes.clear()
        result = ok(response())
        sessions = [session for name, _, session in writes if name == anchor]
        assert sessions, f"No transaction write to {anchor}"
        rows = {}
        for name, key, session in writes:
            if not any(session is anchor_session for anchor_session in sessions):
                continue
            row = db[name].find_one({"_id": key})
            if row and BARN in (row["_id"], row.get("id"), row.get("barn_id")):
                rows[name, key] = row
        return result, rows

    for method in ("insert_one", "update_one", "find_one_and_update"):
        monkeypatch.setattr(AsyncIOMotorCollection, method, observe(method))

    first = publication()
    published, legacy_publish = transaction_rows(TAX_VERSIONS, lambda: client.post(TAX_SOURCE, headers=owner, json=first))
    assert ok(client.get(TAX_SOURCE, headers=manager)) == published
    first_url, first_command, review = ordinary_tax_issue(client, manager, mode, "legacy")
    assert review["tax_details"] == tax_display()
    issued, legacy_issue = transaction_rows("invoices", lambda: client.post(first_url, headers=manager, json=first_command))
    assert issued["tax_details"] == tax_display()

    migrated = {"name": "Current TC Barn", "timezone": "America/Chicago"}
    ok(client.put("/api/barn", headers=owner, json=migrated))
    assert db.barns.find_one({"id": BARN})["profile_in_barns"] is True
    assert ok(client.get("/api/barn", headers=manager))["name"] == migrated["name"]
    assert ok(client.get(TAX_SOURCE, headers=owner)) == published
    stale_url, stale_command, _ = ordinary_tax_issue(client, owner, mode, "stale-review")

    second = publication(request_id="tc-tax-after-migration", expected_version=published["version"], rate_basis_points=800)
    latest, current_publish = transaction_rows(TAX_VERSIONS, lambda: client.post(TAX_SOURCE, headers=manager, json=second))
    assert (latest["version"], latest["rate_basis_points"]) == (2, 800)
    assert ok(client.get(TAX_SOURCE, headers=owner)) == latest
    before = effects(db)
    refused = client.post(stale_url, headers=owner, json=stale_command)
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "invoice_tax_review_required"
    assert effects(db) == before
    assert all(db[name].find_one({"_id": key}) == row for (name, key), row in current_publish.items())

    new_url, new_command, review = ordinary_tax_issue(client, owner, mode, "current")
    expected = tax_display(rate=800, tax=800)
    assert review["tax_details"] == expected
    newer, current_issue = transaction_rows("invoices", lambda: client.post(new_url, headers=owner, json=new_command))
    assert newer["tax_details"] == expected
    for invoice, actor_id in ((issued, "issuer"), (newer, "owner")):
        document = db[invoice_documents.COLLECTION].find_one({"_id": invoice[invoice_documents.REFERENCE]["id"]})
        assert document["tax_provenance"]["actor_id"] == actor_id

    shared = legacy_publish.keys() & legacy_issue.keys() & current_publish.keys() & current_issue.keys()
    changed = {key for key in shared
               if legacy_publish[key] != legacy_issue[key] != current_publish[key] != current_issue[key]}
    assert changed, "Publication and first issue must advance one durable facility record across profiles and actors"

    before = effects(db)
    assert ok(client.get(TAX_SOURCE, headers=manager)) == latest
    assert ok(client.post(TAX_SOURCE, headers=owner, json=first)) == published
    assert ok(client.post(first_url, headers=manager, json=first_command)) == issued
    assert ok(client.post(TAX_SOURCE, headers=manager, json=second)) == latest
    assert ok(client.post(new_url, headers=owner, json=new_command)) == newer
    stale = client.post(TAX_SOURCE, headers=owner, json={**second, "request_id": "tc-tax-stale-after-migration"})
    assert stale.status_code == 409
    assert stale.json()["detail"] == "The tax version changed. Reopen facility tax settings."
    assert effects(db) == before
    assert all(db[name].find_one({"_id": key}) == current_issue[name, key] for name, key in changed)
    assert notify.await_count == (2 if mode == "send" else 0)


@pytest.mark.parametrize("mode", ["direct", "send"])
@pytest.mark.parametrize("profile", ["legacy", "current"])
def test_published_rates_across_bson_int32_are_used_at_first_issue(billing, mode, profile):
    client, db, headers, notify = billing
    issuer = headers["owner"]
    if profile == "legacy":
        legacy_tax_profile(db)
    cases = (
        (1, 2**31 - 1, "int", 3, 644_245, 644_248),
        (2, 2**31, "long", 1, 214_748, 214_749),
    )
    for version, rate, bson_type, base_cents, tax_cents, total_cents in cases:
        publication_command = publication(request_id=f"tc-tax-bson-{version}", expected_version=version - 1 or None,
                                          rate_basis_points=rate)
        published = ok(client.post(TAX_SOURCE, headers=issuer, json=publication_command))
        assert (published["version"], published["rate_basis_points"]) == (version, rate)
        assert ok(client.get(TAX_SOURCE, headers=issuer)) == published
        assert db[TAX_VERSIONS].count_documents({
            "barn_id": BARN, "status": "active", "version": version, "rate_basis_points": {"$type": bson_type},
        }) == 1
        url, command, review = ordinary_tax_issue(
            client, issuer, mode, f"bson-{version}", discount=0,
            items=[{"description": "Fictional cents test", "quantity": 1, "unit_amount": base_cents / 100}],
        )
        expected = {**tax_display(rate=rate, tax=tax_cents),
                    "taxable_base_cents": base_cents, "total_cents": total_cents}
        assert review["tax_details"] == expected
        issued = ok(client.post(url, headers=issuer, json=command))
        assert issued["tax_details"] == expected
        for details in (review["tax_details"], issued["tax_details"]):
            assert all(type(details[field]) is int for field in ("rate_basis_points", "tax_cents", "total_cents"))
        assert (issued["tax_amount"], issued["total"]) == (tax_cents / 100, total_cents / 100)
        stored = db[invoice_documents.COLLECTION].find_one({"_id": issued[invoice_documents.REFERENCE]["id"]})
        assert stored["body"]["tax_details"] == expected
        assert (stored["body"]["tax_amount"], stored["body"]["total"]) == (tax_cents / 100, total_cents / 100)
        [payer_invoice] = [row for row in ok(client.get("/api/billing/my-invoices", headers=headers["payer"]))
                           if row["id"] == issued["id"]]
        assert payer_invoice["tax_details"] == expected
    assert notify.await_count == (2 if mode == "send" else 0)


def test_tax_publication_preserves_rate_bounds_and_strict_integer_input(billing):
    client, db, headers, notify = billing
    issuer = headers["owner"]
    max_rate = 2**53 - 1
    first = ok(client.post(TAX_SOURCE, headers=issuer, json=publication(rate_basis_points=max_rate)))
    assert first["rate_basis_points"] == max_rate
    before = effects(db)
    for index, rate in enumerate((-1, max_rate + 1, True, 500.0)):
        command = publication(request_id=f"tc-bad-rate-{index}", expected_version=1, rate_basis_points=rate)
        refused = client.post(TAX_SOURCE, headers=issuer, json=command)
        assert refused.status_code == 422, (rate, refused.text)
        assert any(error["loc"] == ["body", "rate_basis_points"] for error in refused.json()["detail"])
    assert ok(client.get(TAX_SOURCE, headers=issuer)) == first
    assert effects(db) == before
    notify.assert_not_awaited()


@pytest.mark.parametrize("mode", ["direct", "send"])
def test_reviewed_first_issue_requires_client_command_identity(billing, mode):
    client, db, headers, notify = billing
    issuer = headers["active"]
    source(db)
    basis = ok(client.get("/api/billing/aging-basis", headers=issuer))["basis_version"]
    command = {"aging_basis_version": basis}
    if mode == "direct":
        url = INVOICES
        command = payload("open", **command)
        del command["request_id"]
        review = ok(client.post(f"{INVOICES}/tax-review", headers=issuer, json=command))
    else:
        draft = ok(client.post(INVOICES, headers=issuer, json=payload()))
        url = f"{INVOICES}/{draft['id']}/send"
        review = ok(draft_review(client, issuer, draft))
    assert review["tax_details"] == tax_display()
    command["tax_review_version"] = review["tax_review_version"]

    before = effects(db)
    refused = client.post(url, headers=issuer, json=command)
    assert refused.status_code in {409, 422}, refused.text
    assert effects(db) == before
    notify.assert_not_awaited()

    issued = ok(client.post(url, headers=issuer, json={**command, "request_id": "tc-recoverable-issue"}))
    assert (issued["status"], issued["tax_details"]) == ("open", tax_display())


@pytest.mark.parametrize("delivery", ["interrupted", "completed"])
def test_first_send_receipt_recovers_committed_issue(billing, monkeypatch, delivery):
    client, db, headers, notify = billing
    issuer = headers["active"]
    source(db)
    draft = ok(client.post(INVOICES, headers=issuer, json=payload()))
    basis = ok(client.get("/api/billing/aging-basis", headers=issuer))["basis_version"]
    review = ok(draft_review(client, issuer, draft))
    url = f"{INVOICES}/{draft['id']}/send"
    command = {"request_id": "tc-interrupted-delivery", "aging_basis_version": basis,
               "tax_review_version": review["tax_review_version"]}

    def interrupt(*args, **kwargs):
        raise RuntimeError("Synthetic interruption at the notification boundary")

    completed = None
    if delivery == "interrupted":
        notify.side_effect = interrupt
        with monkeypatch.context() as isolated:
            isolated.setattr(client._transport, "raise_server_exceptions", False)
            client.post(url, headers=issuer, json=command)
    else:
        notify.return_value = {"emails": 0, "inbox": True, "in_app": {"status": "created"}}
        completed = ok(client.post(url, headers=issuer, json=command))
    notify.assert_awaited_once()
    saved = db.invoices.find_one({"id": draft["id"], "barn_id": BARN})
    assert (saved["status"], saved["tax_details"]) == ("open", tax_display())
    ref = saved[invoice_documents.REFERENCE]
    document = db[invoice_documents.COLLECTION].find_one({"_id": ref["id"]})
    assert document["body"]["tax_details"] == tax_display()
    attempt = db.invoice_send_attempts.find_one({"invoice_id": draft["id"], "request_id": command["request_id"]})
    assert attempt["evidence"]["amount_cents"] == 10625

    before = effects(db)
    notify.side_effect = None
    receipt = ok(client.post(url, headers=issuer, json=command))
    assert (receipt["id"], receipt["invoice_number"], receipt["status"]) == (draft["id"], saved["invoice_number"], "open")
    assert receipt["tax_details"] == tax_display() and receipt[invoice_documents.REFERENCE] == ref
    if delivery == "interrupted":
        assert receipt["delivery_state"] in {"notification_pending", "notification_unknown"}
        assert not (receipt.get("delivery") or {}).get("emails")
        assert not (receipt.get("delivery") or {}).get("inbox")
    else:
        assert receipt == completed
        assert receipt["delivery_state"] == "sent" and receipt["delivery"]["in_app"]["status"] == "created"
    assert client.post(url, headers=issuer, json={**command, "due_date": "2026-11-03"}).status_code == 409
    notify.assert_awaited_once()
    assert effects(db) == before
    if delivery == "completed":
        resent = ok(client.post(url, headers=issuer, json={"request_id": "tc-deliberate-resend"}))
        assert resent["tax_details"] == tax_display() and resent[invoice_documents.REFERENCE] == ref
        assert notify.await_count == 2
        assert list(db[invoice_documents.COLLECTION].find()) == [document]



@pytest.mark.parametrize("change", ["unlinked-snapshot", "missing", "revoked", "digest", "subject", "ambiguous"])
def test_exemption_review_and_issue_require_current_restricted_record(billing, change):
    client, db, headers, notify = billing
    issuer = headers["active"]
    evidence = publish_exemption(client, db, issuer)
    draft = ok(client.post(INVOICES, headers=issuer, json=payload()))
    basis = ok(client.get("/api/billing/aging-basis", headers=issuer))["basis_version"]
    review = ok(draft_review(client, issuer, draft))
    assert review["tax_details"]["treatment"] == "exempt"
    restricted = db[EXEMPTION_EVIDENCE]
    exact = {"_id": evidence["_id"]}
    if change == "unlinked-snapshot":
        db[TAX_VERSIONS].update_one({"barn_id": BARN, "version": 1}, {"$unset": {"exemption_reference": ""}})
    elif change == "missing":
        restricted.delete_one(exact)
    elif change == "ambiguous":
        restricted.insert_one({key: value for key, value in evidence.items() if key != "_id"})
    else:
        fields = {"revoked": {"status": "revoked"}, "digest": {"digest": "b" * 64},
                  "subject": {"horse_id": "different-horse"}}[change]
        restricted.update_one(exact, {"$set": fields})

    before = effects(db)
    renewed = draft_review(client, issuer, draft)
    refused = client.post(f"{INVOICES}/{draft['id']}/send", headers=issuer, json={
        "request_id": "tc-exemption-changed", "aging_basis_version": basis,
        "tax_review_version": review["tax_review_version"],
    })
    assert (renewed.status_code, refused.status_code) == (409, 409), (renewed.text, refused.text)
    assert effects(db) == before
    notify.assert_not_awaited()


def accepted_responsibility(client, headers, *, payer="payer", reference="tc-facility-boarding"):
    proposed = ok(client.post(RESPONSIBILITIES, headers=headers["active"], json={
        "request_id": f"tc-responsibility-{payer}", "payer_user_id": payer, "horse_id": "tc-horse",
        "source_reference": reference, "source_version": "v1",
        "reviewed_terms": "Fictional responsibility for TC Barn boarding for the selected horse.",
        "effective_from": "2020-01-01", "issuer_review_confirmed": True,
    }))
    accepted = ok(client.post(f"{RESPONSIBILITIES}/{proposed['id']}/accept", headers=headers[payer],
                              json={"version": proposed["version"], "accept_responsibility": True}))
    assert (accepted["status"], accepted["accepted_version"]) == ("active", proposed["version"])
    return accepted


def assigned_issue(client, issuer, assignment, mode):
    bound = {"payer_assignment_id": assignment["id"], "payer_assignment_version": assignment["version"],
             "billing_agreement_id": assignment["source_reference"]}
    basis = ok(client.get("/api/billing/aging-basis", headers=issuer))["basis_version"]
    command = {"request_id": "tc-assigned-issue", "aging_basis_version": basis}
    if mode == "direct":
        url = INVOICES
        command = payload("open", **bound, **command)
        review = ok(client.post(f"{INVOICES}/tax-review", headers=issuer, json=command))
    else:
        draft = ok(client.post(INVOICES, headers=issuer, json=payload(**bound)))
        url = f"{INVOICES}/{draft['id']}/send"
        review = ok(draft_review(client, issuer, draft))
    return url, {**command, "tax_review_version": review["tax_review_version"]}


def revoke_responsibility(client, issuer, assignment):
    result = ok(client.post(f"{RESPONSIBILITIES}/{assignment['id']}/revoke", headers=issuer,
                            json={"version": assignment["version"], "reason": "Fictional boarding term ended"}))
    assert result["status"] == "revoked"


@pytest.mark.parametrize("mode", ["direct", "send"])
def test_first_issue_fences_exact_accepted_responsibility_in_transaction(billing, monkeypatch, mode):
    client, db, headers, notify = billing
    issuer = headers["active"]
    source(db)
    assignment = accepted_responsibility(client, headers)
    url, command = assigned_issue(client, issuer, assignment, mode)
    stored = db.billing_responsibilities.find_one({"id": assignment["id"], "barn_id": BARN})
    writes = []

    def observe(method):
        async def write(collection, query, *args, **kwargs):
            if collection.name == "billing_responsibilities":
                session = kwargs.get("session")
                writes.append((query, bool(session and session.in_transaction)))
            return await method(collection, query, *args, **kwargs)
        return write

    with monkeypatch.context() as isolated:
        for method in ("update_one", "find_one_and_update"):
            isolated.setattr(AsyncIOMotorCollection, method, observe(getattr(AsyncIOMotorCollection, method)))
        issued = ok(client.post(url, headers=issuer, json=command))
    assert issued["tax_details"] == tax_display()
    assert any(in_transaction and query.get("version") == assignment["version"]
               and query.get("status") == "active" and (
                   query.get("_id") == stored["_id"]
                   or (query.get("id"), query.get("barn_id")) == (assignment["id"], BARN))
               for query, in_transaction in writes), "First issue did not conditionally write the active assignment"
    after = db.billing_responsibilities.find_one({"_id": stored["_id"]})
    assert after != stored
    assert after["facility_tax_revision"] == stored.get("facility_tax_revision", 0) + 1
    assert (after["status"], after["version"], after["accepted_version"]) == (
        "active", assignment["version"], assignment["version"],
    )
    assert ok(client.post(url, headers=issuer, json=command)) == issued
    assert db.billing_responsibilities.find_one({"_id": stored["_id"]}) == after
    revoke_responsibility(client, issuer, assignment)
    assert db.billing_responsibilities.find_one({"_id": stored["_id"]})["version"] == assignment["version"] + 1
    assert notify.await_count == (1 if mode == "send" else 0)


@pytest.mark.parametrize("mode", ["direct", "send"])
def test_original_issuer_recovers_exact_receipt_after_responsibility_revocation(billing, mode):
    client, db, headers, notify = billing
    issuer = headers["active"]
    source(db)
    assignment = accepted_responsibility(client, headers)
    url, command = assigned_issue(client, issuer, assignment, mode)
    issued = ok(client.post(url, headers=issuer, json=command))
    assert issued["tax_details"] == tax_display()
    revoke_responsibility(client, issuer, assignment)
    before = effects(db)

    exact = client.post(url, headers=issuer, json=command)
    changed = client.post(url, headers=issuer, json={**command, "due_date": "2026-11-03"})
    fresh = client.post(url, headers=issuer, json={**command, "request_id": "tc-new-after-revocation"})
    if mode == "direct":
        receipt = ok(client.get(f"{INVOICES}/create-receipts/{command['request_id']}", headers=issuer))
        assert receipt["state"] == "complete" and receipt["invoice"] == issued
    if mode == "send":
        # A deliberate resend is also subject to the ordinary current-payer check.
        resend = client.post(url, headers=issuer, json={"request_id": "tc-deliberate-resend"})
        assert resend.status_code == 409, resend.text
    assert changed.status_code == fresh.status_code == 409
    assert effects(db) == before
    assert notify.await_count == (1 if mode == "send" else 0)
    assert ok(exact) == issued


def test_send_review_matches_current_saved_draft_terms(billing):
    client, db, headers, _ = billing
    issuer = headers["active"]
    source(db)
    draft = ok(client.post(INVOICES, headers=issuer, json=payload()))
    db.invoices.update_one({"id": draft["id"], "barn_id": BARN, "status": "draft"}, {"$set": {
        "issue_date": "2026-10-18", "due_date": "2026-11-03",
        "items": [{"description": "Updated fictional board", "quantity": 2, "unit_amount": 55, "amount": 110}],
    }})
    before = effects(db)
    review = ok(draft_review(client, issuer, draft))
    assert review["tax_details"] == tax_display()
    terms = review.get("reviewed_invoice", {})
    assert {key: terms.get(key) for key in ("owner_name", "horse_name", "issue_date", "due_date", "items")} == {
        "owner_name": "Payer", "horse_name": "Fictional Horse", "issue_date": "2026-10-18", "due_date": "2026-11-03",
        "items": [{"description": "Updated fictional board", "quantity": 2, "unit_amount": 55, "amount": 110}],
    }
    assert effects(db) == before
    basis = ok(client.get("/api/billing/aging-basis", headers=issuer))["basis_version"]
    issued = ok(client.post(f"{INVOICES}/{draft['id']}/send", headers=issuer, json={
        "request_id": "tc-current-reviewed-terms", "aging_basis_version": basis,
        "tax_review_version": review["tax_review_version"],
    }))
    assert (issued["issue_date"], issued["due_date"], issued["items"]) == (
        terms["issue_date"], terms["due_date"], terms["items"],
    )


@pytest.mark.parametrize("explicit", [
    {"currency": "CAD"}, {"issuer_kind": "provider", "issuer_id": "fictional-external-issuer"},
], ids=["currency", "issuer"])
def test_governed_draft_never_silently_discards_unsupported_explicit_terms(billing, explicit):
    client, db, headers, notify = billing
    issuer = headers["owner"]
    source(db)
    before = effects(db)
    response = client.post(INVOICES, headers=issuer, json=payload(**explicit))
    if response.status_code in {409, 422}:
        assert effects(db) == before
    else:
        draft = ok(response)
        stored = db.invoices.find_one({"id": draft["id"], "barn_id": BARN})
        assert {key: stored.get(key) for key in explicit} == explicit
        before_send = effects(db)
        assert draft_review(client, issuer, draft).status_code in {409, 422}
        basis = ok(client.get("/api/billing/aging-basis", headers=issuer))["basis_version"]
        refused = client.post(f"{INVOICES}/{draft['id']}/send", headers=issuer,
                              json={"request_id": "tc-unsupported-draft", "aging_basis_version": basis})
        assert refused.status_code in {409, 422}
        assert effects(db) == before_send
    notify.assert_not_awaited()


@pytest.mark.parametrize("line_shape", ["inconsistent-quantity", "legacy-fixed-amount"])
def test_first_send_validates_persisted_line_arithmetic(billing, line_shape):
    client, db, headers, notify = billing
    issuer = headers["owner"]
    source(db)
    draft = ok(client.post(INVOICES, headers=issuer, json=payload()))
    old_review = ok(draft_review(client, issuer, draft))
    line = {"description": "Historical board", "amount": 110}
    if line_shape == "inconsistent-quantity":
        line.update(quantity=2, unit_amount=50)
    db.invoices.update_one({"id": draft["id"], "barn_id": BARN, "status": "draft"}, {"$set": {"items": [line]}})
    before = effects(db)
    review = draft_review(client, issuer, draft)
    basis = ok(client.get("/api/billing/aging-basis", headers=issuer))["basis_version"]
    command = {"request_id": "tc-stored-line-send", "aging_basis_version": basis}
    url = f"{INVOICES}/{draft['id']}/send"
    if line_shape == "inconsistent-quantity":
        version = (review.json().get("tax_review_version") if review.status_code == 200 else None)
        refused = client.post(url, headers=issuer, json={
            **command, "tax_review_version": version or old_review["tax_review_version"],
        })
        assert review.status_code in {409, 422} and refused.status_code in {409, 422}, (review.text, refused.text)
        assert effects(db) == before
        notify.assert_not_awaited()
    else:
        command["tax_review_version"] = ok(review)["tax_review_version"]
        issued = ok(client.post(url, headers=issuer, json=command))
        assert (issued["status"], issued["tax_details"]) == ("open", tax_display())


def test_exempt_first_issue_fences_the_resolved_restricted_record(billing, monkeypatch):
    client, db, headers, _ = billing
    issuer = headers["active"]
    evidence = publish_exemption(client, db, issuer)
    before = db[EXEMPTION_EVIDENCE].find_one({"_id": evidence["_id"]})
    draft = ok(client.post(INVOICES, headers=issuer, json=payload()))
    review = ok(draft_review(client, issuer, draft))
    basis = ok(client.get("/api/billing/aging-basis", headers=issuer))["basis_version"]
    writes = []

    def observe(method):
        async def write(collection, query, *args, **kwargs):
            if collection.name == EXEMPTION_EVIDENCE:
                session = kwargs.get("session")
                writes.append((query, bool(session and session.in_transaction)))
            return await method(collection, query, *args, **kwargs)
        return write

    url = f"{INVOICES}/{draft['id']}/send"
    command = {"request_id": "tc-exemption-fenced", "aging_basis_version": basis,
               "tax_review_version": review["tax_review_version"]}
    with monkeypatch.context() as isolated:
        for method in ("update_one", "find_one_and_update"):
            isolated.setattr(AsyncIOMotorCollection, method, observe(getattr(AsyncIOMotorCollection, method)))
        issued = ok(client.post(url, headers=issuer, json=command))
    assert issued["tax_details"]["treatment"] == "exempt"
    assert any(in_transaction and (query.get("_id") == evidence["_id"] or
               (query.get("reference"), query.get("barn_id")) == (evidence["reference"], BARN))
               for query, in_transaction in writes), "Exempt issue did not write the resolved source in its transaction"
    saved = db[EXEMPTION_EVIDENCE].find_one({"_id": evidence["_id"]})
    assert saved["facility_tax_revision"] == before.get("facility_tax_revision", 0) + 1
    assert all(saved[key] == value for key, value in evidence.items())
    assert ok(client.post(url, headers=issuer, json=command)) == issued
    assert db[EXEMPTION_EVIDENCE].find_one({"_id": evidence["_id"]}) == saved


@pytest.mark.parametrize("context", ["home", "selected", "legacy-selected"])
def test_frozen_issue_records_effective_issuer_authority_basis(billing, context):
    client, db, headers, _ = billing
    issuer = headers["owner" if context == "home" else "active"]
    if context == "legacy-selected":
        db.account_memberships.update_one({"id": "tc-issuer-membership"}, {"$unset": {"id": ""}})
    source(db)
    draft = ok(client.post(INVOICES, headers=issuer, json=payload()))
    review = ok(draft_review(client, issuer, draft))
    basis = ok(client.get("/api/billing/aging-basis", headers=issuer))["basis_version"]
    issued = ok(client.post(f"{INVOICES}/{draft['id']}/send", headers=issuer, json={
        "request_id": "tc-authority-basis", "aging_basis_version": basis,
        "tax_review_version": review["tax_review_version"],
    }))
    ref = issued[invoice_documents.REFERENCE]
    frozen = db[invoice_documents.COLLECTION].find_one({"_id": ref["id"]})
    proof = frozen["tax_provenance"]
    assert (proof["actor_id"], proof["actor_role"], proof["barn_id"]) == (
        ("owner", "barn_owner", BARN) if context == "home" else ("issuer", "barn_manager", BARN)
    )
    if context == "selected":
        assert proof["authority_membership_id"] == "tc-issuer-membership"
    assert proof.get("authority_basis") == ("home_facility" if context == "home" else "active_facility_membership")
    assert isinstance(proof.get("authority_version"), str) and proof["authority_version"]
    assert proof["authority_version"] != review["tax_review_version"]
    if context == "home":
        db.users.update_one({"id": "owner"}, {"$set": {"role": "horse_owner"}})
    else:
        db.account_memberships.update_one({"user_id": "issuer", "barn_id": BARN},
                                          {"$set": {"membership_status": "revoked"}})
    assert db[invoice_documents.COLLECTION].find_one({"_id": ref["id"]}) == frozen


def test_future_tax_publication_keeps_pre_cutover_coverage(billing):
    client, db, headers, _ = billing
    issuer = headers["active"]
    first = ok(client.post(TAX_SOURCE, headers=issuer, json=publication(
        effective_from="2020-01-01", effective_through="2098-12-31",
    )))
    draft = ok(client.post(INVOICES, headers=issuer, json=payload()))
    review = ok(draft_review(client, issuer, draft))
    basis = ok(client.get("/api/billing/aging-basis", headers=issuer))["basis_version"]
    issued = ok(client.post(f"{INVOICES}/{draft['id']}/send", headers=issuer, json={
        "request_id": "tc-pre-cutover-issued", "aging_basis_version": basis,
        "tax_review_version": review["tax_review_version"],
    }))
    frozen = db[invoice_documents.COLLECTION].find_one({"_id": issued[invoice_documents.REFERENCE]["id"]})
    before_update = effects(db)
    response = client.post(TAX_SOURCE, headers=issuer, json=publication(
        request_id="tc-future-tax-v2", expected_version=first["version"], effective_from="2099-01-01",
        effective_through="2099-12-31", rate_basis_points=800,
    ))
    if response.status_code in {409, 422}:
        assert effects(db) == before_update
        assert ok(client.get(TAX_SOURCE, headers=issuer)) == first
    else:
        assert ok(response)["version"] == 2

    pre_cutover = ok(client.post(INVOICES, headers=issuer, json=payload(
        request_id="tc-before-cutover", issue_date="2098-12-31", due_date="2099-01-15",
    )))
    assert ok(draft_review(client, issuer, pre_cutover))["tax_details"] == tax_display()
    if response.status_code == 200:
        post_cutover = ok(client.post(INVOICES, headers=issuer, json=payload(
            request_id="tc-after-cutover", issue_date="2099-01-01", due_date="2099-01-15",
        )))
        assert ok(draft_review(client, issuer, post_cutover))["tax_details"] == tax_display(rate=800, tax=800)
    assert db[invoice_documents.COLLECTION].find_one({"_id": frozen["_id"]}) == frozen


def test_payer_invoice_allowlist_statically_excludes_internal_change_history():
    # Inspect the projection contract only. No payer endpoint or stored record is exercised here.
    path = Path(__file__).resolve().parents[1] / "core" / "financial_evidence.py"
    tree = ast.parse(path.read_text())
    declaration = next((node.value for node in tree.body if isinstance(node, ast.Assign)
                        and any(isinstance(target, ast.Name) and target.id == "PAYER_INVOICE_FIELDS"
                                for target in node.targets)), None)
    approved = {"id", "owner_id", "horse_id", "issue_date", "due_date", "items", "total", "tax_details"}
    restricted = {"payer_change_history", "payer_change_revision", "payer_changed_at",
                  "create_request_hash", "tax_provenance", "creation_evidence", "_editor_command_proofs"}
    assert declaration is not None, "The payer invoice projection needs an explicit allowlist"
    if isinstance(declaration, ast.Call):
        assert isinstance(declaration.func, ast.Name) and declaration.func.id in {"set", "frozenset"}
        declaration, = declaration.args
    fields = set(ast.literal_eval(declaration))
    assert approved <= fields
    assert fields.isdisjoint(restricted)
    def uses_allowlist(node):
        if isinstance(node, ast.comprehension):
            return isinstance(node.iter, ast.Name) and node.iter.id == "PAYER_INVOICE_FIELDS"
        return (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "select"
                and any(isinstance(arg, ast.Name) and arg.id == "PAYER_INVOICE_FIELDS" for arg in node.args))

    assert any(uses_allowlist(node) for node in ast.walk(tree)), "Use the allowlist to build the payer response"


def test_post_fix_only_current_payer_lists_omit_former_payer_change_history(billing):
    """Select this runtime verification only after reviewing the payer projection fix."""
    check_reassigned_current_payer_lists(billing)


def test_round3_post_fix_only_owner_portal_omits_former_payer_history(billing):
    """POST-FIX ONLY. Also verifies the round 4 portal entitlement."""
    check_reassigned_current_payer_lists(billing, portal=True)


def check_reassigned_current_payer_lists(billing, *, portal=False):
    client, db, headers, _ = billing
    issuer = headers["active"]
    source(db, effective_from="2020-01-01", effective_through="2099-12-31")
    db.users.insert_one({
        "id": "tc-current-payer", "role": "horse_owner", "barn_id": BARN, "minor_status": "adult",
        "full_name": "Current Fictional Payer", "email": "current-payer@example.invalid",
        "email_verified": True, "account_status": "active", "role_status": "active",
    })
    headers["tc-current-payer"] = {
        "Authorization": f"Bearer {create_token('tc-current-payer', 'horse_owner', BARN)}",
    }
    former_reference = "tc-former-agreement-private"
    former = accepted_responsibility(client, headers, reference=former_reference)
    current = accepted_responsibility(client, headers, payer="tc-current-payer", reference="tc-current-agreement")
    day = date.today()
    draft = ok(client.post(INVOICES, headers=issuer, json=payload(
        payer_assignment_id=former["id"], payer_assignment_version=former["version"],
        billing_agreement_id=former_reference, issue_date=day.isoformat(),
        due_date=(day + timedelta(days=14)).isoformat(),
    )))
    plan = ok(client.post("/api/billing/payer-changes/preview", headers=issuer, json={
        "source_assignment_id": former["id"], "source_assignment_version": former["version"],
        "target_assignment_id": current["id"], "target_assignment_version": current["version"],
        "effective_date": day.isoformat(), "items": [{"kind": "draft_invoice", "id": draft["id"]}],
    }))
    applied = ok(client.post(f"/api/billing/payer-changes/{plan['preview_id']}/apply", headers=issuer,
                             json={"confirm_reviewed_preview": True}))
    assert applied["status"] == "complete"
    review = ok(draft_review(client, issuer, draft))
    basis = ok(client.get("/api/billing/aging-basis", headers=issuer))["basis_version"]
    issued = ok(client.post(f"{INVOICES}/{draft['id']}/send", headers=issuer, json={
        "request_id": "tc-reassigned-draft-send", "aging_basis_version": basis,
        "tax_review_version": review["tax_review_version"],
    }))
    saved = db.invoices.find_one({"id": issued["id"], "barn_id": BARN})
    assert saved["payer_change_history"][0]["from"]["payer_assignment_id"] == former["id"]
    assert saved["payer_change_history"][0]["preview_id"] == plan["preview_id"]
    paths = ("/api/owner-portal/billing",) if portal else (INVOICES, "/api/billing/my-invoices")
    for path in paths:
        result = ok(client.get(path, headers=headers["tc-current-payer"]))
        if portal:
            assert result["payment_profiles"] == result["recurring_rules"] == []
            assert result["payment_provider"] == "stripe_ready"
        [bill] = result["invoices"] if portal else result
        assert (bill["id"], bill["owner_id"], bill["tax_details"]) == (issued["id"], "tc-current-payer", tax_display())
        assert bill["payer_assignment_id"] == current["id"]
        assert {"payer_change_history", "payer_change_revision", "payer_changed_at",
                "creation_evidence", "tax_provenance"}.isdisjoint(bill)
        public = json.dumps(bill)
        assert all(private not in public for private in (former["id"], former_reference, plan["preview_id"]))
    if portal:
        # The linked owner model remains available, alongside the current
        # account's invoices and the existing non-invoice envelopes.
        payer_id = "tc-current-payer"
        db.owners.insert_one({"id": "tc-linked-owner", "user_id": payer_id, "barn_id": BARN})
        db.invoices.insert_one({
            "id": "tc-linked-invoice", "owner_id": "tc-linked-owner", "barn_id": BARN,
            "status": "open", "total": 30, "issue_date": day.isoformat(), "due_date": DUE,
        })
        db.payment_profiles.insert_one({"id": "tc-portal-profile", "owner_id": "tc-linked-owner", "barn_id": BARN})
        db.recurring_billing_rules.insert_one({"id": "tc-portal-rule", "owner_id": "tc-linked-owner", "barn_id": BARN})
        pending = ok(client.post(INVOICES, headers=issuer, json=payload(
            request_id="tc-unissued-portal-control", owner_id=payer_id,
            payer_assignment_id=current["id"], payer_assignment_version=current["version"],
            billing_agreement_id=current["source_reference"], issue_date=day.isoformat(),
            due_date=(day + timedelta(days=14)).isoformat(),
        )))
        before = effects(db)
        view = ok(client.get(paths[0], headers=headers[payer_id]))
        assert {row["id"] for row in view["invoices"]} == {issued["id"], "tc-linked-invoice"}
        assert [row["id"] for row in view["payment_profiles"]] == ["tc-portal-profile"]
        assert [row["id"] for row in view["recurring_rules"]] == ["tc-portal-rule"]
        staff = ok(client.get(paths[0], headers=issuer))
        original = next(row for row in staff["invoices"] if row["id"] == issued["id"])
        assert original["payer_change_history"] == saved["payer_change_history"]
        assert any(row["id"] == pending["id"] and row["status"] == "draft" for row in staff["invoices"])
        assert effects(db) == before

        document = client.get(f"{INVOICES}/{issued['id']}/document", headers=headers[payer_id])
        assert "106.25" in pdf_text(document)
        revoke_responsibility(client, issuer, current)
        before = effects(db)
        revoked_view = ok(client.get(paths[0], headers=headers[payer_id]))
        assert [row["id"] for row in revoked_view["invoices"]] == ["tc-linked-invoice"]
        assert revoked_view["payment_profiles"] == view["payment_profiles"]
        assert revoked_view["recurring_rules"] == view["recurring_rules"]
        assert effects(db) == before


@pytest.mark.parametrize("mode", ["direct", "send"])
@pytest.mark.parametrize("context", ["home", "selected"])
def test_round3_conventional_payer_and_horse_share_issue_transaction(billing, monkeypatch, mode, context):
    client, db, headers, notify = billing
    source(db)
    issuer = headers["owner" if context == "home" else "active"]
    issuer_id = "owner" if context == "home" else "issuer"
    if context == "selected":
        db.users.update_one({"id": "payer"}, {"$set": {"barn_id": HOME, "role": "horse_owner"}})
        db.account_memberships.insert_one({
            "id": "tc-payer-membership", "compatibility_key": f"invite:{BARN}:payer:parent",
            "user_id": "payer", "source": "invite", "account_type": "facility", "account_id": BARN,
            "barn_id": BARN, "role": "parent", "membership_status": "active", "role_status": "active",
            "is_primary": False,
        })
    basis = ok(client.get("/api/billing/aging-basis", headers=issuer))["basis_version"]
    command = {"request_id": "tc-conventional-issue", "aging_basis_version": basis}
    if mode == "direct":
        url = INVOICES
        command = payload("open", **command)
        review = ok(client.post(f"{url}/tax-review", headers=issuer, json=command))
    else:
        draft = ok(client.post(INVOICES, headers=issuer, json=payload()))
        url = f"{INVOICES}/{draft['id']}/send"
        review = ok(draft_review(client, issuer, draft))
    command["tax_review_version"] = review["tax_review_version"]

    targets = [
        ("users", db.users.find_one({"id": issuer_id})),
        ("users", db.users.find_one({"id": "payer"})),
        ("horses", db.horses.find_one({"id": "tc-horse", "barn_id": BARN, "owner_id": "payer"})),
    ]
    if context == "selected":
        targets.extend(("account_memberships", db.account_memberships.find_one({"id": ident}))
                       for ident in ("tc-issuer-membership", "tc-payer-membership"))
    writes = []

    def observe(method):
        async def write(collection, query, *args, **kwargs):
            session = kwargs.get("session")
            if session and session.in_transaction:
                writes.append((collection.name, query, session))
            return await method(collection, query, *args, **kwargs)
        return write

    with monkeypatch.context() as spy:
        for method in ("update_one", "find_one_and_update"):
            spy.setattr(AsyncIOMotorCollection, method, observe(getattr(AsyncIOMotorCollection, method)))
        issued = ok(client.post(url, headers=issuer, json=command))
        assert (issued["owner_id"], issued["status"], issued["total"], issued["tax_details"]) == (
            "payer", "open", 106.25, tax_display(),
        )
        saved = effects(db)
        after = [db[name].find_one({"_id": row["_id"]}) for name, row in targets]
        for (name, original_row), committed_row in zip(targets, after, strict=True):
            assert committed_row["facility_tax_revision"] == original_row.get("facility_tax_revision", 0) + 1, (
                name, original_row["id"],
            )
        first_writes = list(writes)
        assert ok(client.post(url, headers=issuer, json=command)) == issued
        assert effects(db) == saved
        assert [db[name].find_one({"_id": row["_id"]}) for name, row in targets] == after
    assert notify.await_count == (1 if mode == "send" else 0)
    assert len(saved["invoices"]) == len(saved[invoice_documents.COLLECTION]) == 1
    issuance_sessions = {id(session) for name, query, session in first_writes
                         if name == ("invoices" if mode == "send" else "invoice_create_receipts")}
    observed = {
        row["id"] for name, row in targets
        if any(col == name and id(session) in issuance_sessions
               and (query.get("_id") == row["_id"] or query.get("id") == row["id"])
               for col, query, session in first_writes)
    }
    assert observed == {row["id"] for _, row in targets}


def test_round3_portal_applies_payer_allowlist_in_scoped_role_branch():
    # Source-only witness. No invoice row is read by this case.
    path = Path(__file__).resolve().parents[1] / "routes" / "backlog.py"
    route = next(node for node in ast.walk(ast.parse(path.read_text()))
                 if isinstance(node, ast.AsyncFunctionDef) and node.name == "owner_portal_billing")
    source_text = ast.unparse(route)
    assert "_owner_link_ids_for_user(db, user, barn_id)" in source_text
    assert "_owner_account_clauses(owner_ids, user.get('id'))" in source_text
    projected_keys = {node.value for node in ast.walk(route) if isinstance(node, ast.Constant)
                      and isinstance(node.value, str)}
    assert {"invoices", "payment_profiles", "recurring_rules", "payment_provider"} <= projected_keys
    called = {node.func.id for node in ast.walk(route)
              if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
    referenced = {node.id for node in ast.walk(route) if isinstance(node, ast.Name)}
    assert "payer_invoice" in called or "payer_invoice" in referenced, (
        "Owner and parent invoice rows still use the management projection"
    )
    assert "public_invoice" in referenced


def test_round3_switch_off_personal_list_preserves_legacy_trainer_binding(billing, monkeypatch):
    client, db, headers, _ = billing
    monkeypatch.delenv("FINANCE_FEATURES")
    db.invoices.insert_one({
        "id": "tc-historical-trainer", "barn_id": BARN, "owner_id": "payer", "status": "open",
        "created_by_role": "trainer", "created_by_user_id": "tc-legacy-trainer",
        "total": 50, "issue_date": ISSUE, "due_date": DUE, "items": [],
    })
    [bill] = ok(client.get("/api/billing/my-invoices", headers=headers["payer"]))
    projection = bill["financial_projection"]
    assert (projection["issuer_kind"], projection["issuer_id"], projection["collectable"]) == (
        "trainer", "tc-legacy-trainer", False,
    )
    assert "explicit reviewed program and payee binding" in projection["collection_hold"]
    assert bill.get("created_by_user_id") == projection["issuer_id"]


def test_round3_changed_responsibility_is_a_definite_preclaim_refusal(billing):
    client, db, headers, notify = billing
    issuer = headers["active"]
    source(db)
    assignment = accepted_responsibility(client, headers)
    url, command = assigned_issue(client, issuer, assignment, "send")
    revoke_responsibility(client, issuer, assignment)
    before = effects(db)
    response = client.post(url, headers=issuer, json=command)
    assert response.status_code == 409
    assert effects(db) == before
    assert not db.invoice_send_attempts.find_one({"request_id": command["request_id"]})
    notify.assert_not_awaited()
    detail = response.json()["detail"]
    assert isinstance(detail, dict) and detail.get("code") == "invoice_responsibility_changed"


def test_round3_send_review_identifies_equal_names_and_unnamed_payer(billing):
    client, db, headers, notify = billing
    issuer = headers["active"]
    source(db)
    db.users.insert_one({
        "id": "tc-other-payer", "role": "parent", "barn_id": BARN, "minor_status": "adult",
        "full_name": "Payer", "email": "other-payer@example.invalid", "email_verified": True,
        "account_status": "active", "role_status": "active",
    })
    choices = ok(client.get(f"{INVOICES}/payers", headers=issuer))
    addresses = {row["id"]: row["email"] for row in choices if row["id"] in {"payer", "tc-other-payer"}}
    assert addresses == {"payer": "payer@example.invalid", "tc-other-payer": "other-payer@example.invalid"}
    drafts = {
        payer_id: ok(client.post(INVOICES, headers=issuer, json=payload(
            owner_id=payer_id, horse_id=None, request_id=f"tc-draft-{payer_id}",
        )))
        for payer_id in addresses
    }
    before = effects(db)
    reviews = {payer_id: ok(draft_review(client, issuer, draft)) for payer_id, draft in drafts.items()}
    def email_scalars(value):
        if isinstance(value, dict):
            value = value.values()
        elif not isinstance(value, list):
            return {value} if isinstance(value, str) and "@" in value else set()
        return {email for child in value for email in email_scalars(child)}

    for payer_id, review in reviews.items():
        assert review["reviewed_invoice"]["owner_name"] == "Payer"
        assert review["reviewed_invoice"].get("owner_email") == addresses[payer_id]
        assert email_scalars(review) == {addresses[payer_id]}
    db.users.update_one({"id": "tc-other-payer"}, {"$unset": {"full_name": ""}})
    unnamed = ok(draft_review(client, issuer, drafts["tc-other-payer"]))
    assert not unnamed["reviewed_invoice"].get("owner_name")
    assert unnamed["reviewed_invoice"].get("owner_email") == addresses["tc-other-payer"]
    assert unnamed["tax_review_version"] != reviews["tc-other-payer"]["tax_review_version"]
    assert effects(db) == before
    notify.assert_not_awaited()


@pytest.mark.parametrize("event", [
    "responsibility-held", "responsibility-held-before-publish",
    "same-command-email", "same-command-delivered", "other-command-email",
])
def test_round3_send_recovery_uses_only_original_command_channel_evidence(billing, monkeypatch, event):
    from core import invoice_email_delivery, invoice_notices
    from routes import billing as routes

    client, db, headers, notify = billing
    issuer = headers["active"]
    source(db)
    held = event.startswith("responsibility-held")
    before_publish = event == "responsibility-held-before-publish"
    if held:
        assignment = accepted_responsibility(client, headers)
        url, command = assigned_issue(client, issuer, assignment, "send")
    else:
        draft = ok(client.post(INVOICES, headers=issuer, json=payload()))
        url = f"{INVOICES}/{draft['id']}/send"
        command = {
            "request_id": "tc-channel-evidence",
            "aging_basis_version": ok(client.get("/api/billing/aging-basis", headers=issuer))["basis_version"],
            "tax_review_version": ok(draft_review(client, issuer, draft))["tax_review_version"],
        }
    real_notify = notify.original_notifier
    no_external_mail = AsyncMock(side_effect=AssertionError("No mail transport in receipt recovery"))
    monkeypatch.setattr(routes, "mailer_send", no_external_mail)

    async def interrupt(store, invoice, *, actor, new_id, request_id):
        if held:
            # Model an ordinary revocation already recorded before the notifier's check.
            updated = await store.billing_responsibilities.update_one(
                {"id": assignment["id"], "barn_id": BARN, "status": "active", "version": assignment["version"]},
                {"$set": {"status": "revoked"}, "$inc": {"version": 1}},
            )
            assert updated.matched_count == 1
            delivery = await real_notify(store, invoice, actor=actor, new_id=new_id, request_id=request_id)
            assert delivery["email"]["status"] == "held"
        else:
            evidence_request = "tc-separate-send" if event == "other-command-email" else request_id
            if evidence_request != request_id:
                pending = invoice_notices.pending(evidence_request, invoice["sent_at"])
                await store.invoices.update_one({"id": invoice["id"], "barn_id": invoice["barn_id"]},
                                                {"$set": {"last_delivery": pending}})
                invoice = {**invoice, "last_delivery": pending}
            attempt, fresh = await invoice_notices.begin(store, invoice, actor, evidence_request)
            assert fresh
            [dispatch_id] = await invoice_email_delivery.prepare(
                store, attempt, [{"user_id": "payer", "address": "payer@example.invalid"}], 0,
            )
            await invoice_email_delivery.record_transport(
                store, dispatch_id, {"status": "provider_accepted", "provider_id": "tc-fictional-message"},
            )
            if event == "same-command-delivered":
                observation = await invoice_email_delivery.ingest(store, {
                    "_id": "tc-fictional-delivery-event", "event_type": "email.delivered",
                    "dispatch_id": dispatch_id, "provider_id": "tc-fictional-message",
                    "event_at": "2026-10-18T12:00:00Z", "body_sha256": "c" * 64,
                    "recipient_digest": invoice_email_delivery.digest_address("payer@example.invalid"),
                })
                assert observation["status"] == "applied"
        raise RuntimeError("Synthetic interruption before send response aggregation")

    notify.side_effect = interrupt
    update_one = AsyncIOMotorCollection.update_one

    async def interrupt_hold_publish(collection, query, update, *args, **kwargs):
        delivery = update.get("$set", {}).get("last_delivery", {})
        if (collection.name == "invoices" and delivery.get("request_id") == command["request_id"]
                and delivery.get("in_app", {}).get("reason") == "responsibility_changed"):
            raise RuntimeError("Synthetic interruption after recording the hold and before publishing it")
        return await update_one(collection, query, update, *args, **kwargs)

    with monkeypatch.context() as isolated:
        if before_publish:
            isolated.setattr(AsyncIOMotorCollection, "update_one", interrupt_hold_publish)
        isolated.setattr(client._transport, "raise_server_exceptions", False)
        assert client.post(url, headers=issuer, json=command).status_code == 500
    notify.assert_awaited_once()
    invoice_id = url.split("/")[-2]
    saved = db.invoices.find_one({"id": invoice_id, "barn_id": BARN})
    assert saved["tax_details"] == tax_display()
    if before_publish:
        pending = saved["last_delivery"]
        assert pending["request_id"] == command["request_id"]
        assert pending["in_app"]["status"] == pending["email"]["status"] == "pending"
        attempt = db.invoice_notice_attempts.find_one({
            "barn_id": BARN, "invoice_id": invoice_id, "request_id": command["request_id"],
        })
        assert attempt["status"] == "complete"
        assert attempt["original_delivery"]["in_app"] == {"status": "held", "reason": "responsibility_changed"}
    elif held:
        assert saved["last_delivery"]["email"]["status"] == "held"
    else:
        dispatch = db.invoice_email_dispatches.find_one({"invoice_id": invoice_id, "barn_id": BARN})
        assert dispatch["transport_status"] == "provider_accepted"
        expected_request = "tc-separate-send" if event == "other-command-email" else command["request_id"]
        assert dispatch["request_id"] == expected_request
        assert bool(dispatch.get("delivered_at")) == (event == "same-command-delivered")
        attempt = db.invoice_notice_attempts.find_one({"_id": dispatch["notice_attempt_id"]})
        assert attempt["delivery"]["email"]["status"] == "pending"

    def snapshot():
        return {**effects(db), **{name: list(db[name].find().sort("_id", 1)) for name in (
            "invoice_notice_attempts", "invoice_email_dispatches", "invoice_email_messages", "invoice_email_events",
        )}}

    before = snapshot()
    receipt = ok(client.post(url, headers=issuer, json=command))
    assert (receipt["id"], receipt["status"], receipt["tax_details"], receipt[invoice_documents.REFERENCE]) == (
        invoice_id, "open", tax_display(), saved[invoice_documents.REFERENCE],
    )
    assert snapshot() == before
    assert len(before["invoice_send_attempts"]) == 1
    notify.assert_awaited_once()
    no_external_mail.assert_not_called()
    delivery = receipt.get("delivery") or {}
    email = delivery.get("email") or {}
    if event == "other-command-email":
        assert receipt["delivery_state"] in {"notification_pending", "notification_unknown"}
        assert not delivery.get("emails")
        assert email.get("status") not in {"provider_accepted", "delivered"}
    elif held:
        assert delivery.get("request_id") == command["request_id"]
        assert (delivery.get("in_app") or {}).get("status") == email.get("status") == "held"
        if before_publish:
            held_reason = {"status": "held", "reason": "responsibility_changed"}
            assert delivery["in_app"] == held_reason
            assert email["outcomes"] == [held_reason]
            row = next(row for row in ok(client.get(INVOICES, headers=issuer)) if row["id"] == invoice_id)
            assert snapshot() == before
            notify.assert_awaited_once()
            no_external_mail.assert_not_called()
            current = row["last_delivery"]
            assert current["request_id"] == command["request_id"]
            assert current["in_app"] == held_reason
            assert current["email"]["status"] == "held"
            assert current["email"]["outcomes"] == [held_reason]
    else:
        assert delivery.get("request_id") == command["request_id"]
        if event == "same-command-delivered":
            # A later delivery observation is distinct from synchronous transport.
            evidence = receipt.get("email_delivery") or email
            assert evidence.get("status") == "delivered" or evidence.get("delivered") == 1
        else:
            assert email.get("provider_accepted") == 1
            assert not email.get("delivered") and email.get("status") != "delivered"


def test_round4_portal_personal_entitlement_source_only():
    """Intended red. Inspect only source before qualifying the portal runtime."""
    path = Path(__file__).resolve().parents[1] / "routes" / "backlog.py"
    route = next(node for node in ast.walk(ast.parse(path.read_text()))
                 if isinstance(node, ast.AsyncFunctionDef) and node.name == "owner_portal_billing")
    source_text = ast.unparse(route)
    assert "_owner_link_ids_for_user" in source_text
    assert "payer_invoice" in source_text
    assert "can_read_personal" in source_text, "Use the issued/current-assignment entitlement for personal rows"


def round4_send(client, issuer, **fields):
    draft = ok(client.post(INVOICES, headers=issuer, json=payload(**fields)))
    return f"{INVOICES}/{draft['id']}/send", {
        "request_id": f"send-{fields['request_id']}",
        "aging_basis_version": ok(client.get("/api/billing/aging-basis", headers=issuer))["basis_version"],
        "tax_review_version": ok(draft_review(client, issuer, draft))["tax_review_version"],
    }


@pytest.mark.parametrize("operation", ["review", "first-send", "receipt"])
def test_round4_normalized_payer_label_collision(billing, operation):
    """Review and first Send are intended reds. Exact committed receipt is a control."""
    client, db, headers, notify = billing
    source(db)
    issuer = headers["active"]
    db.users.insert_one({
        "id": "tc-equal-label", "role": "parent", "barn_id": BARN, "minor_status": "adult",
        "full_name": "Alex Payer", "email": "distinct@example.invalid", "email_verified": True,
        "account_status": "active", "role_status": "active",
    })
    db.users.update_one({"id": "payer"}, {"$set": {"full_name": "Alex Payer"}})
    url, command = round4_send(client, issuer, request_id="tc-colliding-label", horse_id=None)
    if operation == "receipt":
        original = ok(client.post(url, headers=issuer, json=command))
    db.users.update_one({"id": "tc-equal-label"}, {"$set": {
        "full_name": " alex   PAYER ", "email": " PAYER@EXAMPLE.INVALID ",
    }})
    before = effects(db)
    if operation == "receipt":
        assert ok(client.post(url, headers=issuer, json=command)) == original
        notify.assert_awaited_once()
    else:
        response = (client.get(url.removesuffix("/send") + "/tax-review", headers=issuer)
                    if operation == "review" else client.post(url, headers=issuer, json=command))
        assert response.status_code == 409
        assert "payer" in response.text.lower()
        assert any(word in response.text.lower() for word in ("review", "distinguish", "identify"))
        notify.assert_not_awaited()
    assert effects(db) == before


def round4_notice_snapshot(db):
    return {**effects(db), **{name: list(db[name].find().sort("_id", 1)) for name in (
        "invoice_notice_attempts", "invoice_email_dispatches", "invoice_email_messages", "invoice_email_events",
    )}}


def ordinary_send_with_unwritten_bell(billing, monkeypatch, key, *, deliveries=()):
    from core import in_app_notices
    from routes import billing as routes

    client, db, headers, notify = billing
    issuer = headers["active"]
    monkeypatch.delenv("FINANCE_FEATURES", raising=False)
    monkeypatch.setattr(routes, "resolve_delivery_recipients",
                        AsyncMock(return_value={"held": [], "deliveries": list(deliveries)}))
    notify.side_effect = notify.original_notifier
    draft = ok(client.post(INVOICES, headers=issuer, json=payload(request_id=f"tc-bell-draft-{key}")))
    url = f"{INVOICES}/{draft['id']}"
    command = {"request_id": f"tc-bell-send-{key}"}
    basis = ok(client.get("/api/billing/aging-basis", headers=issuer))["basis_version"]
    with monkeypatch.context() as local:
        local.setattr(in_app_notices, "insert_one", AsyncMock(side_effect=RuntimeError("Synthetic unwritten bell")))
        sent = ok(client.post(f"{url}/send", headers=issuer, json={**command, "aging_basis_version": basis}))
    assert not sent.get("tax_details")
    assert sent["delivery"]["in_app"]["status"] == "unknown"
    attempt = db.invoice_notice_attempts.find_one({"barn_id": BARN, "invoice_id": draft["id"], **command})
    assert attempt["sent_at"] == sent["sent_at"]
    assert db.notifications.find_one({"_id": attempt["notification"]["_id"]}) is None
    return url, command, basis, sent, attempt


def observe_ordinary_bell_repair(billing, monkeypatch, url, command, attempt):
    client, _, headers, _ = billing
    transaction_queries = {"find_one": [], "update_one": []}

    def observe(name):
        method = getattr(AsyncIOMotorCollection, name)

        async def call(collection, *args, **kwargs):
            session = kwargs.get("session")
            if collection.name == "invoices" and session is not None and session.in_transaction:
                query = args[0] if args else kwargs.get("filter")
                if query and query.get("id") == attempt["invoice_id"]:
                    transaction_queries[name].append((session, dict(query)))
            return await method(collection, *args, **kwargs)
        return call

    with monkeypatch.context() as spy:
        for name in transaction_queries:
            spy.setattr(AsyncIOMotorCollection, name, observe(name))
        repaired = ok(client.post(f"{url}/notifications/inbox/reconcile", headers=headers["active"], json=command))
    assert repaired["request_id"] == command["request_id"]
    assert repaired["delivery"]["in_app"] == {
        "status": "created", "notification_id": attempt["notification"]["id"],
    }
    assert repaired["email_attempted_by_reconciliation"] is False
    reads, writes = transaction_queries.values()
    assert reads and writes and any(reader is writer for reader, _ in reads for writer, _ in writes)
    original_scope = {"id": attempt["invoice_id"], "barn_id": BARN, "last_delivery.request_id": attempt["request_id"]}
    assert all(all(query.get(key) == value for key, value in original_scope.items()) for _, query in reads + writes)
    return all(query.get("sent_at") == attempt["sent_at"] for _, query in reads + writes)


@pytest.mark.parametrize("generation", ["current", "historical-no-timestamp"])
def test_ordinary_inbox_repair_keeps_original_notice_generation(billing, monkeypatch, generation):
    from routes import billing as routes

    client, db, headers, notify = billing
    mail = AsyncMock(side_effect=AssertionError("No local repair mail transport"))
    monkeypatch.setattr(routes, "mailer_send", mail)
    url, command, basis, sent, attempt = ordinary_send_with_unwritten_bell(billing, monkeypatch, generation)
    if generation == "historical-no-timestamp":
        # Earlier notices predate both the captured time and the Send reservation.
        assert db.invoice_notice_attempts.update_one(
            {"_id": attempt["_id"]}, {"$unset": {"sent_at": "", "delivery.requested_at": ""}},
        ).modified_count == 1
        db.invoices.update_one({"id": attempt["invoice_id"], "barn_id": BARN},
                               {"$unset": {"last_delivery.requested_at": ""}})

    bound_time = observe_ordinary_bell_repair(billing, monkeypatch, url, command, attempt)
    issuer = headers["active"]
    repeated = ok(client.post(f"{url}/notifications/inbox/reconcile", headers=issuer, json=command))
    assert repeated["delivery"]["in_app"]["notification_id"] == attempt["notification"]["id"]
    [bell] = list(db.notifications.find({"invoice_notice_attempt": attempt["_id"]}))
    assert (bell["id"], bell["barn_id"], bell["event_id"], bell["user_id"]) == (
        attempt["notification"]["id"], BARN, attempt["invoice_id"], "payer",
    )
    current = db.invoices.find_one({"id": attempt["invoice_id"], "barn_id": BARN})
    assert current["sent_at"] == sent["sent_at"]
    assert current["last_delivery"]["email"] == sent["delivery"]["email"]
    assert ok(client.post(f"{url}/send", headers=issuer, json={**command, "aging_basis_version": basis})) == sent
    notify.assert_awaited_once()
    mail.assert_not_awaited()
    if generation == "current":
        assert bound_time, "Both the transactional read and conditional writes must use the attempt's saved sent_at"
    else:
        assert "sent_at" not in db.invoice_notice_attempts.find_one({"_id": attempt["_id"]})


@pytest.mark.parametrize("generation", ["current", "historical-no-timestamp"])
def test_repaired_only_ordinary_inbox_repair_refuses_superseded_generation(billing, monkeypatch, generation):
    from routes import billing as routes

    client, db, headers, notify = billing
    mail = AsyncMock(side_effect=AssertionError("No local repair mail transport"))
    monkeypatch.setattr(routes, "mailer_send", mail)
    historical = generation == "historical-no-timestamp"
    control_url, control_command, _, _, control_attempt = ordinary_send_with_unwritten_bell(billing, monkeypatch, "guard")
    assert observe_ordinary_bell_repair(billing, monkeypatch, control_url, control_command, control_attempt), (
        "Missing transactional repair timestamp predicates in the current-generation preflight"
    )

    fixed_time = datetime.fromisoformat(control_attempt["sent_at"])
    monkeypatch.setattr(routes, "_now_utc", lambda: fixed_time)
    url, command, basis, original, attempt = ordinary_send_with_unwritten_bell(billing, monkeypatch, "superseded")
    if historical:
        assert db.invoice_notice_attempts.update_one(
            {"_id": attempt["_id"]}, {"$unset": {"sent_at": ""}},
        ).modified_count == 1
    issuer = headers["active"]
    later_request = {"request_id": "tc-bell-later-generation"}
    # The later ordinary Send reaches its notifier without a new channel observation.
    notify.side_effect = None
    resent = ok(client.post(f"{url}/send", headers=issuer, json=later_request))
    assert resent["sent_at"] == attempt["sent_at"]
    current = db.invoices.find_one({"id": attempt["invoice_id"], "barn_id": BARN})
    assert current["sent_at"] == resent["sent_at"]
    pending = current.get("last_delivery") or {}
    assert pending.get("request_id") == later_request["request_id"], "Ordinary Send must reserve its new request on the invoice"
    assert pending["in_app"]["status"] == pending["email"]["status"] == "pending"
    later_claim = db.invoice_send_attempts.find_one({"invoice_id": attempt["invoice_id"], "barn_id": BARN, **later_request})
    assert later_claim and later_claim["created_at"] == current["sent_at"]

    before = round4_notice_snapshot(db)
    refused = client.post(f"{url}/notifications/inbox/reconcile", headers=issuer, json=command)
    assert refused.status_code == 409, refused.text
    for params in ({}, {"receipt_only": "true"}):
        assert ok(client.post(f"{url}/send", headers=issuer, json={**command, "aging_basis_version": basis}, params=params)) == original
        assert ok(client.post(f"{url}/send", headers=issuer, json=later_request, params=params)) == resent
    conflict = client.post(f"{url}/send", headers=issuer, json={**later_request, "due_date": DUE})
    assert conflict.status_code == 409, conflict.text
    row = next(row for row in ok(client.get(INVOICES, headers=issuer)) if row["id"] == attempt["invoice_id"])
    assert row["last_delivery"] == pending
    assert round4_notice_snapshot(db) == before
    assert db.notifications.find_one({"_id": attempt["notification"]["_id"]}) is None
    assert notify.await_count == 3
    mail.assert_not_awaited()


def test_ordinary_sends_reserve_distinct_requests_at_same_time_and_hold_delayed_begin(billing, monkeypatch):
    from core import invoice_notices
    from routes import billing as routes

    client, db, headers, notify = billing
    url, _, _, _, prior = ordinary_send_with_unwritten_bell(billing, monkeypatch, "prior")
    issuer = headers["active"]
    invoice_scope = {"id": prior["invoice_id"], "barn_id": BARN}
    previous_delivery = db.invoices.find_one(invoice_scope)["last_delivery"]
    fixed_time = datetime.fromisoformat(prior["sent_at"]) + timedelta(seconds=1)
    monkeypatch.setattr(routes, "_now_utc", lambda: fixed_time)
    mail = AsyncMock(side_effect=AssertionError("No local Send mail transport"))
    monkeypatch.setattr(routes, "mailer_send", mail)
    first = {"request_id": "tc-same-time-first"}
    second = {"request_id": "tc-same-time-second"}
    writes = []
    notice_matches = []
    delayed = {}
    update_one = AsyncIOMotorCollection.update_one

    async def observe_write(collection, query, update, *args, **kwargs):
        result = await update_one(collection, query, update, *args, **kwargs)
        fields = update.get("$set", {})
        if collection.name == "invoices" and query.get("id") == prior["invoice_id"] and "sent_at" in fields:
            assert result.matched_count == 1
            writes.append(fields)
        if (collection.name == "invoices" and query.get("id") == prior["invoice_id"] and "sent_at" not in fields
                and (fields.get("last_delivery") or {}).get("request_id") == first["request_id"]):
            notice_matches.append(result.matched_count)
        return result

    async def notify_after_write(store, invoice, *, actor, new_id, request_id):
        scope = {"invoice_id": invoice["id"], "barn_id": BARN}
        pending = invoice_notices.pending(request_id, invoice["sent_at"])
        assert writes[-1].get("last_delivery") == pending, "Ordinary Send must reserve its request in the invoice write"
        current = await store.invoices.find_one(invoice_scope)
        assert current["last_delivery"] == pending
        assert not invoice.get("tax_details")
        if request_id == first["request_id"]:
            delayed.update(invoice, last_delivery=previous_delivery)
            return pending

        assert request_id == second["request_id"]
        assert delayed["sent_at"] == current["sent_at"]
        assert delayed["last_delivery"]["request_id"] == prior["request_id"] != first["request_id"]
        assert await store.invoice_notice_attempts.find_one({**scope, **first}) is None
        before = round4_notice_snapshot(db)
        attempt, fresh = await invoice_notices.begin(store, delayed, actor, first["request_id"])
        assert notice_matches == [0], "Delayed begin must reach its conditional invoice update and match nothing"
        assert not fresh
        assert attempt["request_id"] == first["request_id"]
        assert attempt["delivery"]["in_app"]["status"] == "held"
        assert attempt["delivery"]["email"]["status"] == "not_attempted"
        after = round4_notice_snapshot(db)
        assert any(row["_id"] == attempt["_id"] for row in after["invoice_notice_attempts"])
        after["invoice_notice_attempts"] = [row for row in after["invoice_notice_attempts"] if row["_id"] != attempt["_id"]]
        assert after == before
        return await notify.original_notifier(store, invoice, actor=actor, new_id=new_id, request_id=request_id)

    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", observe_write)
    notify.side_effect = notify_after_write
    original = ok(client.post(f"{url}/send", headers=issuer, json=first))
    newer = ok(client.post(f"{url}/send", headers=issuer, json=second))
    assert original["sent_at"] == newer["sent_at"]
    assert len(writes) == 2
    assert newer["delivery"]["request_id"] == second["request_id"]
    assert newer["delivery"]["in_app"]["status"] == "created"
    assert db.invoices.find_one(invoice_scope)["last_delivery"] == newer["delivery"]
    before = round4_notice_snapshot(db)
    for command, receipt in ((first, original), (second, newer)):
        for params in ({}, {"receipt_only": "true"}):
            assert ok(client.post(f"{url}/send", headers=issuer, json=command, params=params)) == receipt
    row = next(row for row in ok(client.get(INVOICES, headers=issuer)) if row["id"] == prior["invoice_id"])
    assert row["last_delivery"]["request_id"] == second["request_id"]
    assert row["last_delivery"]["in_app"] == newer["delivery"]["in_app"]
    assert round4_notice_snapshot(db) == before
    assert notify.await_count == 3
    mail.assert_not_awaited()


@pytest.mark.parametrize("case", [
    "successor-evidence", "successor-unknown", "absent", "rejected", "processing", "same-clock", "unkeyed",
    "pre-envelope", "old-notice-complete", "old-notice-finishes-late", "later-notice-complete", "recurring-notice",
    "competing-processing", "competing-complete", "competing-rejected",
])
def test_current_invoice_list_uses_proven_historical_send_generation(billing, monkeypatch, case):
    from core import invoice_notices
    from routes import billing as routes

    client, db, headers, notify = billing
    issuer, payer = headers["active"], headers["payer"]
    late_old_notice = case == "old-notice-finishes-late"
    old_receipt_pending = case == "old-notice-complete" or late_old_notice
    later_has_notice = case in {
        "successor-evidence", "pre-envelope", "old-notice-complete", "old-notice-finishes-late", "later-notice-complete",
        "recurring-notice", "competing-processing", "competing-complete", "competing-rejected",
    }
    ambiguous = case in {"competing-processing", "competing-complete"}
    first_time = datetime.fromisoformat(f"{ISSUE}T12:00:00+00:00")
    sent_at = first_time
    monkeypatch.setattr(routes, "_now_utc", lambda: sent_at)
    monkeypatch.setattr(invoice_notices, "now", lambda: (sent_at + timedelta(seconds=1)).isoformat())
    mail = AsyncMock(return_value={"status": "provider_accepted", "id": "tc-historical-email"})
    monkeypatch.setattr(routes, "mailer_send", mail)
    deliveries = [{"user_id": "payer", "address": "payer@example.invalid"}]
    if case == "recurring-notice":
        from routes import recurring_charges

        monkeypatch.delenv("FINANCE_FEATURES")
        monkeypatch.setattr(recurring_charges, "_now_utc", lambda: first_time)
        monkeypatch.setattr(routes, "resolve_delivery_recipients",
                            AsyncMock(return_value={"held": [], "deliveries": deliveries}))
        db.recurring_charges.insert_one({
            "id": "tc-historical-recurring", "barn_id": BARN, "owner_id": "payer", "horse_id": "tc-horse",
            "active": True, "cadence": "monthly", "day_of_month": 17, "due_days": 14, "start_date": ISSUE,
            "items": [{"description": "Fictional board", "quantity": 1, "unit_amount": 110, "amount": 110}],
        })
        assert ok(client.post("/api/admin/recurring-charges/run", headers=headers["owner"],
                              json={"period": ISSUE[:7]}))["generated_count"] == 1
        invoice = db.invoices.find_one({"barn_id": BARN, "recurring_charge_id": "tc-historical-recurring"})
        url = f"{INVOICES}/{invoice['id']}"
        command = {"request_id": f"recurring:{invoice['id']}"}
        notice = db.invoice_notice_attempts.find_one({"barn_id": BARN, "invoice_id": invoice["id"], **command})
        original = old_command = None
    else:
        url, command, basis, original, notice = ordinary_send_with_unwritten_bell(
            billing, monkeypatch, "historical-list", deliveries=deliveries,
        )
        old_command = {**command, "aging_basis_version": basis}
    invoice_id = notice["invoice_id"]
    invoice_scope = {"id": invoice_id, "barn_id": BARN}
    send_scope = {"invoice_id": invoice_id, "barn_id": BARN}
    later_command = {"request_id": "tc-historical-list-later"}
    competitor = {"request_id": "tc-historical-list-competitor"}

    def rows():
        return tuple(next(row for row in ok(client.get(path, headers=actor)) if row["id"] == invoice_id)
                     for path, actor in ((INVOICES, issuer), ("/api/billing/my-invoices", payer)))

    def historical_notice(request):
        scope = {**send_scope, **request}
        assert db.invoice_notice_attempts.update_one(scope, {"$unset": {
            "sent_at": "", "delivery.requested_at": "", "original_delivery.requested_at": "",
        }}).matched_count == 1
        return db.invoice_notice_attempts.find_one(scope)

    if case == "successor-evidence":
        repaired = ok(client.post(f"{url}/notifications/inbox/reconcile", headers=issuer, json=command))
        assert repaired["delivery"]["in_app"]["status"] == "created"
    # Project the saved notice and cached delivery to the development parent's shape.
    old_invoice = db.invoices.find_one(invoice_scope)
    assert old_invoice["sent_at"] == first_time.isoformat()
    old_cache = old_invoice["last_delivery"]
    old_cache.pop("requested_at", None)
    old_notice = historical_notice(command)
    assert old_notice["status"] == "complete"
    if old_receipt_pending:
        # Project the outer receipt as interrupted before its completion write.
        assert db.invoice_send_attempts.update_one({**send_scope, **command, "status": "complete"}, {
            "$set": {"status": "processing"}, "$unset": {"response": "", "completed_at": ""},
        }).modified_count == 1
        original = None
    db.invoices.update_one(invoice_scope, {"$set": {"last_delivery": old_cache}})
    old_staff, old_payer = rows()
    assert old_staff["last_delivery"]["request_id"] == command["request_id"]
    assert old_staff["email_delivery"]["request_id"] == command["request_id"]
    assert bool(old_staff["last_delivery"].get("inbox_reconciliation_available")) == (
        case not in {"successor-evidence", "recurring-notice"}
    )
    if case == "successor-evidence":
        assert old_staff["delivery_state"] == old_payer["delivery_state"] == "sent"

    if case != "same-clock":
        sent_at += timedelta(seconds=5)
        if not late_old_notice:
            assert first_time < datetime.fromisoformat(old_notice["completed_at"]) < sent_at

    def interrupted_send(request, *, finish_notice=False):
        async def stop(store, invoice, **kwargs):
            if finish_notice:
                await notify.original_notifier(store, invoice, **kwargs)
            raise RuntimeError("Synthetic stop before completing Send receipt")

        with monkeypatch.context() as local:
            local.setattr(notify, "side_effect", stop)
            local.setattr(client._transport, "raise_server_exceptions", False)
            assert client.post(f"{url}/send", headers=issuer, json=request).status_code == 500
        written = db.invoices.find_one(invoice_scope)
        assert written["sent_at"] == sent_at.isoformat()
        assert written["last_delivery"]["request_id"] == request["request_id"]

    def rejected_send(request):
        update_one = AsyncIOMotorCollection.update_one

        async def reject_invoice_write(collection, query, update, *args, **kwargs):
            if collection.name == "invoices" and query.get("id") == invoice_id and "sent_at" in update.get("$set", {}):
                query = {**query, "id": "tc-unmatched-invoice"}
            return await update_one(collection, query, update, *args, **kwargs)

        with monkeypatch.context() as local:
            local.setattr(AsyncIOMotorCollection, "update_one", reject_invoice_write)
            response = client.post(f"{url}/send", headers=issuer, json=request)
            assert response.status_code == 409
            assert response.json()["detail"]["code"] == "invoice_send_rejected"

    later = competing_receipt = later_delivery = None
    if later_has_notice:
        monkeypatch.setattr(routes, "resolve_delivery_recipients", AsyncMock(return_value={"held": [], "deliveries": []}))
        notify.side_effect = notify.original_notifier
        if case == "later-notice-complete":
            interrupted_send(later_command, finish_notice=True)
            later_notice = historical_notice(later_command)
            assert later_notice["status"] == "complete"
            assert sent_at < datetime.fromisoformat(later_notice["created_at"]) <= datetime.fromisoformat(
                later_notice["completed_at"]
            )
            later_delivery = later_notice["original_delivery"]
        else:
            later = ok(client.post(f"{url}/send", headers=issuer, json=later_command))
            later_delivery = later["delivery"]
        assert later_delivery["in_app"]["status"] == "created"
    elif case in {"successor-unknown", "same-clock", "unkeyed"}:
        notify.side_effect = None
        notify.return_value = {"inbox": False, "emails": 0}
        later = ok(client.post(f"{url}/send", headers=issuer, json=later_command))
    elif case == "processing":
        interrupted_send(later_command)
    elif case == "rejected":
        rejected_send(later_command)

    if later is not None:
        assert later["sent_at"] == sent_at.isoformat()
        assert rows()[0]["last_delivery"]["request_id"] == later_command["request_id"]
    if case == "competing-processing":
        interrupted_send(competitor)
    elif case == "competing-complete":
        competing_receipt = ok(client.post(f"{url}/send", headers=issuer, json=competitor))
        assert competing_receipt["sent_at"] == later["sent_at"]
        assert competing_receipt["delivery"]["in_app"] != later_delivery["in_app"]
    elif case == "competing-rejected":
        rejected_send(competitor)
    if case.startswith("competing-"):
        other = db.invoice_send_attempts.find_one({**send_scope, **competitor})
        assert other["created_at"] == sent_at.isoformat()
        assert other["status"] == case.removeprefix("competing-")
    if case == "pre-envelope":
        assert db.invoice_send_attempts.update_many({
            **send_scope, "request_id": {"$in": [command["request_id"], later_command["request_id"]]},
        }, {"$unset": {"evidence": ""}}).modified_count == 2

    claim = db.invoice_send_attempts.find_one({**send_scope, **later_command})
    old_claim = db.invoice_send_attempts.find_one({**send_scope, **command})
    if late_old_notice:
        # The historical notifier could publish A's pointer after B's invoice write.
        # Keep A's bound notice and channel facts, shifting only its finish time.
        finish = (sent_at + timedelta(seconds=2)).isoformat()
        assert db.invoice_notice_attempts.update_one({
            **send_scope, **command, "_id": old_notice["_id"], "status": "complete",
        }, {"$set": {"completed_at": finish}}).modified_count == 1
        assert old_claim["status"] == "processing" and "response" not in old_claim
        later_notice = db.invoice_notice_attempts.find_one({**send_scope, **later_command})
        assert old_notice["actor_id"] == old_claim["command"]["actor_id"]
        assert later_notice["actor_id"] == claim["command"]["actor_id"]
        assert old_notice["binding"] == later_notice["binding"] == {
            k: later.get(k) for k in invoice_notices.BINDING
        }
        assert claim["response"] == later
        assert (
            datetime.fromisoformat(old_claim["created_at"]) < datetime.fromisoformat(old_notice["created_at"])
            < datetime.fromisoformat(claim["response"]["sent_at"]) < datetime.fromisoformat(finish)
        )
        assert old_cache["emails"] == 1 and not old_cache["inbox"]
        assert later_delivery["inbox"] and later_delivery["emails"] == 0
    if case == "absent":
        assert claim is None
    else:
        assert claim["created_at"] == sent_at.isoformat()
        expected = {"processing": "processing", "rejected": "rejected", "later-notice-complete": "processing"}
        assert claim["status"] == expected.get(case, "complete")
        if claim["status"] == "processing":
            assert "response" not in claim
        if case == "same-clock":
            assert claim["created_at"] == old_claim["created_at"]
        elif case == "recurring-notice":
            assert old_claim is None
        else:
            assert sent_at > datetime.fromisoformat(old_claim["created_at"])
    if case == "unkeyed":
        old_cache.pop("request_id")
    db.invoices.update_one(invoice_scope, {"$set": {"sent_at": sent_at.isoformat(), "last_delivery": old_cache}})
    before = round4_notice_snapshot(db)
    staff, personal = rows()
    for previous, current in ((old_staff, staff), (old_payer, personal)):
        assert current["sent_at"] == sent_at.isoformat()
        assert (current["status"], current["total"], current["issued_document"]) == (
            previous["status"], previous["total"], previous["issued_document"],
        )
    delivery = staff.get("last_delivery") or {}
    if later_has_notice or case == "successor-unknown":
        assert delivery.get("request_id") != command["request_id"], "Ordered successor must hide the historical delivery pointer"
        assert not delivery.get("inbox_reconciliation_available")
        assert (staff.get("email_delivery") or {}).get("request_id") != command["request_id"]
        if later_has_notice and not ambiguous:
            assert delivery["request_id"] == later_command["request_id"]
            assert delivery["in_app"] == later_delivery["in_app"]
            if late_old_notice:
                assert not delivery["emails"] and not staff.get("email_delivery")
            assert staff["delivery_state"] == personal["delivery_state"] == "sent"
        else:
            if ambiguous:
                assert not delivery.get("request_id")
                assert not staff.get("email_delivery")
                assert (delivery.get("in_app") or {}).get("status") in (None, "unknown")
                assert (delivery.get("email") or {}).get("status") in (None, "unknown")
            else:
                assert db.invoice_notice_attempts.find_one({**send_scope, **later_command}) is None
            assert not delivery.get("inbox") and not delivery.get("emails")
            assert staff["delivery_state"] == personal["delivery_state"] == "notification_unknown"
    else:
        assert delivery.get("request_id") == (None if case == "unkeyed" else command["request_id"])
        assert delivery["in_app"] == old_staff["last_delivery"]["in_app"]
        assert personal["delivery_state"] == old_payer["delivery_state"]
    assert not {"last_delivery", "email_delivery"} & personal.keys()
    for request, receipt in ((old_command, original), (later_command, later), (competitor, competing_receipt)):
        if receipt is not None:
            for params in ({}, {"receipt_only": "true"}):
                assert ok(client.post(f"{url}/send", headers=issuer, json=request, params=params)) == receipt
    pending_receipt = old_command if old_receipt_pending else {
        "later-notice-complete": later_command, "competing-processing": competitor,
    }.get(case)
    if pending_receipt:
        for params in ({}, {"receipt_only": "true"}):
            response = client.post(f"{url}/send", headers=issuer, json=pending_receipt, params=params)
            assert response.status_code == 409
            assert "still processing" in response.json()["detail"]
    assert round4_notice_snapshot(db) == before
    mail.assert_awaited_once()

    if case == "successor-unknown":
        assert client.post(f"{url}/notifications/inbox/reconcile", headers=issuer, json=command).status_code == 409
        assert round4_notice_snapshot(db) == before
        opened = ok(client.post(f"{url}/viewed", headers=payer))
        assert all(row["delivery_state"] == "viewed" and row["viewed_at"] == opened["viewed_at"] for row in rows())
        db.invoices.update_one(invoice_scope, {"$set": {"status": "overdue"}})
        assert all(row["delivery_state"] == row["status"] == "overdue" for row in rows())


@pytest.mark.parametrize("outcome", ["no-address", "accepted", "unrecorded"])
def test_current_invoice_read_agrees_with_interrupted_send_receipt(billing, monkeypatch, outcome):
    from core import invoice_notices
    from routes import billing as routes

    client, db, headers, notify = billing
    issuer = headers["active"]
    source(db)
    if outcome == "no-address":
        db.users.update_one({"id": "payer", "barn_id": BARN}, {"$unset": {"email": "", "email_verified": ""}})
    url, command = round4_send(client, issuer, request_id="tc-current-dispatch-draft")
    notify.side_effect = notify.original_notifier
    transport = AsyncMock(return_value={"status": "provider_accepted", "id": "tc-local-provider-receipt"})
    monkeypatch.setattr(routes, "mailer_send", transport)
    channel = invoice_notices.channel

    async def stop_before_prepare(store, attempt, name, result):
        current = await channel(store, attempt, name, result)
        if name == "email":
            assert result["status"] == "unknown"
            raise RuntimeError("Synthetic interruption before preparing any email dispatch")
        return current

    async def stop_before_finish(store, attempt, email):
        assert email["status"] == ("held" if outcome == "no-address" else "provider_accepted")
        raise RuntimeError("Synthetic interruption before writing final email aggregate")

    if outcome == "unrecorded":
        monkeypatch.setattr(invoice_notices, "channel", stop_before_prepare)
    else:
        monkeypatch.setattr(invoice_notices, "finish", stop_before_finish)
    with monkeypatch.context() as isolated:
        isolated.setattr(client._transport, "raise_server_exceptions", False)
        assert client.post(url, headers=issuer, json=command).status_code == 500

    invoice_id = url.split("/")[-2]
    scope = {"barn_id": BARN, "invoice_id": invoice_id, "request_id": command["request_id"]}
    stored_invoice = db.invoices.find_one({"id": invoice_id, "barn_id": BARN})
    attempt = db.invoice_notice_attempts.find_one(scope)
    assert stored_invoice["last_delivery"]["email"]["status"] == attempt["delivery"]["email"]["status"] == "unknown"
    assert stored_invoice["last_delivery"]["request_id"] == attempt["request_id"]
    assert attempt["status"] == "processing" and "original_delivery" not in attempt
    [bell] = list(db.notifications.find({"invoice_notice_attempt": attempt["_id"]}))
    assert (bell["barn_id"], bell["event_id"], bell["user_id"], bell.get("read_at")) == (BARN, invoice_id, "payer", None)
    dispatches = list(db.invoice_email_dispatches.find(scope))
    if outcome == "no-address":
        assert (attempt["email_dispatch_ids"], attempt["email_dispatch_held_count"], dispatches) == ([], 1, [])
    elif outcome == "accepted":
        [dispatch] = dispatches
        assert attempt["email_dispatch_ids"] == [dispatch["_id"]]
        assert (dispatch["recipient_user_id"], dispatch["transport_status"], dispatch.get("delivered_at")) == (
            "payer", "provider_accepted", None,
        )
    else:
        assert "email_dispatch_ids" not in attempt and not dispatches

    before = round4_notice_snapshot(db)
    audit_scope = {"barn_id": BARN, "resource_type": "invoice", "resource_id": invoice_id,
                   "action": "invoice.send_receipt_checked"}
    audit_count = db.audit_log.count_documents(audit_scope)
    receipt = ok(client.post(url, headers=issuer, json=command, params={"receipt_only": "true"}))
    assert db.audit_log.count_documents(audit_scope) == audit_count + 1
    assert receipt["id"] == invoice_id and receipt["tax_details"] == tax_display()
    assert receipt["delivery"]["request_id"] == command["request_id"]
    assert receipt["delivery"]["in_app"] == {"status": "created", "notification_id": bell["id"]}
    expected_email = {"no-address": "held", "accepted": "provider_accepted", "unrecorded": "unknown"}[outcome]
    assert receipt["delivery"]["email"]["status"] == expected_email
    evidence = receipt.get("email_delivery")
    if outcome == "unrecorded":
        assert evidence is None
    else:
        count = "held" if outcome == "no-address" else "awaiting_receipt"
        assert evidence["request_id"] == command["request_id"]
        assert (evidence["status"], evidence[count], evidence["delivered"]) == (count, 1, 0)
    assert round4_notice_snapshot(db) == before

    row = next(row for row in ok(client.get(INVOICES, headers=issuer)) if row["id"] == invoice_id)
    assert round4_notice_snapshot(db) == before
    assert db.audit_log.count_documents(audit_scope) == audit_count + 1
    assert notify.await_count == 1 and transport.await_count == (1 if outcome == "accepted" else 0)
    assert (row["status"], row.get("viewed_at"), row.get("paid_at")) == ("open", None, None)
    assert row["last_delivery"]["request_id"] == command["request_id"]
    assert row["last_delivery"]["in_app"] == receipt["delivery"]["in_app"]
    assert row.get("email_delivery") == evidence
    if outcome == "unrecorded":
        assert row["last_delivery"]["email"]["status"] == "unknown"


@pytest.mark.parametrize(("processing", "second_accepted", "binding", "terminal"), [
    pytest.param(False, True, "absent", None, id="accepted-copy-lag"),
    pytest.param(False, False, "absent", None, id="unobserved"),
    pytest.param(False, True, "matching", None, id="completed-matching-binding"),
    pytest.param(False, True, "different", None, id="completed-different-binding"),
    pytest.param(True, True, "absent", None, id="processing-accepted-copy-lag"),
    pytest.param(True, False, "absent", None, id="processing-unobserved"),
    pytest.param(False, True, "absent", "different-delivery", id="completed-different-terminal-message"),
    pytest.param(True, True, "absent", "different-delivery", id="processing-different-terminal-message"),
    pytest.param(False, True, "absent", "matching-delivery", id="completed-matching-terminal-message"),
    pytest.param(True, False, "absent", "unobserved-bounce", id="processing-terminal-without-acceptance"),
])
def test_current_invoice_read_preserves_completed_recipient_outcomes(
    billing, monkeypatch, processing, second_accepted, binding, terminal,
):
    from core import invoice_email_delivery, invoice_notices
    from routes import billing as routes

    client, db, headers, notify = billing
    issuer = headers["active"]
    source(db)
    secondary = "tc-copy-recipient"
    db.users.insert_one({
        "id": secondary, "role": "parent", "barn_id": BARN, "minor_status": "adult",
        "full_name": "Synthetic Copy Recipient", "email": "tc-copy@example.invalid", "email_verified": True,
        "account_status": "active", "role_status": "active",
    })
    url, command = round4_send(client, issuer, request_id="tc-recipient-outcomes-draft")
    invoice_id = url.split("/")[-2]
    destinations = {"payer": "payer@example.invalid", secondary: "tc-copy@example.invalid"}
    second_message = "tc-copy-provider-receipt"
    other_dispatch = None
    notify.side_effect = notify.original_notifier
    if binding == "different":
        # A previous Send in the same issuer's workspace already owns the
        # message. Give it a distinct invoice and use the ordinary writer.
        other_url, other_command = round4_send(client, issuer, request_id="tc-earlier-message-draft")
        earlier_transport = AsyncMock(return_value={"status": "provider_accepted", "id": second_message})
        monkeypatch.setattr(routes, "mailer_send", earlier_transport)
        other = ok(client.post(other_url, headers=issuer, json=other_command))
        assert other["id"] != invoice_id and other["delivery"]["emails"] == 1
        earlier_transport.assert_awaited_once()
        other_dispatch = earlier_transport.await_args.kwargs["invoice_notice_dispatch"]
        notify.reset_mock()

    # Supply two distinct eligible synthetic destinations at the email resolver
    # boundary. The invoice, payer authorization, inbox and Send writers stay real.
    recipients = AsyncMock(return_value={"held": [], "deliveries": [
        {"user_id": "payer", "address": destinations["payer"], "as": "recipient"},
        {"user_id": secondary, "address": destinations[secondary], "as": "guardian_copy"},
    ]})
    monkeypatch.setattr(routes, "resolve_delivery_recipients", recipients)
    transport = AsyncMock(side_effect=[
        {"status": "provider_accepted", "id": "tc-primary-provider-receipt"},
        {"status": "provider_accepted", "id": second_message} if second_accepted else {},
    ])
    monkeypatch.setattr(routes, "mailer_send", transport)
    record = invoice_email_delivery.record_transport
    failed_copies = []
    events = []
    terminal_message = second_message if terminal == "matching-delivery" else "tc-terminal-provider-message"
    terminal_kind = "bounced" if terminal == "unobserved-bounce" else "delivered"

    async def record_with_one_copy_failure(store, dispatch_id, outcome):
        if terminal and outcome["user_id"] == secondary:
            # The scoped provider event reached the prepared dispatch before the
            # synchronous transport copy. Call the local writer directly.
            events.append(await invoice_email_delivery.ingest(store, {
                "_id": "tc-terminal-recipient-event", "event_type": f"email.{terminal_kind}",
                "dispatch_id": dispatch_id, "provider_id": terminal_message,
                "event_at": "2026-10-18T12:00:00Z", "body_sha256": "d" * 64,
                "recipient_digest": invoice_email_delivery.digest_address(destinations[secondary]),
            }))
        if binding != "matching" and outcome.get("provider_id") == second_message:
            failed_copies.append(dispatch_id)
            raise RuntimeError("Synthetic transport copy write failed before saving")
        await record(store, dispatch_id, outcome)

    if binding == "matching":
        update = AsyncIOMotorCollection.update_one

        async def stop_after_binding(collection, query, values, *args, **kwargs):
            if (collection.name == "invoice_email_dispatches"
                    and values.get("$set", {}).get("provider_id") == second_message):
                failed_copies.append(query["_id"])
                raise RuntimeError("Synthetic transport copy write failed after saving the binding")
            return await update(collection, query, values, *args, **kwargs)

        monkeypatch.setattr(AsyncIOMotorCollection, "update_one", stop_after_binding)
    else:
        monkeypatch.setattr(invoice_email_delivery, "record_transport", record_with_one_copy_failure)

    if processing:
        channel = invoice_notices.channel

        async def stop_before_completion(store, attempt, name, outcome):
            current = await channel(store, attempt, name, outcome)
            if name == "email" and outcome.get("outcomes"):
                raise RuntimeError("Synthetic interruption after the recipient results were saved")
            return current

        monkeypatch.setattr(invoice_notices, "channel", stop_before_completion)
        with monkeypatch.context() as isolated:
            isolated.setattr(client._transport, "raise_server_exceptions", False)
            assert client.post(url, headers=issuer, json=command).status_code == 500
        sent = None
    else:
        sent = ok(client.post(url, headers=issuer, json=command))
    recipients.assert_awaited_once()
    assert recipients.await_args.kwargs["channel"] == "email"
    assert recipients.await_args.kwargs["recipient_user_ids"] == ["payer"]
    scope = {"barn_id": BARN, "invoice_id": invoice_id, "request_id": command["request_id"]}
    attempt = db.invoice_notice_attempts.find_one(scope)
    send_attempt = db.invoice_send_attempts.find_one(scope)
    if processing:
        assert attempt["status"] == "processing" and "original_delivery" not in attempt
        assert send_attempt["status"] == "issued" and "response" not in send_attempt
        original_delivery = attempt["delivery"]
    else:
        assert attempt["status"] == send_attempt["status"] == "complete"
        original_delivery = attempt["original_delivery"]
        assert sent["delivery"] == original_delivery
    assert original_delivery["in_app"]["status"] == "created"
    assert original_delivery["emails"] == (2 if second_accepted else 1)
    second_status = "provider_accepted" if second_accepted else "unknown"
    assert {outcome["user_id"]: outcome["status"] for outcome in original_delivery["email"]["outcomes"]} == {
        "payer": "provider_accepted", secondary: second_status,
    }
    if second_accepted:
        saved_copy = next(outcome for outcome in original_delivery["email"]["outcomes"] if outcome["user_id"] == secondary)
        assert saved_copy["provider_id"] == second_message

    dispatches = {row["recipient_user_id"]: row for row in db.invoice_email_dispatches.find(scope)}
    assert dispatches.keys() == destinations.keys()
    for call, (recipient, address) in zip(transport.await_args_list, destinations.items(), strict=True):
        dispatch = dispatches[recipient]
        assert dispatch["notice_attempt_id"] == attempt["_id"]
        assert dispatch["recipient_digest"] == invoice_email_delivery.digest_address(address)
        assert dispatch["_id"] in attempt["email_dispatch_ids"]
        assert call.args[0] == address and call.kwargs["invoice_notice_dispatch"] == dispatch["_id"]
        if terminal and recipient == secondary:
            assert dispatch["provider_id"] == terminal_message
            assert dispatch[f"{terminal_kind}_at"] == "2026-10-18T12:00:00Z"
            assert not dispatch.get("correlation_held")
        else:
            assert not dispatch.get("delivered_at") and not dispatch.get("bounced_at")
    if terminal:
        assert events == [{"received": True, "status": "applied"}]
        assert db.invoice_email_messages.find_one({"_id": terminal_message})["dispatch_id"] == dispatches[secondary]["_id"]
    assert dispatches["payer"]["transport_status"] == "provider_accepted"
    assert dispatches[secondary]["transport_status"] == ("pending" if second_accepted else "unknown")
    assert failed_copies == ([dispatches[secondary]["_id"]] if second_accepted else [])
    mapping = db.invoice_email_messages.find_one({"_id": second_message})
    if terminal == "matching-delivery":
        assert mapping["dispatch_id"] == dispatches[secondary]["_id"]
    elif binding == "absent":
        assert mapping is None
    else:
        assert mapping["dispatch_id"] == (other_dispatch if binding == "different" else dispatches[secondary]["_id"])

    def staff_invoice():
        return next(row for row in ok(client.get(INVOICES, headers=issuer)) if row["id"] == invoice_id)

    before = round4_notice_snapshot(db)
    audit_scope = {"barn_id": BARN, "resource_type": "invoice", "resource_id": invoice_id,
                   "action": "invoice.send_receipt_checked"}
    audit_count = db.audit_log.count_documents(audit_scope)
    unopened = staff_invoice()
    assert (unopened["status"], unopened.get("viewed_at"), unopened.get("paid_at")) == ("open", None, None)
    if second_accepted:
        assert unopened["delivery_state"] == "sent"
    receipt = ok(client.post(url, headers=issuer, json=command, params={"receipt_only": "true"}))
    if processing:
        assert receipt["delivery"]["request_id"] == command["request_id"]
        assert receipt["delivery"]["in_app"] == unopened["last_delivery"]["in_app"] == original_delivery["in_app"]
        assert receipt["delivery"]["emails"] == unopened["last_delivery"]["emails"] == original_delivery["emails"]
        assert receipt["email_delivery"] == unopened["email_delivery"]
    else:
        assert receipt == sent
    assert round4_notice_snapshot(db) == before
    assert db.audit_log.count_documents(audit_scope) == audit_count + 1
    assert notify.await_count == 1 and transport.await_count == 2

    if processing:
        candidates = (unopened, receipt)
    else:
        # Follow the owner billing card: read the payer's own list, then record the view.
        payer_row = next(row for row in ok(client.get("/api/billing/my-invoices", headers=headers["payer"]))
                         if row["id"] == invoice_id)
        assert payer_row["sent_at"] and not payer_row.get("viewed_at")
        assert round4_notice_snapshot(db) == before
        opened = ok(client.post(f"{INVOICES}/{invoice_id}/viewed", headers=headers["payer"]))
        assert opened["id"] == invoice_id and opened["viewed_at"]
        after_open = round4_notice_snapshot(db)
        assert {key: rows for key, rows in after_open.items() if key != "invoices"} == {
            key: rows for key, rows in before.items() if key != "invoices"
        }
        viewed = staff_invoice()
        assert viewed["delivery_state"] == "viewed" and viewed["viewed_at"] == opened["viewed_at"]
        assert ok(client.post(url, headers=issuer, json=command, params={"receipt_only": "true"})) == sent
        assert round4_notice_snapshot(db) == after_open
        assert notify.await_count == 1 and transport.await_count == 2
        candidates = (unopened, viewed)

    accepted_count = 2 if second_accepted and binding != "different" and not terminal else 1
    for row in candidates:
        evidence = row["email_delivery"]
        assert evidence["request_id"] == command["request_id"]
        assert set(evidence) == {
            "protocol", "request_id", "status", "delivered", "bounced", "conflicting",
            "awaiting_receipt", "not_sent", "unknown", "held",
        }
        assert {key: evidence[key] for key in ("awaiting_receipt", "unknown", "conflicting", "delivered", "bounced")} == {
            "awaiting_receipt": accepted_count,
            "unknown": int(not second_accepted and not terminal),
            "conflicting": int(binding == "different" or terminal == "different-delivery"),
            "delivered": int(terminal == "matching-delivery"),
            "bounced": int(terminal == "unobserved-bounce"),
        }


@pytest.mark.parametrize("bell", ["matching", "missing", "id", "barn_id", "user_id",
                                 "event_id", "invoice_notice_attempt", "guardian-copy", "complete", "later-current"])
def test_round4_interrupted_send_recovers_only_exact_payer_bell(billing, monkeypatch, bell):
    """Round 4 receipt assertions precede the new round 5 staff refresh assertions."""
    from core import invoice_notices
    from routes import billing as routes

    client, db, headers, notify = billing
    issuer = headers["active"]
    source(db)
    url, command = round4_send(client, issuer, request_id="tc-bell-ack-draft")
    notify.side_effect = notify.original_notifier
    recipients = AsyncMock(return_value={"held": [], "deliveries": []})
    monkeypatch.setattr(routes, "resolve_delivery_recipients", recipients)
    mail = AsyncMock()
    monkeypatch.setattr(routes, "mailer_send", mail)
    channel = invoice_notices.channel

    async def interrupt(store, attempt, name, outcome):
        if name == "in_app" and bell != "complete":
            assert outcome["status"] == "created"
            raise RuntimeError("Synthetic interruption after local bell write")
        return await channel(store, attempt, name, outcome)

    monkeypatch.setattr(invoice_notices, "channel", interrupt)
    if bell == "complete":
        original = ok(client.post(url, headers=issuer, json=command))
        assert original["delivery"]["in_app"]["status"] == "created"
    else:
        with monkeypatch.context() as isolated:
            isolated.setattr(client._transport, "raise_server_exceptions", False)
            assert client.post(url, headers=issuer, json=command).status_code == 500
    attempt = db.invoice_notice_attempts.find_one({"request_id": command["request_id"]})
    expected = attempt["notification"]
    stored = db.notifications.find_one({"_id": expected["_id"]})
    fields = ("_id", "id", "barn_id", "user_id", "event_id", "invoice_notice_attempt")
    assert {key: stored[key] for key in fields} == {key: expected[key] for key in fields}
    if bell in {"missing", "guardian-copy", "complete"}:
        db.notifications.delete_one({"_id": expected["_id"]})
        if bell == "guardian-copy":
            copy_id = expected["id"] + ":guardian:tc-guardian"
            db.notifications.insert_one({**stored, "_id": copy_id, "id": copy_id, "link": None,
                                         "user_id": "tc-guardian", "guardian_copy_for": expected["user_id"]})
    elif bell in fields:
        db.notifications.update_one({"_id": expected["_id"]}, {"$set": {bell: "tc-different"}})

    current_request = command["request_id"]
    send_count = 1
    if bell == "later-current":
        current_request = "tc-bell-later-send"
        notify.side_effect = RuntimeError("Synthetic interruption before later notification")
        with monkeypatch.context() as isolated:
            isolated.setattr(client._transport, "raise_server_exceptions", False)
            assert client.post(url, headers=issuer, json={"request_id": current_request}).status_code == 500
        send_count = 2
        assert db.invoices.find_one({"id": attempt["invoice_id"]})["last_delivery"]["request_id"] == current_request

    before = round4_notice_snapshot(db)
    receipt = ok(client.post(url, headers=issuer, json=command))
    assert receipt["id"] == attempt["invoice_id"] and receipt["tax_details"] == tax_display()
    assert round4_notice_snapshot(db) == before
    assert notify.await_count == send_count
    mail.assert_not_awaited()
    if bell == "complete":
        assert receipt == original
    elif bell in {"matching", "later-current"}:
        assert receipt["delivery"]["inbox"] is True
        assert receipt["delivery"]["in_app"] == {"status": "created", "notification_id": expected["id"]}
    else:
        assert receipt["delivery"]["inbox"] is False
        assert receipt["delivery"]["in_app"]["status"] in {"pending", "unknown"}

    row = next(row for row in ok(client.get(INVOICES, headers=issuer)) if row["id"] == attempt["invoice_id"])
    assert row["last_delivery"]["request_id"] == current_request
    assert row["tax_details"] == receipt["tax_details"]
    assert round4_notice_snapshot(db) == before
    assert notify.await_count == send_count
    mail.assert_not_awaited()
    if bell in {"matching", "complete"}:
        assert row["last_delivery"]["in_app"] == {"status": "created", "notification_id": expected["id"]}
        assert row["last_delivery"]["inbox"] is True
        assert not row["last_delivery"].get("inbox_reconciliation_available")
        assert row["delivery_state"] != "viewed"
    else:
        assert row["last_delivery"]["in_app"]["status"] in {"pending", "unknown"}
        assert row["last_delivery"]["inbox"] is False


def test_round4_later_deliberate_send_stays_current(billing, monkeypatch):
    """Both Sends complete with separate receipts and the later link stays current."""
    from routes import billing as routes

    client, db, headers, notify = billing
    issuer = headers["active"]
    source(db)
    url, original = round4_send(client, issuer, request_id="tc-earlier-draft")
    later = {"request_id": "tc-later-deliberate"}
    earlier_waiting, release_earlier = Event(), Event()
    real_notify = notify.original_notifier
    mail = AsyncMock()
    monkeypatch.setattr(routes, "mailer_send", mail)
    monkeypatch.setattr(routes, "resolve_delivery_recipients", AsyncMock(
        return_value={"held": [], "deliveries": []}))

    async def ordered(store, invoice, *, actor, new_id, request_id):
        if request_id == original["request_id"]:
            earlier_waiting.set()
            assert await asyncio.to_thread(release_earlier.wait, 15)
        return await real_notify(store, invoice, actor=actor, new_id=new_id, request_id=request_id)

    notify.side_effect = ordered
    invoice_id = url.split("/")[-2]
    scope = {"id": invoice_id, "barn_id": BARN}
    with ThreadPoolExecutor(max_workers=1) as worker:
        first = worker.submit(client.post, url, headers=issuer, json=original)
        try:
            assert earlier_waiting.wait(15), "First issue never reached the notification boundary"
            saved = db.invoices.find_one(scope)
            assert saved["status"] == "open" and saved["tax_details"] == tax_display()
            latest = ok(client.post(url, headers=issuer, json=later))
            assert latest["delivery"]["request_id"] == later["request_id"]
            assert db.invoices.find_one(scope)["last_delivery"]["request_id"] == later["request_id"]
        finally:
            release_earlier.set()
        earlier = ok(first.result(timeout=15))
    assert earlier["id"] == latest["id"] == invoice_id
    assert earlier["delivery"]["request_id"] == original["request_id"]
    for command, response in ((original, earlier), (later, latest)):
        attempt_scope = {
            "invoice_id": invoice_id, "barn_id": BARN, "request_id": command["request_id"],
        }
        attempt = db.invoice_send_attempts.find_one(attempt_scope)
        assert attempt["command"]["actor_id"] == "issuer"
        assert (attempt["status"], attempt["response"]) == ("complete", response)
        notice = db.invoice_notice_attempts.find_one(attempt_scope)
        assert (notice["status"], notice["original_delivery"]) == ("complete", response["delivery"])
    current_notice = db.invoices.find_one(scope)["last_delivery"]["request_id"]
    before = round4_notice_snapshot(db)
    check = {"receipt_only": "true"}
    recovered = ok(client.post(url, headers=issuer, json=original, params=check))
    assert recovered == earlier
    assert recovered["id"] == invoice_id
    assert recovered[invoice_documents.REFERENCE] == saved[invoice_documents.REFERENCE]
    assert recovered["tax_details"] == tax_display()
    assert ok(client.post(url, headers=issuer, json=later, params=check)) == latest
    assert round4_notice_snapshot(db) == before
    assert len(before["invoice_send_attempts"]) == notify.await_count == 2
    assert len(before["notifications"]) in {1, 2}
    assert len({row["invoice_notice_attempt"] for row in before["notifications"]}) == len(before["notifications"])
    mail.assert_not_awaited()
    assert current_notice == later["request_id"]


@pytest.mark.parametrize("bell_outcome", ["created", "unknown"])
def test_governed_deliberate_resend_recovers_own_receipt_after_channel_completion(billing, monkeypatch, bell_outcome):
    from core import in_app_notices
    from routes import billing as routes

    client, db, headers, notify = billing
    issuer = headers["active"]
    first_source = source(db)
    url, first_command = round4_send(client, issuer, request_id="tc-resend-recovery-draft")
    invoice_id = url.split("/")[-2]
    invoice_scope = {"id": invoice_id, "barn_id": BARN}
    send_scope = {"invoice_id": invoice_id, "barn_id": BARN}
    second_command = {"request_id": "tc-resend-recovery-second"}
    second_scope = {**send_scope, **second_command}
    mail = AsyncMock(side_effect=AssertionError("No mail transport for the local receipt fixture"))
    monkeypatch.setattr(routes, "mailer_send", mail)
    monkeypatch.setattr(routes, "resolve_delivery_recipients", AsyncMock(return_value={"held": [], "deliveries": []}))
    notify.side_effect = notify.original_notifier
    original = ok(client.post(url, headers=issuer, json=first_command))
    assert original["tax_details"] == tax_display()
    first_scope = {**send_scope, "request_id": first_command["request_id"]}
    first_attempt = db.invoice_send_attempts.find_one(first_scope)
    assert (first_attempt["status"], first_attempt["response"]) == ("complete", original)
    ref = original[invoice_documents.REFERENCE]
    frozen = db[invoice_documents.COLLECTION].find_one({"_id": ref["id"]})
    replace_source(db, first_source)

    observed = {}

    async def observe_reservation(store, invoice, *, actor, new_id, request_id):
        assert request_id == second_command["request_id"]
        attempt = await store.invoice_send_attempts.find_one(second_scope)
        assert attempt and attempt["status"] in {"processing", "issued"}
        assert attempt["command"]["actor_id"] == actor["id"] == "issuer"
        assert attempt["evidence"]["amount_cents"] == 10625
        current = await store.invoices.find_one(invoice_scope)
        assert current["last_delivery"]["request_id"] == request_id
        assert current[invoice_documents.REFERENCE] == ref
        assert await store.invoice_notice_attempts.find_one(second_scope) is None
        observed["reservation"] = attempt["_id"]
        observed["reserved_response"] = attempt.get("issued_response")
        return await notify.original_notifier(store, invoice, actor=actor, new_id=new_id, request_id=request_id)

    update_one = AsyncIOMotorCollection.update_one

    async def interrupt_completion(collection, query, update, *args, **kwargs):
        fields = update.get("$set", {})
        if (collection.name == "invoice_send_attempts" and query.get("_id") == observed.get("reservation")
                and fields.get("status") == "complete"):
            observed["completion"] = fields["response"]["delivery"]
            raise RuntimeError("Synthetic interruption after local channels completed")
        return await update_one(collection, query, update, *args, **kwargs)

    notify.side_effect = observe_reservation
    with monkeypatch.context() as interrupted:
        interrupted.setattr(AsyncIOMotorCollection, "update_one", interrupt_completion)
        interrupted.setattr(client._transport, "raise_server_exceptions", False)
        if bell_outcome == "unknown":
            interrupted.setattr(in_app_notices, "insert_one", AsyncMock(side_effect=RuntimeError("Synthetic unwritten bell")))
        assert client.post(url, headers=issuer, json=second_command).status_code == 500
    reservation = db.invoice_send_attempts.find_one(second_scope)
    assert reservation["_id"] == observed["reservation"] and reservation["status"] != "complete"
    notice = db.invoice_notice_attempts.find_one(second_scope)
    assert (notice["_id"], notice["actor_id"], notice["status"]) == (reservation["_id"], "issuer", "complete")
    assert notice["original_delivery"] == observed["completion"]
    bells = list(db.notifications.find({"invoice_notice_attempt": notice["_id"]}))
    assert notice["original_delivery"]["in_app"]["status"] == bell_outcome
    if bell_outcome == "created":
        [bell] = bells
        assert (bell["barn_id"], bell["event_id"], bell["user_id"]) == (BARN, invoice_id, "payer")
        assert notice["original_delivery"]["in_app"]["notification_id"] == bell["id"]
    else:
        assert bells == []

    notify.side_effect = notify.original_notifier
    check = {"receipt_only": "true"}
    recovered = ok(client.post(url, headers=issuer, json=second_command, params=check))
    assert ok(client.post(url, headers=issuer, json=second_command)) == recovered
    assert (recovered["id"], recovered["tax_details"], recovered["total"], recovered[invoice_documents.REFERENCE]) == (
        invoice_id, tax_display(), 106.25, ref,
    )
    reserved = observed["reserved_response"]
    assert reserved and {key: reserved[key] for key in ("id", "tax_details", "total", invoice_documents.REFERENCE)} == {
        key: recovered[key] for key in ("id", "tax_details", "total", invoice_documents.REFERENCE)
    }
    for key in ("delivery", "last_delivery"):
        assert (reserved.get(key) or {}).get("request_id") in {None, second_command["request_id"]}
    assert recovered["delivery"] == notice["original_delivery"]
    assert recovered["delivery"]["request_id"] == second_command["request_id"]
    assert db.invoice_notice_attempts.find_one(second_scope) == notice
    assert list(db.notifications.find({"invoice_notice_attempt": notice["_id"]})) == bells
    assert db.invoice_send_attempts.count_documents(send_scope) == notify.await_count == 2

    later_command = {"request_id": "tc-resend-recovery-later"}
    later = ok(client.post(url, headers=issuer, json=later_command))
    assert later["delivery"]["request_id"] == later_command["request_id"]
    assert ok(client.post(url, headers=issuer, json=first_command, params=check)) == original
    assert ok(client.post(url, headers=issuer, json=second_command, params=check)) == recovered
    assert db.invoice_send_attempts.find_one(first_scope) == first_attempt
    assert db.invoices.find_one(invoice_scope)["last_delivery"]["request_id"] == later_command["request_id"]
    assert list(db[invoice_documents.COLLECTION].find()) == [frozen]
    assert db.invoice_send_attempts.count_documents(send_scope) == notify.await_count == 3
    mail.assert_not_awaited()


def test_repaired_only_governed_fresh_resend_requires_current_facility_issuer(billing, monkeypatch):
    """Repaired-source only. The caller, invoice and prior receipts are ordinary synthetic records."""
    from fastapi import HTTPException
    from core import facility_invoice_tax

    client, db, headers, notify = billing
    issuer = headers["active"]
    source(db)
    url, original = round4_send(client, issuer, request_id="tc-resend-authority-draft")
    notify.side_effect = [{"emails": 0, "inbox": False} for _ in range(2)]
    issued = ok(client.post(url, headers=issuer, json=original))
    prior = {"request_id": "tc-valid-deliberate-resend"}
    resent = ok(client.post(url, headers=issuer, json=prior))
    assert resent["delivery"]["request_id"] == prior["request_id"]
    assert resent["tax_details"] == issued["tax_details"]
    assert resent[invoice_documents.REFERENCE] == issued[invoice_documents.REFERENCE]
    assert notify.await_count == 2
    before = round4_notice_snapshot(db)
    notify.reset_mock()

    refused = AsyncMock(side_effect=HTTPException(403, "Current adult facility issuer authority required"))
    monkeypatch.setattr(facility_invoice_tax, "issuer", refused)
    assert ok(client.post(url, headers=issuer, json=prior, params={"receipt_only": "true"})) == resent
    refused.assert_not_awaited()
    different_issuer = client.post(url, headers=headers["owner"], json=prior, params={"receipt_only": "true"})
    assert different_issuer.status_code == 409
    assert "delivery" not in different_issuer.json()
    changed = client.post(url, headers=issuer, json={**prior, "due_date": "2026-11-03"})
    assert changed.status_code == 409
    refused.assert_not_awaited()
    fresh = client.post(url, headers=issuer, json={"request_id": "tc-resend-fresh-authority"})
    assert fresh.status_code == 403 and fresh.json()["detail"] == "Current adult facility issuer authority required"
    refused.assert_awaited_once()
    actor = refused.await_args.args[1]
    assert (actor["id"], actor["role"], actor["barn_id"]) == ("issuer", "barn_manager", BARN)
    notify.assert_not_awaited()
    assert round4_notice_snapshot(db) == before


def test_round4_paid_invoice_original_receipt_with_unknown_delivery(billing, monkeypatch):
    """Post-source protocol control. Receipt-only checks leave the invoice untouched."""
    client, db, headers, notify = billing
    issuer = headers["active"]
    source(db)
    url, command = round4_send(client, issuer, request_id="tc-paid-receipt")
    notify.side_effect = RuntimeError("Synthetic lost response before notification")
    with monkeypatch.context() as isolated:
        isolated.setattr(client._transport, "raise_server_exceptions", False)
        assert client.post(url, headers=issuer, json=command).status_code == 500
    invoice_id = url.split("/")[-2]
    scope = {"id": invoice_id, "barn_id": BARN}
    issued = db.invoices.find_one(scope)
    assert issued["status"] == "open"
    # A stale paid screen could reach an open invoice. Use a missing command
    # without a tax-review version so an ordinary Send would be eligible to resend.
    open_state = round4_notice_snapshot(db)
    missing = client.post(url, headers=issuer, params={"receipt_only": "true"},
                          json={"request_id": "tc-missing-paid-receipt"})
    assert missing.status_code == 409
    assert missing.json()["detail"] == "The original Send receipt is unavailable for this invoice."
    assert round4_notice_snapshot(db) == open_state
    notify.assert_awaited_once()

    # Represent a payment recorded independently after issuance. No payment
    # action is part of the receipt request under test.
    db.invoices.update_one(scope, {"$set": {"status": "paid", "paid_via": "cash", "paid_at": issued["sent_at"]}})
    before = round4_notice_snapshot(db)
    receipt = ok(client.post(url, headers=issuer, params={"receipt_only": "true"}, json=command))
    [attempt] = before["invoice_send_attempts"]
    assert attempt["request_id"] == command["request_id"]
    assert receipt == attempt["issued_response"]
    assert (receipt["id"], receipt["tax_details"], receipt[invoice_documents.REFERENCE]) == (
        invoice_id, tax_display(), issued[invoice_documents.REFERENCE],
    )
    assert receipt["delivery_state"] in {"notification_unknown", "notification_pending"}
    assert not (receipt.get("delivery") or {}).get("inbox")
    assert not before["notifications"]
    assert round4_notice_snapshot(db) == before
    notify.assert_awaited_once()


def test_round5_missing_receipt_check_allows_deliberate_original_send(billing):
    """Ordinary control. A missing lookup leaves the reviewed draft eligible for Send."""
    client, db, headers, notify = billing
    issuer = headers["active"]
    source(db)
    url, command = round4_send(client, issuer, request_id="tc-deliberate-retry-draft")
    check = {"headers": issuer, "params": {"receipt_only": "true"}, "json": command}
    before = round4_notice_snapshot(db)
    missing = client.post(url, **check)
    assert missing.status_code == 409
    assert missing.json()["detail"] == "The original Send receipt is unavailable for this invoice."
    assert round4_notice_snapshot(db) == before
    notify.assert_not_awaited()

    issued = ok(client.post(url, headers=issuer, json=command))
    assert (issued["status"], issued["tax_details"]) == ("open", tax_display())
    after = round4_notice_snapshot(db)
    [attempt] = after["invoice_send_attempts"]
    assert attempt["request_id"] == command["request_id"]
    assert ok(client.post(url, **check)) == issued
    assert ok(client.post(url, headers=issuer, json=command)) == issued
    assert round4_notice_snapshot(db) == after
    notify.assert_awaited_once()


@pytest.mark.parametrize("case", ["availability", "post-fix-only-cap-and-linked-owner"])
def test_round5_owner_portal_retains_eligible_issued_invoice_beyond_first_candidates(billing, case):
    """Only positive availability runs before repair. Explicit exclusions run post-fix."""
    client, db, headers, notify = billing
    issuer = headers["active"]
    source(db)
    assignment = accepted_responsibility(client, headers)
    url, command = assigned_issue(client, issuer, assignment, "send")
    issued = ok(client.post(url, headers=issuer, json=command))
    assert (issued["status"], issued["tax_details"]) == ("open", tax_display())
    due = date.fromisoformat(issued["due_date"])
    # Same payer and scope, with distinct due dates that sort ahead of the issued bill.
    db.invoices.insert_many([
        {"id": f"tc-overflow-draft-{i}", "barn_id": BARN, "owner_id": "payer", "status": "draft",
         "payer_assignment_id": assignment["id"], "payer_assignment_version": assignment["version"],
         "billing_agreement_id": assignment["source_reference"], "horse_id": assignment["horse_id"],
         "issue_date": ISSUE, "due_date": (due + timedelta(days=i + 1)).isoformat(), "total": 100}
        for i in range(105)
    ])
    if case == "post-fix-only-cap-and-linked-owner":
        historical = ok(client.post(RESPONSIBILITIES, headers=issuer, json={
            "request_id": "tc-overflow-historical-responsibility", "payer_user_id": "payer",
            "horse_id": assignment["horse_id"], "source_reference": "tc-overflow-historical-boarding",
            "source_version": "v1", "reviewed_terms": "Fictional historical TC Barn boarding terms.",
            "effective_from": "2020-01-01", "issuer_review_confirmed": True,
        }))
        historical = ok(client.post(f"{RESPONSIBILITIES}/{historical['id']}/accept", headers=headers["payer"],
                                    json={"version": historical["version"], "accept_responsibility": True}))
        assert historical["id"] != assignment["id"]
        assert (historical["status"], historical["accepted_version"]) == ("active", historical["version"])
        # Bulk seed historical issued rows from the accepted version before ending it.
        # All sort ahead of the eligible rows even when the database filters out drafts.
        db.invoices.insert_many([
            {"id": f"tc-overflow-revoked-issued-{i}", "barn_id": BARN, "owner_id": "payer", "status": "open",
             "payer_assignment_id": historical["id"], "payer_assignment_version": historical["version"],
             "billing_agreement_id": historical["source_reference"], "horse_id": historical["horse_id"],
             "issue_date": ISSUE, "due_date": (due + timedelta(days=100 + i)).isoformat(), "total": 100}
            for i in range(101)
        ])
        revoke_responsibility(client, issuer, historical)
        ended = db.billing_responsibilities.find_one({"id": historical["id"], "barn_id": BARN})
        assert (ended["status"], ended["version"], ended["accepted_version"]) == (
            "revoked", historical["version"] + 1, historical["version"],
        )
        db.owners.insert_one({"id": "tc-overflow-linked-owner", "user_id": "payer", "barn_id": BARN})
        legacy = {"barn_id": BARN, "status": "open", "issue_date": ISSUE, "total": 30}
        db.invoices.insert_many([
            {**legacy, "id": f"tc-overflow-eligible-{i}", "owner_id": "payer",
             "due_date": (due + timedelta(days=i + 1)).isoformat()} for i in range(98)
        ] + [
            {**legacy, "id": "tc-overflow-linked", "owner_id": "tc-overflow-linked-owner",
             "due_date": (due - timedelta(days=1)).isoformat()},
            {**legacy, "id": "tc-overflow-below-cap", "owner_id": "payer",
             "due_date": (due - timedelta(days=2)).isoformat()},
        ])

    before = round4_notice_snapshot(db)
    invoices = ok(client.get("/api/owner-portal/billing", headers=headers["payer"]))["invoices"]
    assert round4_notice_snapshot(db) == before
    notify.assert_awaited_once()
    assert issued["id"] in {row["id"] for row in invoices}, "The payer's own issued invoice falls below the candidate page"
    current = next(row for row in invoices if row["id"] == issued["id"])
    assert current["tax_details"] == tax_display()
    if case == "post-fix-only-cap-and-linked-owner":
        assert [row["id"] for row in invoices] == [
            *(f"tc-overflow-eligible-{i}" for i in reversed(range(98))), issued["id"], "tc-overflow-linked",
        ]


def test_invoice_list_overlapping_second_send_keeps_captured_payer_notice(billing, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorCursor
    from core import invoice_notices
    from routes import billing as routes

    client, db, headers, notify = billing
    issuer = headers["active"]
    source(db)
    url, first = round4_send(client, issuer, request_id="tc-list-overlap-draft")
    second = {"request_id": "tc-list-overlap-second"}
    notify.side_effect = notify.original_notifier
    transport = AsyncMock(side_effect=[
        {"status": "provider_accepted", "id": "tc-list-overlap-mail-a"},
        {"status": "dev_logged"},
    ])
    monkeypatch.setattr(routes, "mailer_send", transport)
    first_receipt = ok(client.post(url, headers=issuer, json=first))
    invoice_id = first_receipt["id"]
    assert first_receipt["delivery"]["request_id"] == first["request_id"]
    assert first_receipt["delivery"]["email"]["status"] == "provider_accepted"

    captured, resume = Event(), Event()
    original_to_list = AsyncIOMotorCursor.to_list

    async def pause_after_page_read(cursor, length=None):
        rows = await original_to_list(cursor, length=length)
        if cursor.collection.name == "invoices" and length == 500 and not captured.is_set():
            [invoice] = rows
            assert (invoice["id"], invoice["owner_id"], invoice["last_delivery"]["request_id"]) == (
                invoice_id, "payer", first["request_id"])
            captured.set()
            assert await asyncio.to_thread(resume.wait, 30), "List was never released after Send B"
        return rows

    with monkeypatch.context() as gate, ThreadPoolExecutor(max_workers=1) as worker:
        gate.setattr(AsyncIOMotorCursor, "to_list", pause_after_page_read)
        in_flight = worker.submit(client.get, INVOICES, headers=issuer)
        try:
            assert captured.wait(30), "List never captured the invoice after Send A"
            second_receipt = ok(client.post(url, headers=issuer, json=second))
            assert second_receipt["delivery"]["request_id"] == second["request_id"]
            assert second_receipt["delivery"]["email"]["status"] == "disabled"
            current = db.invoices.find_one({"id": invoice_id, "barn_id": BARN})
            assert current["last_delivery"]["request_id"] == second["request_id"]
        finally:
            resume.set()
        [earlier_row] = ok(in_flight.result(timeout=30))

    [fresh_row] = ok(client.get(INVOICES, headers=issuer))
    for row, request_id, email, evidence in (
        (earlier_row, first["request_id"], "provider_accepted", "awaiting_receipt"),
        (fresh_row, second["request_id"], "disabled", "not_sent"),
    ):
        assert (row["id"], row["barn_id"], row["owner_id"]) == (invoice_id, BARN, "payer")
        delivery = row["last_delivery"]
        assert (delivery["request_id"], delivery["email"]["status"]) == (request_id, email)
        [outcome] = delivery["email"]["outcomes"]
        assert (outcome["user_id"], outcome["status"]) == ("payer", email)
        assert (row["email_delivery"]["request_id"], row["email_delivery"]["status"]) == (request_id, evidence)
        attempt_id = invoice_notices.key(BARN, invoice_id, request_id)
        bell_id = "invoice-notice:" + attempt_id
        assert delivery["in_app"] == {"status": "created", "notification_id": bell_id}
        bell = db.notifications.find_one({"id": bell_id})
        assert (bell["user_id"], bell["barn_id"], bell["event_id"], bell["invoice_notice_attempt"]) == (
            "payer", BARN, invoice_id, attempt_id)
    assert notify.await_count == transport.await_count == 2


@pytest.mark.parametrize("page_size", [4, 12])
def test_invoice_list_batches_initial_exact_notice_reads(billing, monkeypatch, page_size):
    from core import invoice_notices
    from routes import billing as routes

    client, db, headers, _ = billing
    monkeypatch.setattr(routes, "mailer_send", AsyncMock(return_value={
        "status": "provider_accepted", "id": "tc-list-batch-email",
    }))
    _, command, _, sent, notice = ordinary_send_with_unwritten_bell(
        billing, monkeypatch, "list-batch", deliveries=({"user_id": "payer", "address": "payer@example.invalid"},),
    )
    invoice_scope = {"id": sent["id"], "barn_id": BARN}
    assert db.invoices.update_one(invoice_scope, {"$set": {
        "last_delivery": invoice_notices.pending(command["request_id"], sent["sent_at"]),
    }, "$unset": {"email_delivery": ""}}).matched_count == 1

    # A Send can reserve its request on the invoice before starting a notice.
    # These current timestamps keep the missing notices off the historical path.
    due = date.fromisoformat(sent["due_date"])
    misses = [
        {"id": f"tc-list-batch-{i}", "barn_id": BARN, "owner_id": "payer", "status": "open",
         "issue_date": sent["issue_date"], "due_date": (due + timedelta(days=i)).isoformat(),
         "total": sent["total"], "sent_at": sent["sent_at"],
         "last_delivery": invoice_notices.pending(f"tc-list-request-{i}", sent["sent_at"])}
        for i in range(1, page_size)
    ]
    db.invoices.insert_many(misses)
    expected_ids = {notice["_id"]} | {
        invoice_notices.key(BARN, row["id"], row["last_delivery"]["request_id"]) for row in misses
    }
    assert db.invoice_notice_attempts.count_documents({"_id": {"$in": list(expected_ids)}}) == 1

    bulk, point = [], []
    real_find = AsyncIOMotorCollection.find
    real_find_one = AsyncIOMotorCollection.find_one

    def record_find(collection, *args, **kwargs):
        if collection.name == "invoice_notice_attempts":
            bulk.append(args[0] if args else kwargs["filter"])
        return real_find(collection, *args, **kwargs)

    async def record_find_one(collection, *args, **kwargs):
        if collection.name == "invoice_notice_attempts":
            point.append(args[0] if args else kwargs["filter"])
        return await real_find_one(collection, *args, **kwargs)

    with monkeypatch.context() as lookup:
        lookup.setattr(AsyncIOMotorCollection, "find", record_find)
        lookup.setattr(AsyncIOMotorCollection, "find_one", record_find_one)
        invoices = ok(client.get(INVOICES, headers=headers["active"]))

    assert [(row["id"], row["due_date"]) for row in invoices] == [
        *((row["id"], row["due_date"]) for row in reversed(misses)),
        (sent["id"], sent["due_date"]),
    ]
    for row, expected in zip(invoices[:-1], reversed(misses)):
        assert row["last_delivery"] == expected["last_delivery"]
        assert row["delivery_state"] == "notification_pending"
        assert not row.get("email_delivery")
    observed = invoices[-1]
    assert observed["last_delivery"]["email"]["status"] == "provider_accepted"
    assert observed["email_delivery"]["request_id"] == command["request_id"]
    assert observed["email_delivery"]["status"] == "awaiting_receipt"

    # Only the initial notice collection is recorded. Bell, dispatch, and
    # historical Send evidence use separate reads and have their own tests.
    assert not point, f"Expected no single-notice reads, observed {len(point)} for {page_size} invoices"
    assert len(bulk) == 1, f"Expected one bulk notice read for a single barn/payer group, observed {len(bulk)}"

    def exact_ids(query):
        if "_id" in query:
            value = query["_id"]
            return set(value["$in"]) if isinstance(value, dict) else {value}
        if "$or" in query:
            return set().union(*(exact_ids(branch) for branch in query["$or"]))
        pytest.fail("Initial notice read must select exact notice IDs")

    assert exact_ids(bulk[0]) == expected_ids
