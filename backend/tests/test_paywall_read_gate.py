"""Payment before access, for the routers mounted without the facility gate (lead, 12 Nov 2026; founder, 10 Nov 2026:
"we need to collect payment info before access is granted"). A self-serve horse owner on a paid owner plan who has not
paid gets 402 payment_required on their horses, dashboard, pulse, horse moves, owner intake, timeline and the owner's
provider and trainer bills and packages. Auth, billing and subscriptions, account export, barn search and join
requests stay open. Nobody else changes: a paid-once owner in dunning, invited owners, limited trials, barn staff,
trainers and providers read as before, anonymous webhooks are untouched, and PAYWALL_GATE_DISABLED=1 opens everything.
Sharing a horse stays open through its editor, and an account the route itself refuses keeps the route's answer.
Every "not refused" case asserts the status the route answers, so a 500 cannot pass. The real app over a real MongoDB;
synthetic people only.
"""
from __future__ import annotations

import uuid
from uuid import uuid4

import pytest

from _signup_fixtures import signup_fields
from core import paywall_gate as gate
from core.auth import PENDING_REFUSAL, create_token, hash_pwd
from core.billing_workspace import personal_workspace_id
from test_input_recovery import encrypted

# The status each gated call answers once the gate lets a horse owner through (measured on this branch): an owner has
# no task list of their own (403), the probe ids do not exist (404), and an empty purchase body is invalid (422).
OWNER = {
    "/api/horses": 200,
    "/api/horses/h_probe": 404,
    "/api/horses/h_probe/timeline": 404,
    "/api/dashboard/summary": 200,
    "/api/pulse/today": 200,
    "/api/horse-moves": 200,
    "/api/owner-intake/profile": 200,
    "/api/provider-invoices": 200,
    "/api/trainer-packages": 200,
    "/api/trainer-package-purchases": 200,
    "/api/tasks": 403,
}
GATED = list(OWNER)
# Buying a trainer package is something new, so it stays gated (founder 21h, 14 Nov 2026: "let them pay" is for bills
# already sent; see BILL_PAYMENT below).
WRITES = {
    "/api/trainer-packages/tp_probe/purchase": 422,
}
# Founder 21h ("let them pay"; scope, lead 15 Nov 2026): every call My bills makes to list, show, accept and pay a bill
# already issued (a barn's, a provider's, a trainer's) stays open to an owner who has not paid EquineSync. The probe ids
# do not exist and this owner has no bills or confirmed billing age, so each route answers it itself (measured on this
# branch). core.tenancy.BILL_PAYMENT_ROUTES must list exactly these.
BILL_PAYMENT = [
    ("get", "/api/billing/capabilities", None, 200),
    ("get", "/api/billing/age-eligibility", None, 200),
    ("post", "/api/billing/age-confirmation", {}, 422),
    ("get", "/api/billing/age-confirmation/receipts/req_probe", None, 404),
    ("get", "/api/billing/my-responsibilities", None, 409),
    ("get", "/api/billing/my-history", None, 403),
    ("get", "/api/billing/my-package-purchases", None, 200),
    ("get", "/api/billing/my-invoices", None, 200),
    ("post", "/api/invoices/inv_probe/viewed", {}, 404),
    ("get", "/api/invoices/inv_probe/fee-preview", None, 404),
    ("post", "/api/invoices/inv_probe/checkout", {"payment_rail": "card"}, 404),
    ("get", "/api/invoices/inv_probe/document", None, 403),
    ("get", "/api/invoices/inv_probe/attachments/att_probe", None, 404),
    ("get", "/api/billing/my-provider-invoices", None, 200),
    ("get", "/api/provider-invoices/payment-options", None, 200),
    ("get", "/api/provider-invoices/pi_probe/pricing", None, 404),
    ("get", "/api/provider-invoices/pi_probe/branding", None, 404),
    ("post", "/api/provider-invoices/pi_probe/checkout", {"payment_rail": "card"}, 404),
    ("get", "/api/billing/trainer-invoices", None, 409),
    ("get", "/api/billing/trainer-invoices/ti_probe/payment-preview", None, 404),
    ("post", "/api/billing/trainer-invoices/ti_probe/checkout", {}, 404),
    # The payer's own barn credit, and their answer to a request to move it (FF-34-R004; decided 24 Dec 2026). Credit
    # stays with the barn it was paid to, so an owner who hasn't paid EquineSync still sees it and answers for it. The
    # switch is off here, so each answers 404 itself (test_an_unpaid_owner_reads_their_barn_credit_and_answers_a_transfer
    # has it on).
    ("get", "/api/billing/my-barn-credit", None, 404),
    ("get", "/api/billing/barn-credit-transfers", None, 404),
    ("post", "/api/billing/barn-credit-transfers/bct_probe/decline", {"confirmed": True}, 404),
]
# Not bills already issued: buying something new, changing or disputing a bill, and the product reads.
STILL_GATED = [
    ("post", "/api/trainer-packages/tp_probe/purchase", {}),
    ("post", "/api/billing/trainer-invoices", {}),
    ("post", "/api/billing/responsibilities/pa_probe/revoke", {}),
    ("post", "/api/billing/responsibilities/pa_probe/accept", {}),   # takes on future bills; pays none (lead, 15 Nov)
    ("get", "/api/billing/my-invoices/inv_probe/disputes", None),
    ("get", "/api/provider-invoices", None),
    ("get", "/api/horses", None),
    # The billing person's view of an invoice's barn credit is the barn's, not the payer's (24 Dec 2026).
    ("get", "/api/invoices/inv_probe/barn-credit", None),
]
OWNER_ALL = {**OWNER, **WRITES}
STAFF = {
    "barn_manager": {**OWNER_ALL, "/api/horses/h_probe/timeline": 200, "/api/owner-intake/profile": 403, "/api/tasks": 200},
    "trainer": {**OWNER_ALL, "/api/horses/h_probe/timeline": 200, "/api/owner-intake/profile": 403, "/api/tasks": 200},
    "service_provider": {**OWNER_ALL, "/api/owner-intake/profile": 403},
}
# Sharing a horse stays open, so an owner can always revoke access they gave (review, 12 Nov 2026). The probe horse
# does not exist, so the routes answer it themselves.
SHARING = [
    ("get", "/api/horses/member-sharing", None, 200),
    ("get", "/api/horses/h_probe/member-sharing", None, 404),
    ("put", "/api/horses/h_probe/member-sharing", {"groups": {}}, 404),
    ("get", "/api/editor-sources/care_editor_access_sharing?subject_id=h_probe", None, 404),
    ("post", "/api/editor-commands/care_editor_access_sharing/save", {}, 422),
    ("get", "/api/editor-commands/care_editor_access_sharing/save/req_probe", None, 404),
    ("post", "/api/editor-commands/care_editor_access_sharing/save/withdraw", {}, 422),
]
OPEN = [
    "/api/auth/me",
    "/api/billing/plans",
    "/api/account/export",
    "/api/account/context",
    "/api/barn-access",
]
FACILITY = {"/api/horses": 200, "/api/dashboard/summary": 200, "/api/pulse/today": 200, "/api/tasks": 403}
WEBHOOK_STATUS = 200   # no webhook secret in tests: the handlers acknowledge and do nothing
SHARING_ADAPTER = "care_editor_access_sharing"
SOURCE_VERSION = "everyday-editor:v1"   # useRegisteredEditor's default, which the sharing card uses


