"""FD41 guards on subscription reads and commands, without providers or app startup."""
import asyncio

import httpx
import pytest
from fastapi import FastAPI

from routes.subscriptions import build_router


class Collection:
    def __init__(self, name, calls):
        self.name, self.calls = name, calls

    async def find_one(self, query, projection=None):
        self.calls.append((self.name, query))
        if self.name == "barns":
            return {"id": "barn-a", "subscription_id": "synthetic-subscription"}
        if self.name == "subscriptions":
            assert query == {"id": "synthetic-subscription"}
            return {"id": "synthetic-subscription", "barn_id": "barn-a", "plan_tier_code": "starter",
                    "status": "active", "monthly_price_cents": 9900, "billing_provider": "manual",
                    "stripe_customer_id": "must-not-project", "stripe_price_id": "must-not-project"}
        raise AssertionError(f"Unexpected collection access: {self.name}")

    def find(self, query, projection=None):
        """15 Nov 2026: GET /subscriptions/me also reads an account's subscription rows, to say whether a paid Stripe
        plan is in force on it (the answer the Billing page offers no Checkout button from). None is here."""
        self.calls.append((self.name, query))
        assert self.name == "subscriptions" and set(query) == {"barn_id"}, (self.name, query)

        class _Cursor:
            async def to_list(self, length=None):
                return []
        return _Cursor()


class DB:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        return Collection(name, self.calls)


def request(role, status, method, path, body=None):
    db = DB()
    user = {"id": "synthetic-account", "barn_id": "barn-a", "role": role, "minor_status": status}

    async def current_user():
        return user

    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=current_user), prefix="/api")

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://isolated") as client:
            return await client.request(method, "/api" + path, json=body)

    return asyncio.run(run()), db.calls


@pytest.mark.parametrize("role", ["admin", "barn_owner", "barn_manager", "horse_owner"])
@pytest.mark.parametrize("status", ["under_13", "minor_13_to_17", "unknown", " UNKNOWN "])
@pytest.mark.parametrize("method,path,body", [
    ("GET", "/subscriptions/me", None),
    ("GET", "/billing/usage", None),
    ("POST", "/subscriptions/checkout", {"plan_tier_code": "free", "billing_cycle": "monthly", "origin_url": "http://isolated"}),
    ("POST", "/subscriptions/customer-portal", {"origin_url": "http://isolated"}),
])
def test_minor_and_unknown_accounts_cannot_read_or_change_subscriptions(role, status, method, path, body):
    response, calls = request(role, status, method, path, body)
    assert response.status_code == 403
    assert response.json() == {"detail": "Billing is not available on this account"}
    assert not any(name != "barns" for name, _ in calls)
    if method == "POST":
        assert calls == []  # before free-tier local writes or any provider setup


@pytest.mark.parametrize("role", ["admin", "barn_owner", "barn_manager"])
def test_adult_management_keeps_existing_subscription_read_with_provider_ids_redacted(role):
    response, calls = request(role, "adult", "GET", "/subscriptions/me")
    assert response.status_code == 200
    assert response.json()["subscription"]["monthly_price_cents"] == 9900
    assert response.json()["subscription"]["manage_through"] == "EquineSync"
    assert "must-not-project" not in response.text
    # The account and its plan, then (15 Nov 2026) the rows of the barn and of the manager's own account: the two
    # accounts a manager's plan grid sells for, each read once to say whether a plan is in force there.
    assert [name for name, _ in calls[:2]] == ["barns", "subscriptions"]
    from core.billing_workspace import personal_workspace_id
    assert [name for name, _ in calls[2:]] == ["subscriptions"] * 2
    assert {query["barn_id"] for _, query in calls[2:]} == {"barn-a", personal_workspace_id({"id": "synthetic-account"})}


@pytest.mark.parametrize("role", ["parent", "rider", "groom"])
def test_unrelated_adult_role_does_not_gain_facility_subscription_access(role):
    """Since 13 Nov 2026 they read their own account, never the facility's (routes.subscriptions._billing_account).
    The account looked up is their own; the plan this store hands back is billed to barn-a, not to them, so none of
    it is shown."""
    from core.billing_workspace import personal_workspace_id
    response, calls = request(role, "adult", "GET", "/subscriptions/me")
    assert response.status_code == 200
    assert response.json()["subscription"] is None and response.json()["account"]["scope"] == "own"
    for facility_fact in ("9900", "starter", "must-not-project"):
        assert facility_fact not in response.text
    assert calls[0] == ("barns", {"id": personal_workspace_id({"id": "synthetic-account"})})
    # This store answers every barns read with barn-a, so their "own" row and the barn they stand in share an id and
    # no further account is looked up; test_billing_portal_own_plan.py pins the real lookup over MongoDB. What follows
    # (15 Nov 2026) is only subscription rows read by account, to say whether a plan is in force. This store cannot
    # show WHICH account (its "own" row is barn-a): that someone outside barn management is told nothing of the
    # facility's plan is pinned over MongoDB in test_checkout_one_in_flight.py.
    assert [name for name, _ in calls[:2]] == ["barns", "subscriptions"]
    assert calls[2:] and all(name == "subscriptions" and set(query) == {"barn_id"} for name, query in calls[2:])


@pytest.mark.parametrize("role", ["parent", "rider", "groom", "trainer", "service_provider"])
def test_unrelated_adult_role_cannot_open_the_facilitys_portal(role):
    response, calls = request(role, "adult", "POST", "/subscriptions/customer-portal", {"origin_url": "http://isolated"})
    assert response.status_code == 403
    assert response.json() == {"detail": "Owner / Barn Manager access required"}
