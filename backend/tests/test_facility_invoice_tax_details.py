"""FC-9 through the assembled facility Billing routes with fictional tax sources."""
import hashlib
import json
from unittest.mock import AsyncMock

import pytest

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


@pytest.fixture
def billing(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    monkeypatch.setenv("FINANCE_FEATURES", FLAG)
    notify = AsyncMock(return_value={"emails": 0, "inbox": False})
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
        TAX_VERSIONS, "notifications", "invoice_email_deliveries", "barn_invoice_billing_events", "payment_transactions",
    )}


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


@pytest.mark.parametrize("treatment", ["zero", "exempt"])
def test_facility_tax_distinguishes_configured_zero_and_scoped_exemption(billing, treatment):
    client, db, headers, _ = billing
    evidence = {"exemption_evidence": exemption_evidence(),
                "exemption_label": "Documented fictional exemption"} if treatment == "exempt" else {}
    source(db, treatment=treatment, rate_basis_points=0, **evidence)
    issuer = headers["owner"]
    draft = ok(client.post(INVOICES, headers=issuer, json=payload()))
    expected = tax_display(treatment, 0, 0)
    if treatment == "exempt":
        expected["exemption_label"] = evidence["exemption_label"]
    review = ok(draft_review(client, issuer, draft))
    assert review["tax_details"] == expected
    basis = ok(client.get("/api/billing/aging-basis", headers=issuer))["basis_version"]
    issued = ok(client.post(f"{INVOICES}/{draft['id']}/send", headers=issuer,
                            json={"request_id": "tc-zero-or-exempt", "aging_basis_version": basis,
                                  "tax_review_version": review["tax_review_version"]}))
    assert issued["tax_details"] == expected
    [bill] = ok(client.get("/api/billing/my-invoices", headers=headers["payer"]))
    assert bill["tax_details"] == expected
    assert all(private not in str(bill) for private in ("private-tc-evidence", "a" * 64))
    text = pdf_text(client.get(f"{INVOICES}/{draft['id']}/document", headers=headers["payer"]))
    assert "100.00" in text and "Tax details were not recorded" not in text
    assert "private-tc-evidence" not in text


@pytest.mark.parametrize("reason", ["missing", "expired", "ambiguous", "unproved-exemption", "wrong-exemption-subject"])
def test_unresolved_facility_tax_holds_ordinary_first_send(billing, reason):
    client, db, headers, notify = billing
    if reason == "expired":
        source(db, effective_through="2026-10-16")
    elif reason == "ambiguous":
        source(db)
        source(db, id="tc-competing-v1", rate_basis_points=800)
    elif reason == "unproved-exemption":
        source(db, treatment="exempt", rate_basis_points=0, exemption_label="Unverified fixture")
    elif reason == "wrong-exemption-subject":
        source(db, treatment="exempt", rate_basis_points=0, exemption_label="Another subject",
               exemption_evidence=exemption_evidence(horse_id="different-horse"))
    issuer = headers["owner"]
    draft = ok(client.post(INVOICES, headers=issuer, json=payload()))
    basis = ok(client.get("/api/billing/aging-basis", headers=issuer))["basis_version"]
    before = effects(db)
    refused = client.post(f"{INVOICES}/{draft['id']}/send", headers=issuer,
                          json={"request_id": "tc-missing-source", "aging_basis_version": basis})
    assert refused.status_code == 409, refused.text
    assert effects(db) == before
    assert draft_review(client, issuer, draft).status_code == 409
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


TAX_SOURCE = "/api/billing/facility-tax-source"


def publication(**changes):
    details = tax_display()
    return {**{key: details[key] for key in ("jurisdiction_code", "jurisdiction_label", "category_code",
                "category_label", "treatment", "rate_basis_points", "currency")},
            "effective_from": "2026-01-01", "effective_through": "2027-12-31",
            "request_id": "tc-tax-publish-v1", "expected_version": None, **changes}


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