def _call(client, path, headers):
    if path in WRITES:
        return client.post(path, headers=headers, json={})
    return client.get(path, headers=headers)


def _statuses(client, headers, paths=OWNER_ALL):
    return {path: _call(client, path, headers).status_code for path in paths}


def _signup(client, *, tier="individual_owner", **extra):
    body = {"email": f"rg_{uuid.uuid4().hex[:10]}@example.com", "password": "securepass1", "full_name": "Pat Payer",
            "role": "horse_owner", **signup_fields("horse_owner"), **extra}
    if tier is not None:
        body["tier"] = tier
    r = client.post("/api/auth/signup", json=body)
    assert r.status_code == 200, r.text
    b = r.json()
    return b["user"], {"Authorization": f"Bearer {b['token']}"}


def _staff(db, role):
    barn_id = f"barn_{uuid.uuid4().hex[:8]}"
    db.barns.insert_one({"id": barn_id, "name": "Synthetic Barn", "status": "active"})
    uid = f"{role}_{uuid.uuid4().hex[:8]}"
    db.users.insert_one({"id": uid, "email": f"{uid}@example.com", "full_name": f"Synthetic {role}", "role": role,
                         "barn_id": barn_id, "password_hash": hash_pwd("securepass1"), "email_verified": True})
    return {"Authorization": f"Bearer {create_token(uid, role, barn_id)}"}


@pytest.fixture
def gate_on(monkeypatch):
    monkeypatch.delenv(gate.DISABLE_ENV, raising=False)


def _pay(db, user, status="trialing"):
    workspace = personal_workspace_id(user)
    sid = f"sub_{uuid.uuid4().hex[:8]}"
    db.subscriptions.insert_one({"id": sid, "barn_id": workspace, "status": status,
                                 "plan_tier_code": "individual_owner", "stripe_subscription_id": f"sub_stripe_{sid}"})
    db.barns.update_one({"id": workspace}, {"$set": {"id": workspace, "subscription_id": sid}}, upsert=True)


