"""The optional-auth facility gate judges the barn the request works in, as the signed-in gate does.

core.tenancy.make_require_active_facility_optional_auth guards the routers that mix signed-in routes with anonymous
webhooks: memberships, subscriptions, provider payments, trainer packages, and the store, barn-invoice and
e-signature webhooks. It read the account's home barn and ignored ``X-Active-Barn``. So a member working in another
barn through the header was judged by their home barn: let into a barn that is disabled when their home barn was
active, and refused in an active barn they belong to when their home barn was disabled.

The gate now applies the header as core.auth.get_current_user does (core.active_barn.apply_active_barn), then reads
that barn. A barn the person doesn't belong to is left to the route's own sign-in, which refuses it with the
membership words, so the gate never answers for a barn the person can't work in. An Authorization value that does not
decode as a sign-in token (a webhook's shared secret) still reaches the route. In-memory stores; no database.
"""
import time

import jwt
import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.security import HTTPBearer
from fastapi.testclient import TestClient

from core import active_barn
from core.config import JWT_ALG, JWT_SECRET
from core.tenancy import PRIMARY_BARN_ID, make_require_active_facility_optional_auth, resolve_barn_id

HOME, OTHER, ELSEWHERE = "barn-home", "barn-other", "barn-elsewhere"
UNAVAILABLE = "Facility unavailable"
TOKEN = jwt.encode({"sub": "u1"}, JWT_SECRET, algorithm=JWT_ALG)


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, *args, **kwargs):
        return self

    async def to_list(self, length):
        return self.rows[:length]


class _Coll:
    def __init__(self, rows):
        self.rows = [dict(row) for row in rows]

    @staticmethod
    def _match(row, query):
        return all(row.get(key) == value for key, value in query.items())

    async def find_one(self, query, projection=None):
        for row in self.rows:
            if self._match(row, query):
                kept = [key for key, on in (projection or {}).items() if on and key != "_id"]
                return {key: row[key] for key in kept if key in row} if kept else dict(row)
        return None

    def find(self, query, projection=None):
        return _Cursor([dict(row) for row in self.rows if self._match(row, query)])


class _DB:
    """One trainer whose home barn is HOME, with an active membership in OTHER and none in ELSEWHERE."""

    def __init__(self, *, home="active", other="active", elsewhere="active", home_id=HOME):
        self.users = _Coll([{"id": "u1", "barn_id": home_id, "role": "trainer", "email": "u1@example.invalid"}])
        self.barns = _Coll([{"id": home_id or PRIMARY_BARN_ID, "status": home}, {"id": OTHER, "status": other},
                            {"id": ELSEWHERE, "status": elsewhere}])
        self.account_memberships = _Coll([{"id": "m-1", "user_id": "u1", "barn_id": OTHER, "account_type": "facility",
                                           "membership_status": "active", "role": "trainer", "role_status": "active"}])

    def __getitem__(self, name):
        return getattr(self, name)


def _client(db):
    gate = make_require_active_facility_optional_auth(db, HTTPBearer(auto_error=False))
    app = FastAPI()

    async def current_user(request: Request):
        # The route's own sign-in (core.auth.get_current_user): the home barn resolved, then the header applied.
        user = dict(await db.users.find_one({"id": "u1"}))
        user["barn_id"] = resolve_barn_id(user)
        await active_barn.apply_active_barn(db, user, request.headers.get(active_barn.HEADER))
        return user

    @app.get("/api/probe", dependencies=[Depends(gate)])
    async def probe(user=Depends(current_user)):
        return {"barn_id": user["barn_id"]}

    @app.post("/api/webhook/probe", dependencies=[Depends(gate)])
    async def webhook():
        return {"reached": True}

    return TestClient(app)


def _get(db, barn=None):
    headers = {"Authorization": "Bearer " + TOKEN, **({active_barn.HEADER: barn} if barn else {})}
    return _client(db).get("/api/probe", headers=headers)


def test_a_member_working_in_a_disabled_barn_is_refused_there():
    r = _get(_DB(other="disabled"), OTHER)
    assert (r.status_code, r.json().get("detail")) == (403, UNAVAILABLE)


def test_a_member_whose_home_barn_is_disabled_still_works_in_an_active_barn_they_belong_to():
    r = _get(_DB(home="disabled"), OTHER)
    assert (r.status_code, r.json()) == (200, {"barn_id": OTHER})


@pytest.mark.parametrize("home", ["active", "disabled"])
def test_with_no_header_or_the_home_barn_named_the_home_barn_decides_as_before(home):
    db = _DB(home=home, other="disabled" if home == "active" else "active")
    expected = (200, {"barn_id": HOME}) if home == "active" else (403, {"detail": UNAVAILABLE})
    for barn in (None, HOME):
        r = _get(db, barn)
        assert (r.status_code, r.json()) == expected, barn


@pytest.mark.parametrize("home", ["active", "disabled"])
def test_an_account_with_no_home_barn_on_its_row_is_judged_by_the_barn_it_resolves_to(home):
    """A standalone account keeps no barn on its row; sign-in resolves it to the primary barn, and the app names that
    barn in the header on every request. The gate resolves it the same way, so naming it is naming the home barn."""
    db = _DB(home=home, home_id=None)
    expected = (200, {"barn_id": PRIMARY_BARN_ID}) if home == "active" else (403, {"detail": UNAVAILABLE})
    for barn in (None, PRIMARY_BARN_ID):
        r = _get(db, barn)
        assert (r.status_code, r.json()) == expected, barn


@pytest.mark.parametrize("home,elsewhere", [("active", "disabled"), ("disabled", "active"), ("disabled", "disabled")])
def test_a_barn_they_do_not_belong_to_gets_the_membership_refusal_whatever_either_barns_status(home, elsewhere):
    r = _get(_DB(home=home, elsewhere=elsewhere), ELSEWHERE)
    assert (r.status_code, r.json()) == (403, {"detail": active_barn.NOT_A_MEMBER})


@pytest.mark.parametrize("value", [
    "Bearer a-webhook-shared-secret",
    "a-webhook-shared-secret",
    "Bearer " + jwt.encode({"sub": "u1"}, "another-key-entirely-for-this-test", algorithm=JWT_ALG),
    "Bearer " + jwt.encode({"sub": "u1", "exp": int(time.time()) - 3600}, JWT_SECRET, algorithm=JWT_ALG),
    "Bearer not.a.token",
], ids=["secret-with-scheme", "secret-alone", "another-key", "expired", "not-a-token"])
def test_an_authorization_value_that_is_not_our_token_reaches_the_route(value):
    db = _DB(home="disabled", other="disabled")
    r = _client(db).post("/api/webhook/probe", headers={"Authorization": value, active_barn.HEADER: OTHER})
    assert (r.status_code, r.json()) == (200, {"reached": True})


def test_the_store_webhook_is_mounted_behind_this_gate():
    import server
    route = next(r for r in server.app.routes if getattr(r, "path", None) == "/api/webhook/store-subscriptions")
    assert server.require_active_facility_optional_auth in [d.call for d in route.dependant.dependencies]
    assert make_require_active_facility_optional_auth.__name__ in server.require_active_facility_optional_auth.__qualname__