def test_an_owner_who_has_not_paid_is_refused_their_product_reads(client, isolated_app_database, gate_on):
    _, headers = _signup(client)
    for path in OWNER_ALL:
        r = _call(client, path, headers)
        assert r.status_code == 402, (path, r.status_code, r.text)
        assert r.json()["detail"]["code"] == "payment_required", path


def test_auth_billing_export_and_barn_search_stay_open(client, isolated_app_database, gate_on):
    _, headers = _signup(client)
    for path in OPEN:
        assert client.get(path, headers=headers).status_code == 200, path
    assert client.get("/api/subscriptions/me", headers=headers).status_code == 200


def test_a_paid_once_owner_in_dunning_still_reads(client, isolated_app_database, gate_on):
    """The dunning carve-out: a workspace once charged keeps its data after its plan lapses."""
    db = isolated_app_database
    user, headers = _signup(client)
    workspace = personal_workspace_id(user)
    sid = f"sub_{uuid.uuid4().hex[:8]}"
    db.subscriptions.insert_one({"id": sid, "barn_id": workspace, "status": "canceled",
                                 "plan_tier_code": "individual_owner", "stripe_subscription_id": f"sub_stripe_{sid}"})
    db.barns.update_one({"id": workspace}, {"$set": {"id": workspace, "subscription_id": None,
                                                     "last_inactive_subscription_id": sid}}, upsert=True)
    invoice = f"in_{uuid.uuid4().hex[:6]}"
    db.payments.insert_one({"id": invoice, "stripe_payment_intent_id": f"pi_{invoice}", "barn_id": workspace,
                            "status": "succeeded", "amount_cents": 1500, "subscription_id": "sub_stripe_old",
                            "stripe_invoice_id": invoice})
    assert _statuses(client, headers) == OWNER_ALL


def test_an_owner_with_a_plan_in_force_reads(client, isolated_app_database, gate_on):
    user, headers = _signup(client)
    _pay(isolated_app_database, user)
    assert _statuses(client, headers) == OWNER_ALL


@pytest.mark.parametrize("who", ["limited_trial", "barn_manager", "trainer", "service_provider"])
def test_nobody_else_is_refused(client, isolated_app_database, gate_on, who):
    db = isolated_app_database
    if who == "limited_trial":
        r = client.post("/api/auth/signup", json={
            "email": f"lt_{uuid.uuid4().hex[:10]}@example.com", "password": "securepass1", "full_name": "Lee Looker",
            "phone": "555-0100", "country": "US", "state": "KY", "accept_terms": True, "accept_privacy": True,
            "profile_type": "prospective_horse_owner", "profile": {"ownership_interest": "A schoolmaster"}})
        assert r.status_code == 200, r.text
        headers = {"Authorization": f"Bearer {r.json()['token']}"}
        expected = OWNER_ALL   # a limited trial is a horse owner the gate does not cover
    else:
        headers = _staff(db, who)
        expected = STAFF[who]
    assert _statuses(client, headers) == expected, who


def test_an_owner_on_the_free_plan_is_not_refused(client, isolated_app_database, gate_on):
    """Everything else about the account still makes it a covered self-serve owner; only the plan is free."""
    db = isolated_app_database
    user, headers = _signup(client)
    db.users.update_one({"id": user["id"]}, {"$set": {"subscription_plan_code": "free", "membership_tier": "free"}})
    doc = db.users.find_one({"id": user["id"]}, {"_id": 0})
    assert not gate.applies_to(doc)
    assert gate.applies_to({**doc, "subscription_plan_code": "individual_owner"})   # the plan is the only reason
    assert _statuses(client, headers) == OWNER_ALL


def test_an_invited_owner_is_not_refused(client, isolated_app_database, gate_on):
    """An owner a barn invites is not a self-serve sign-up, whatever plan the record names."""
    db = isolated_app_database
    user, headers = _signup(client)
    db.users.update_one({"id": user["id"]}, {"$set": {"signup_source": "invite"}})
    doc = db.users.find_one({"id": user["id"]}, {"_id": 0})
    assert not gate.applies_to(doc)
    assert gate.applies_to({**doc, "signup_source": "marketplace"})   # the source is the only reason
    assert _statuses(client, headers) == OWNER_ALL


def test_the_off_switch_opens_everything(client, isolated_app_database, monkeypatch):
    _, headers = _signup(client)
    monkeypatch.setenv(gate.DISABLE_ENV, "1")
    assert _statuses(client, headers) == OWNER_ALL


@pytest.mark.parametrize("path", ["/api/webhook/stripe-provider-payments", "/api/webhook/stripe-trainer-packages"])
def test_anonymous_webhooks_on_the_gated_routers_are_untouched(client, isolated_app_database, gate_on, path):
    r = client.post(path, content=b"{}", headers={"Content-Type": "application/json"})
    assert r.status_code == WEBHOOK_STATUS, r.text


def test_sharing_a_horse_stays_open_so_access_can_always_be_revoked(client, isolated_app_database, gate_on):
    _, headers = _signup(client)
    for method, path, body, status in SHARING:
        r = getattr(client, method)(path, headers=headers, **({"json": body} if body is not None else {}))
        assert r.status_code == status, (method, path, r.status_code, r.text)
    # The same owner is still refused a product read, so the gate is on for this account.
    assert client.get("/api/horses", headers=headers).status_code == 402


def test_an_unpaid_owner_revokes_sharing_through_the_editor(client, isolated_app_database, gate_on):
    """The card's whole path, as useCareEditor makes it: the private draft (open, save, read back, discard, behind the
    facility gate) and the editor's source, command and receipt. The horse's sharing changes."""
    db = isolated_app_database
    user, headers = _signup(client)
    horse_id = f"h_{uuid.uuid4().hex[:8]}"
    db.horses.insert_one({"id": horse_id, "barn_id": personal_workspace_id(user), "owner_id": user["id"],
                          "name": "Synthetic Horse", "status": "active", "member_sharing": {"owner": True}})
    descriptor = {"adapter": SHARING_ADAPTER, "subject_id": horse_id, "record_id": None, "source_version": SOURCE_VERSION}
    opened = client.post("/api/recovery-drafts/open", headers=headers, json=descriptor)
    assert opened.status_code == 200, opened.text
    draft = opened.json()
    form = {"form": {"groups": {"owner": False}}, "baseVersion": "", "pendingCreate": None, "acknowledged": None,
            "submittedAction": None}
    saved = client.put(f"/api/recovery-drafts/{draft['draft_id']}", headers=headers, json=encrypted(draft, form))
    assert saved.status_code == 200, saved.text
    assert client.get(f"/api/recovery-drafts/{draft['draft_id']}", headers=headers).status_code == 200
    source = client.get(f"/api/editor-sources/{SHARING_ADAPTER}", headers=headers, params={"subject_id": horse_id})
    assert source.status_code == 200, source.text
    command = {"request_id": f"req_{uuid.uuid4().hex[:8]}", "base_version": source.json()["source_version"],
               "context": {"subject_id": horse_id, "record_id": None, "source_version": SOURCE_VERSION},
               "data": {"owner": False}}
    done = client.post(f"/api/editor-commands/{SHARING_ADAPTER}/save", headers=headers, json=command)
    assert done.status_code == 200, done.text
    assert done.json()["state"] == "completed"
    receipt = client.get(f"/api/editor-commands/{SHARING_ADAPTER}/save/{command['request_id']}", headers=headers)
    assert receipt.status_code == 200 and receipt.json() == done.json()
    assert db.horses.find_one({"id": horse_id})["member_sharing"]["owner"] is False
    discarded = client.delete(f"/api/recovery-drafts/{draft['draft_id']}", headers=headers,
                              params={"expected_revision": saved.json()["revision"]})
    assert discarded.status_code == 200, discarded.text
    # The same owner is still refused a product read.
    assert client.get("/api/horses", headers=headers).status_code == 402


def _bill_calls(client, headers, calls):
    out = []
    for method, path, body, *_ in calls:
        r = getattr(client, method)(path, headers=headers, **({"json": body} if body is not None else {}))
        out.append((method, path, r.status_code, r.json().get("detail") if r.status_code == 402 else None))
    return out


def test_an_unpaid_owner_can_still_pay_a_bill_already_issued(client, isolated_app_database, gate_on):
    """Founder 21h: money owed to a barn, a provider or a trainer can be paid whatever the owner's own plan. Each call
    reaches its route and gets the route's own answer; anything new, and every product read, is still refused."""
    _, headers = _signup(client)
    for (method, path, status, detail), (_, _, _, expected) in zip(_bill_calls(client, headers, BILL_PAYMENT), BILL_PAYMENT):
        assert (status, detail) == (expected, None), (method, path, status, detail)
    for method, path, status, detail in _bill_calls(client, headers, STILL_GATED):
        assert (status, detail) == PAYMENT, (method, path, status)


def test_each_bill_route_answers_an_unpaid_owner_as_it_answers_a_paying_one(client, isolated_app_database, gate_on):
    """The exemption only lets the call through: the route's answer is the one an owner with a plan in force gets."""
    db = isolated_app_database
    _, unpaid = _signup(client)
    user, paid = _signup(client)
    _pay(db, user, "active")
    assert [c[2] for c in _bill_calls(client, unpaid, BILL_PAYMENT)] == [c[2] for c in _bill_calls(client, paid, BILL_PAYMENT)]


def test_an_unpaid_owner_can_confirm_their_billing_age(client, isolated_app_database, gate_on):
    """Paying an issued bill can need a confirmed billing age first (core/billing_responsibility.require_adult). The
    form saves a private draft before it confirms (components/BillingAgeConfirmation), so that draft's calls go through
    for an unpaid owner too; once age is confirmed, My bills' responsibilities answer as they do for anyone."""
    user, headers = _signup(client)
    eligibility = client.get("/api/billing/age-eligibility", headers=headers)
    assert eligibility.status_code == 200, eligibility.text
    policy = eligibility.json()["policy_id"]
    descriptor = {"adapter": "billing_age_confirmation", "subject_id": user["id"], "record_id": None,
                  "source_version": policy}
    opened = client.post("/api/recovery-drafts/open", headers=headers, json=descriptor)
    assert opened.status_code == 200, opened.text
    draft = opened.json()
    form = {"form": {"birthdate": "1990-04-02", "confirm_accuracy": False, "policy_id": policy}, "pendingConfirmation": None}
    saved = client.put(f"/api/recovery-drafts/{draft['draft_id']}", headers=headers, json=encrypted(draft, form))
    assert saved.status_code == 200, saved.text
    assert client.get(f"/api/recovery-drafts/{draft['draft_id']}", headers=headers).status_code == 200
    assert client.get("/api/billing/my-responsibilities", headers=headers).status_code == 409   # age not yet confirmed
    confirmed = client.post("/api/billing/age-confirmation", headers=headers, json={
        "birthdate": "1990-04-02", "confirm_accuracy": True, "policy_id": policy, "request_id": f"req_{uuid.uuid4().hex[:8]}"})
    assert confirmed.status_code == 200, confirmed.text
    assert client.get("/api/billing/my-responsibilities", headers=headers).status_code == 200
    discarded = client.delete(f"/api/recovery-drafts/{draft['draft_id']}", headers=headers,
                              params={"expected_revision": saved.json()["revision"]})
    assert discarded.status_code == 200, discarded.text
    # Still refused: another editor's draft, someone else's age draft, and the product.
    other = {**descriptor, "adapter": "care_editor_access_ledger", "subject_id": "h_probe"}
    assert client.post("/api/recovery-drafts/open", headers=headers, json=other).status_code == 402
    from core.input_recovery import COLLECTION
    someone_elses = str(uuid4())
    isolated_app_database[COLLECTION].insert_one({"draft_id": someone_elses, "user_id": "someone_else",
                                                  "adapter": "billing_age_confirmation"})
    assert client.get(f"/api/recovery-drafts/{someone_elses}", headers=headers).status_code == 402
    assert client.get("/api/horses", headers=headers).status_code == 402


class _StripeSessions:
    def __init__(self, calls):
        self.calls = calls

    def create(self, params, options=None):
        self.calls.append(params)
        return {"id": "cs_test_rg_1", "url": "https://checkout.stripe.com/c/test_rg"}


class _Stripe:
    def __init__(self, calls):
        self.v1 = self
        self.checkout = type("Checkout", (), {"sessions": _StripeSessions(calls)})()


def test_an_unpaid_owner_pays_a_vet_bill_through_stripe(client, isolated_app_database, gate_on, monkeypatch):
    """The founder's case: a vet's open bill, issued to an owner who has not paid EquineSync. Pricing shows it and
    checkout opens a Stripe session for it (Stripe stubbed), while the owner's product reads stay refused."""
    db = isolated_app_database
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_read_gate")
    calls = []
    monkeypatch.setattr("routes.service_provider_payments.stripe_client", lambda api_key=None: _Stripe(calls))
    user, headers = _signup(client)
    vet = f"vet_{uuid.uuid4().hex[:8]}"
    db.users.insert_one({"id": vet, "email": f"{vet}@example.com", "full_name": "Dr. Synthetic", "role": "veterinarian",
                         "barn_id": personal_workspace_id(user), "stripe_connect_account_id": "acct_rg_1",
                         "stripe_connect_status": "active"})
    invoice_id = f"pinv_{uuid.uuid4().hex[:8]}"
    db.provider_invoices.insert_one({"id": invoice_id, "barn_id": personal_workspace_id(user), "owner_id": user["id"],
                                     "provider_user_id": vet, "provider_name": "Dr. Synthetic", "horse_name": "Bella",
                                     "total": 100.0, "status": "open", "created_at": "2026-11-15T00:00:00+00:00"})
    assert client.get("/api/horses", headers=headers).status_code == 402
    listed = client.get("/api/billing/my-provider-invoices", headers=headers)
    assert listed.status_code == 200 and [r["id"] for r in listed.json()] == [invoice_id], listed.text
    assert client.get(f"/api/provider-invoices/{invoice_id}/pricing", headers=headers).status_code == 200
    paid = client.post(f"/api/provider-invoices/{invoice_id}/checkout", headers=headers, json={"payment_rail": "card"})
    assert paid.status_code == 200, paid.text
    assert paid.json()["url"] == "https://checkout.stripe.com/c/test_rg"
    assert calls and calls[0]["line_items"][0]["price_data"]["unit_amount"] == 10600   # $100 plus the 6% fee
    assert calls[0]["payment_intent_data"]["transfer_data"]["destination"] == "acct_rg_1"


def test_an_unpaid_owner_sees_only_the_provider_bills_they_pay(client, isolated_app_database, gate_on, monkeypatch):
    """With payer designation on, an owner can also see, read-only, a bill someone else pays. An owner who has not
    paid EquineSync is let in only to pay, so those owner's-view bills are left out of their list, and their pricing
    and branding answer as the payment gate does. A paying owner still sees both."""
    from core import provider_payer_designation as ppd
    db = isolated_app_database
    monkeypatch.setenv("PROVIDER_FEATURES", ppd.FEATURE)
    unpaid_user, unpaid = _signup(client)
    paid_user, paid = _signup(client)
    _pay(db, paid_user, "active")
    rows = {}
    for who in (unpaid_user, paid_user):
        for kind in ("payer", "owner_view"):
            rid = f"pinv_{kind}_{uuid.uuid4().hex[:6]}"
            rows[(who["id"], kind)] = rid
            db.provider_invoices.insert_one({"id": rid, "barn_id": personal_workspace_id(who), "owner_id": who["id"],
                                             "provider_user_id": "vet_x", "provider_name": "Dr. X", "total": 50.0,
                                             "status": "open", "created_at": "2026-11-15T00:00:00+00:00"})

    def access_for(row):
        return {"access": "payer", "can_pay": True} if "_payer_" in row["id"] else {"access": "owner_view", "can_pay": False}

    async def visible(db_, user, extra_query=None):
        found = await db_.provider_invoices.find({"owner_id": user["id"]}, {"_id": 0}).to_list(length=None)
        return [{**r, "payer_access": access_for(r)} for r in found]

    async def access(db_, user, invoice, **_):
        return access_for(invoice) if invoice and invoice.get("owner_id") == user.get("id") else None

    monkeypatch.setattr(ppd, "visible_provider_invoices", visible)
    monkeypatch.setattr(ppd, "provider_invoice_access", access)
    mine = client.get("/api/billing/my-provider-invoices", headers=unpaid)
    assert mine.status_code == 200 and [r["id"] for r in mine.json()] == [rows[(unpaid_user["id"], "payer")]], mine.text
    for path in ("pricing", "branding"):
        r = client.get(f"/api/provider-invoices/{rows[(unpaid_user['id'], 'owner_view')]}/{path}", headers=unpaid)
        assert (r.status_code, r.json()["detail"]) == PAYMENT, (path, r.text)
        assert client.get(f"/api/provider-invoices/{rows[(unpaid_user['id'], 'payer')]}/{path}",
                          headers=unpaid).status_code == 200, path
    theirs = client.get("/api/billing/my-provider-invoices", headers=paid)
    assert sorted(r["id"] for r in theirs.json()) == sorted([rows[(paid_user["id"], "payer")], rows[(paid_user["id"], "owner_view")]])
    for path in ("pricing", "branding"):
        assert client.get(f"/api/provider-invoices/{rows[(paid_user['id'], 'owner_view')]}/{path}",
                          headers=paid).status_code == 200, path


BARN_CREDIT = [call for call in BILL_PAYMENT if "barn-credit" in call[1]]


def test_an_unpaid_owner_reads_their_barn_credit_and_answers_a_transfer(client, isolated_app_database, gate_on,
                                                                         monkeypatch):
    """Decided 24 Dec 2026 (FF-34-R004): an owner who hasn't paid EquineSync still sees the credit a barn holds for
    them, and may accept or decline a request to move it. With the switch on, each barn credit call answers them as it
    answers a paying owner, and they read their balance and decline a transfer. Accepting is the same route with the
    other word."""
    from core import barn_credit_ledger as credit
    db = isolated_app_database
    monkeypatch.setenv("FINANCE_FEATURES", credit.FEATURE)
    user, unpaid = _signup(client)
    paying_user, paying = _signup(client)
    _pay(db, paying_user, "active")
    assert [c[2] for c in _bill_calls(client, unpaid, BARN_CREDIT)] == [c[2] for c in _bill_calls(client, paying, BARN_CREDIT)]

    mine = client.get("/api/billing/my-barn-credit", headers=unpaid)
    assert mine.status_code == 200, mine.text
    barn = mine.json()["barn_id"]
    db[credit.WALLETS].insert_one({"_id": credit.wallet_id(barn, user["id"]), "barn_id": barn, "payer_user_id": user["id"],
                                   "balance_cents": 2500})
    transfer = {"id": "bct_unpaid", "barn_id": barn, "payer_user_id": user["id"], "invoice_id": "inv_x",
                "recipient_user_id": "someone_else", "amount_cents": 700, "reason": "Split the lesson credit",
                "status": "proposed", "proposed_by": "manager_x", "proposed_at": "2026-12-24T00:00:00+00:00",
                "expires_at": "2099-01-01T00:00:00+00:00"}
    db[credit.TRANSFERS].insert_one({"_id": "transfer:probe", **transfer})
    mine = client.get("/api/billing/my-barn-credit", headers=unpaid)
    assert (mine.status_code, mine.json()["balance_cents"]) == (200, 2500), mine.text
    waiting = client.get("/api/billing/barn-credit-transfers", headers=unpaid)
    assert waiting.status_code == 200 and [t["id"] for t in waiting.json()["transfers"]] == ["bct_unpaid"], waiting.text
    declined = client.post("/api/billing/barn-credit-transfers/bct_unpaid/decline", headers=unpaid, json={"confirmed": True})
    assert (declined.status_code, declined.json()["status"]) == (200, "declined"), declined.text
    assert db[credit.TRANSFERS].find_one({"id": "bct_unpaid"})["status"] == "declined"
    # Still only the payer answers: another owner, paying or not, is not let in to answer it.
    assert client.post("/api/billing/barn-credit-transfers/bct_unpaid/accept", headers=paying,
                       json={"confirmed": True}).status_code == 404


def test_the_exempt_list_is_exactly_the_bill_calls():
    """A route added to core.tenancy.BILL_PAYMENT_ROUTES without a test here (or the reverse) fails."""
    import re
    from core.tenancy import BILL_PAYMENT_ROUTES
    def template(path):
        path = re.sub(r"/bct_probe/(accept|decline)$", "/{transfer_id}/{answer}", path)
        return re.sub(r"/(req|pa|inv|pi|ti|att)_probe", lambda m: {"req": "/{request_id}", "pa": "/{assignment_id}",
                                                                   "att": "/{attachment_id}"}.get(m.group(1), "/{invoice_id}"), path)
    assert {(m.upper(), template(p)) for m, p, *_ in BILL_PAYMENT} == set(BILL_PAYMENT_ROUTES)


def test_the_bill_pages_are_ones_an_unpaid_owner_can_reach():
    """The screen side of 21h: My bills, the provider bill's page (where the bill email and Stripe's return land) and
    the trainer invoice return are under paths the payment gate lets through; buying a package is not."""
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    src = root / "frontend" / "src"
    allowed = re.search(r"PAYMENT_REQUIRED_PATHS = \[([^\]]*)\]", (src / "lib" / "paymentGatePaths.js").read_text())
    prefixes = re.findall(r'"([^"]+)"', allowed.group(1))

    def reachable(path):
        return any(path == p or path.startswith(p + "/") for p in prefixes)

    app = (src / "App.js").read_text()
    for page in ("MyBills", "InvoicePaymentReturn kind=\"provider\"", "InvoicePaymentReturn kind=\"barn\""):
        routes = re.findall(r'<Route path="([^"]+)" element=\{<' + page, app)
        assert len(routes) == 1, (page, routes)
        assert reachable(routes[0]), (page, routes[0], prefixes)
    payments = (root / "backend" / "routes" / "service_provider_payments.py").read_text()
    links = set(re.findall(r'f"(?:\{base_url\})?(/billing/provider-invoices/)\{invoice', payments))
    assert links == {"/billing/provider-invoices/"}, links
    assert reachable("/billing/provider-invoices/inv_1")
    billing = (root / "backend" / "routes" / "billing.py").read_text()
    assert 'f"{base_url}/billing/invoices/{invoice_id}?paid=1"' in billing and reachable("/billing/invoices/inv_1")
    trainer = (root / "backend" / "core" / "trainer_invoice_payments.py").read_text()
    assert "'/my-bills?payment=checking'" in trainer and reachable("/my-bills")
    assert not reachable("/trainer-packages") and not reachable("/billing/trainer-packages")


def test_only_the_sharing_editors_own_drafts_are_let_through(client, isolated_app_database, gate_on):
    """Another editor's draft, or a sharing draft that is not this person's, is still refused before the route."""
    db = isolated_app_database
    from core.input_recovery import COLLECTION
    user, headers = _signup(client)
    other = {"adapter": "care_editor_access_ledger", "subject_id": "h_probe", "record_id": None,
             "source_version": SOURCE_VERSION}
    r = client.post("/api/recovery-drafts/open", headers=headers, json=other)
    assert r.status_code == 402, r.text
    theirs, someone_elses = str(uuid4()), str(uuid4())
    db[COLLECTION].insert_one({"draft_id": theirs, "user_id": user["id"], "adapter": "care_editor_profile"})
    db[COLLECTION].insert_one({"draft_id": someone_elses, "user_id": "someone_else", "adapter": SHARING_ADAPTER})
    for draft_id in (theirs, someone_elses):
        assert client.get(f"/api/recovery-drafts/{draft_id}", headers=headers).status_code == 402, draft_id
        assert client.put(f"/api/recovery-drafts/{draft_id}", headers=headers, json={}).status_code == 402, draft_id
        assert client.delete(f"/api/recovery-drafts/{draft_id}", headers=headers,
                             params={"expected_revision": 0}).status_code == 402, draft_id
    # Other draft routes stay gated whatever the draft.
    assert client.get("/api/recovery-drafts/catalogue", headers=headers).status_code == 402


PAYMENT = (402, gate.DETAIL)


@pytest.mark.parametrize("ended,status,detail,still_gated", [
    ({"account_status": "suspended"}, 401, "Session unavailable", ()),
    ({"account_status": "deleted"}, 401, "Session unavailable", ()),
    ({"account_status": "disabled"}, 401, "Session unavailable", ()),
    ({"disabled": True}, 401, "Session unavailable", ()),
    ({"session_version": 1}, 401, "Session ended", ()),   # signed out everywhere after this token was issued
    # What POST /admin/portal/users/{id}/reject writes. The route lets a rejected account reach intake, so there the
    # payment gate is the answer.
    ({"role_status": "rejected"}, 403, PENDING_REFUSAL, ("/api/owner-intake/profile",)),
])
def test_the_route_answers_an_account_it_refuses_itself(client, isolated_app_database, gate_on, ended, status, detail,
                                                        still_gated):
    """A suspended, deleted, disabled, signed-out-everywhere or rejected account gets the route's own refusal, not
    "payment required" (Admin-3: the suspended answer stays generic)."""
    db = isolated_app_database
    user, headers = _signup(client)
    db.users.update_one({"id": user["id"]}, {"$set": ended})
    for path in OWNER_ALL:
        r = _call(client, path, headers)
        expected = PAYMENT if path in still_gated else (status, detail)
        assert (r.status_code, r.json().get("detail")) == expected, (path, r.status_code, r.text)


def test_an_unverified_email_gets_the_routes_answer(client, isolated_app_database, gate_on, monkeypatch):
    db = isolated_app_database
    user, headers = _signup(client)   # with enforcement on, sign-up issues no token, so it goes on after
    monkeypatch.setenv("ENFORCE_EMAIL_VERIFICATION", "true")
    db.users.update_one({"id": user["id"]}, {"$set": {"email_verified": False}})
    for path in OWNER_ALL:
        r = _call(client, path, headers)
        assert (r.status_code, r.json().get("detail")) == (403, "Email not verified"), (path, r.text)
    db.users.update_one({"id": user["id"]}, {"$set": {"email_verified": True}})
    assert client.get("/api/horses", headers=headers).status_code == 402   # verified, the gate answers


def test_an_owner_working_in_a_facility_they_belong_to_is_judged_there(client, isolated_app_database, gate_on):
    """X-Active-Barn puts the request in the named barn, as get_current_user does: an unpaid owner who also belongs to
    a facility (a transferred horse's new owner, a horse move) reads there; at home they are refused."""
    db = isolated_app_database
    user, headers = _signup(client)
    barn_id = f"barn_{uuid.uuid4().hex[:8]}"
    db.barns.insert_one({"id": barn_id, "name": "Synthetic Facility", "status": "active",
                         "subscription_status": "active"})
    db.account_memberships.insert_one({"id": f"am_{uuid.uuid4().hex[:8]}", "user_id": user["id"], "barn_id": barn_id,
                                       "account_id": barn_id, "account_type": "facility", "role": "horse_owner",
                                       "membership_status": "active", "role_status": "active", "source": "invite"})
    there = {**headers, "X-Active-Barn": barn_id}
    for path, status in FACILITY.items():
        assert client.get(path, headers=there).status_code == status, path
        assert client.get(path, headers=headers).status_code == 402, path
    # A barn they do not belong to is not a way round the gate: the route's own membership check refuses it.
    r = client.get("/api/horses", headers={**headers, "X-Active-Barn": "barn_elsewhere"})
    assert r.status_code == 403, r.text
