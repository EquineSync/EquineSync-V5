"""FF-30-R004: My Documents keeps each request in the barn that issued it, with its purpose, who asked, a due date
distinct from the expiry, behind COMMS_FEATURES=owner_document_contexts.

Real Mongo (the on_mongo fixture from test_docusign_sending). Barn "barn" is everyone's home barn there; this file adds
"west" (the owner rides there), "east" (the owner is a groom there) and "north" (a membership not yet active).
"""
import httpx
from fastapi import FastAPI

from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION as REQUESTS
from test_docusign_sending import BARN, on_mongo, request_row  # noqa: F401

ON = "owner_document_contexts"


async def call(db, uid, method="get", path="/api/owner-portal/documents", json=None, active=None):
    """As the person, working in ``active`` (their home barn when None), as core.auth puts the request there."""
    from core.active_barn import apply_active_barn
    from routes.document_signatures import build_router
    person = await db.users.find_one({"id": uid}, {"_id": 0})
    await apply_active_barn(db, person, active)
    app = FastAPI()
    app.include_router(build_router(get_current_user=lambda: dict(person), db=db, include_webhook=False), prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        return await client.request(method, path, json=json)


def create(db, **extra):
    return call(db, "mgr", "post", "/api/document-signatures/requests",
                json={"template_id": "tpl-1", "subject_user_id": "owner", **extra})


async def other_barns(db):
    await db.barns.insert_many([{"id": BARN, "name": "Home Farm"}, {"id": "west", "name": "West Stables"},
                                {"id": "east", "name": "East Arena"}, {"id": "north", "name": "North Barn"}])
    await db.account_memberships.insert_many([
        {"id": "m-west", "user_id": "owner", "barn_id": "west", "account_type": "facility",
         "membership_status": "active", "role": "rider"},
        {"id": "m-east", "user_id": "owner", "barn_id": "east", "account_type": "facility",
         "membership_status": "active", "role": "groom"},
        {"id": "m-north", "user_id": "owner", "barn_id": "north", "account_type": "facility",
         "membership_status": "active", "role": "horse_owner", "role_status": "pending"},
    ])
    # A blank full name gives way to the plain name.
    await db.users.insert_one({"id": "wmgr", "barn_id": "west", "role": "barn_manager", "full_name": "  ",
                               "name": "Wes Manager"})
    await db[REQUESTS].insert_many([
        request_row("home-1", updated_at="2026-11-01", requested_by_user_id="mgr", purpose="Winter board",
                    due_at="2026-11-20", expires_at="2026-12-01T00:00:00Z"),
        request_row("west-1", barn_id="west", updated_at="2026-11-05", requested_by_user_id="wmgr"),
        request_row("west-other", barn_id="west", subject_user_id="someone", required_signer_user_ids=["someone"]),
        request_row("east-1", barn_id="east"),
        request_row("north-1", barn_id="north"),
    ])
    await db.digital_forms.insert_one({"id": "form-west", "barn_id": "west", "owner_user_id": "owner",
                                       "data": {"status": "sent", "form_name": "Arena rules"}})


def ids(response):
    return sorted(d["id"] for d in response.json()["documents"])


def test_off_my_documents_reads_the_active_barn_only_and_says_nothing_new(on_mongo, monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)

    async def scenario(db, api):
        await other_barns(db)
        r = await call(db, "owner")
        assert r.status_code == 200, r.text
        assert ids(r) == ["home-1"]
        assert "barns" not in r.json() and "contexts" not in r.json()
        row = r.json()["documents"][0]
        for field in ("barn_id", "barn_name", "purpose", "due_at", "requested_by_name"):
            assert field not in row
    on_mongo(scenario)


def test_on_requests_are_grouped_by_the_barn_that_issued_them(on_mongo, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        await other_barns(db)
        body = (await call(db, "owner")).json()
        assert body["contexts"] is True
        assert body["barns"] == [{"barn_id": BARN, "name": "Home Farm", "active": True},
                                 {"barn_id": "west", "name": "West Stables", "active": False}]
        rows = {d["id"]: d for d in body["documents"]}
        # Not a groom's barn, not a pending membership, not a request naming someone else.
        assert sorted(rows) == ["form-west", "home-1", "west-1"]
        home, west, form = rows["home-1"], rows["west-1"], rows["form-west"]
        assert (home["barn_id"], home["barn_name"]) == (BARN, "Home Farm")
        assert (home["purpose"], home["due_at"]) == ("Winter board", "2026-11-20")
        assert home["requested_by_name"] == "Mia Manager"
        assert home["expires_at"] == "2026-12-01T00:00:00Z"
        assert (west["barn_id"], west["barn_name"]) == ("west", "West Stables")
        assert west["requested_by_name"] == "Wes Manager"
        assert (west["purpose"], west["due_at"]) == (None, None)
        assert (form["barn_id"], form["barn_name"]) == ("west", "West Stables")
    on_mongo(scenario)


def test_on_a_barn_where_the_person_is_not_an_owner_parent_or_rider_adds_nothing(on_mongo, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        await other_barns(db)
        await db.account_memberships.update_one({"id": "m-west"}, {"$set": {"role": "groom"}})
        body = (await call(db, "owner")).json()
        assert [b["barn_id"] for b in body["barns"]] == [BARN]
        assert ids(await call(db, "owner")) == ["home-1"]
        await db.account_memberships.update_one(
            {"id": "m-west"}, {"$set": {"role": "rider", "membership_status": "ended"}})
        assert ids(await call(db, "owner")) == ["home-1"]
    on_mongo(scenario)


def test_a_manager_sets_a_purpose_and_a_due_date_distinct_from_expiry(on_mongo, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        r = await create(db, purpose="  Needed before   the spring lease  ", due_at="2026-11-20",
                         expires_at="2026-12-01")
        assert r.status_code == 200, r.text
        row = await db[REQUESTS].find_one({"id": r.json()["id"]}, {"_id": 0})
        assert (row["purpose"], row["due_at"], row["expires_at"]) == (
            "Needed before the spring lease", "2026-11-20", "2026-12-01")
        listed = (await call(db, "mgr", path="/api/document-signatures/requests")).json()
        assert listed["owner_contexts_enabled"] is True
        assert listed["requests"][0]["purpose"] == "Needed before the spring lease"
        assert listed["requests"][0]["due_at"] == "2026-11-20"
        # Due on the expiry day is allowed; nothing at all stores nothing.
        assert (await create(db, due_at="2026-12-01", expires_at="2026-12-01T00:00:00Z")).status_code == 200
        bare = (await create(db)).json()["id"]
        stored = await db[REQUESTS].find_one({"id": bare}, {"_id": 0})
        assert "purpose" not in stored and "due_at" not in stored
    on_mongo(scenario)


def test_a_due_date_or_purpose_that_cannot_be_kept_is_refused_not_dropped(on_mongo, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        cases = [
            ({"due_at": "2026-12-02", "expires_at": "2026-12-01"}, "due_after_expiry"),
            ({"due_at": "next week"}, "due_date_invalid"),
            ({"due_at": "2026-11-20T10:00:00Z"}, "due_date_invalid"),
            ({"due_at": "2026-W47-5"}, "due_date_invalid"),            # an ISO week date is 10 characters too
            ({"purpose": "x" * 201}, "purpose_too_long"),
            ({"due_at": "2026-11-20", "expires_at": "soon"}, "expiry_invalid"),  # else the due date goes unchecked
        ]
        for extra, code in cases:
            r = await create(db, **extra)
            assert r.status_code == 422, (extra, r.text)
            assert r.json()["detail"]["code"] == code
        assert (await create(db, purpose="x" * 200)).status_code == 200
        # No due date: an expiry is stored as it always was.
        assert (await create(db, purpose="Winter board", expires_at="soon")).status_code == 200
        assert await db[REQUESTS].count_documents({}) == 2
    on_mongo(scenario)


def test_off_a_purpose_or_due_date_is_refused_and_the_flag_says_off(on_mongo, monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)

    async def scenario(db, api):
        for extra in ({"purpose": "Winter board"}, {"due_at": "2026-11-20"}):
            r = await create(db, **extra)
            assert r.status_code == 422 and r.json()["detail"]["code"] == "contexts_unavailable"
        assert await db[REQUESTS].count_documents({}) == 0
        assert (await create(db, purpose="   ")).status_code == 200      # blank is nothing
        listed = (await call(db, "mgr", path="/api/document-signatures/requests")).json()
        assert listed["owner_contexts_enabled"] is False
    on_mongo(scenario)


def sent_text(rid, barn=None):
    return f"/api/owner-portal/documents/{rid}/sent-text" + (f"?barn_id={barn}" if barn else "")


def test_opening_a_card_from_another_barn_reads_only_inside_that_barn(on_mongo, monkeypatch):
    """The sent-text read answers "not found" (no request in scope) unless the named barn is one where the person is an
    owner, parent or rider; inside it, the request is found and the copy rules answer (never sent: not_sent_to_you)."""
    monkeypatch.setenv("COMMS_FEATURES", ON + ",signer_document_copies")

    async def scenario(db, api):
        await other_barns(db)

        async def answer(rid, barn=None):
            r = await call(db, "owner", path=sent_text(rid, barn))
            assert r.status_code == 404, r.text
            detail = r.json()["detail"]
            return detail["code"] if isinstance(detail, dict) else detail
        assert await answer("west-1", "west") == "not_sent_to_you"
        assert await answer("west-1") == "Not found"                 # the active barn is home
        assert await answer("home-1", "west") == "Not found"         # a request is read in its own barn only
        assert await answer("east-1", "east") == "Not found"         # a groom there
        assert await answer("north-1", "north") == "Not found"       # pending membership
        assert await answer("west-other", "west") == "Not found"     # names someone else
        assert await answer("home-1", BARN) == "not_sent_to_you"
        monkeypatch.setenv("COMMS_FEATURES", "signer_document_copies")
        assert await answer("west-1", "west") == "Not found"         # contexts off: the active barn only
        assert await answer("home-1") == "not_sent_to_you"
    on_mongo(scenario)


def test_the_home_barn_counts_by_the_role_held_there_not_the_role_in_the_barn_being_worked_in(on_mongo, monkeypatch):
    """Working in West as a rider: the home barn is read when the person is an owner at home, and never when they
    manage it (barns_for reads the home barn's own role)."""
    monkeypatch.setenv("COMMS_FEATURES", ON + ",signer_document_copies")

    async def scenario(db, api):
        await other_barns(db)
        body = (await call(db, "owner", active="west")).json()
        assert [(b["barn_id"], b["active"]) for b in body["barns"]] == [("west", True), (BARN, False)]
        assert sorted(d["id"] for d in body["documents"]) == ["form-west", "home-1", "west-1"]
        assert (await call(db, "owner", path=sent_text("home-1", BARN), active="west")).json()["detail"]["code"] \
            == "not_sent_to_you"

        await db.users.update_one({"id": "owner"}, {"$set": {"role": "barn_manager"}})
        body = (await call(db, "owner", active="west")).json()
        assert [b["barn_id"] for b in body["barns"]] == ["west"]
        assert sorted(d["id"] for d in body["documents"]) == ["form-west", "west-1"]
        r = await call(db, "owner", path=sent_text("home-1", BARN), active="west")
        assert r.status_code == 404 and r.json()["detail"] == "Not found"
    on_mongo(scenario)


def test_on_a_membership_read_that_fails_shows_nothing_rather_than_one_barn_as_every_barn(on_mongo, monkeypatch):
    """The page says these are every barn's documents, so a list it can't complete is an error, not the active barn's
    rows alone. Opening another barn's card refuses (not found) rather than reading outside the checked barns."""
    monkeypatch.setenv("COMMS_FEATURES", ON + ",signer_document_copies")

    async def scenario(db, api):
        await other_barns(db)

        collection = type(db.account_memberships)
        real_find = collection.find

        def unreadable(self, *args, **kwargs):
            if self.name == "account_memberships":           # where a store timeout surfaces; nothing else fails
                raise RuntimeError("memberships unreadable")
            return real_find(self, *args, **kwargs)
        assert len((await call(db, "owner")).json()["barns"]) == 2          # readable: home and West
        monkeypatch.setattr(collection, "find", unreadable)
        r = await call(db, "owner")
        assert r.status_code == 503
        assert r.json()["detail"].startswith("We couldn't read all of your barns")
        r = await call(db, "owner", path=sent_text("west-1", "west"))
        assert r.status_code == 404 and r.json()["detail"] == "Not found"
        assert (await call(db, "owner", path=sent_text("home-1"))).json()["detail"]["code"] == "not_sent_to_you"
    on_mongo(scenario)


def test_a_barn_the_facility_gate_would_refuse_is_left_out_counted_and_never_named(on_mongo, monkeypatch):
    """Another barn is listed only where a switch into it would be let in (core/tenancy's facility gate, asked, not
    copied): disabled is refused for everyone; dunning-restricted is refused for a rider unless read-only is on (reads
    pass) and never for a horse owner. A refused barn is counted, never named, and its cards cannot be opened."""
    monkeypatch.setenv("COMMS_FEATURES", ON + ",signer_document_copies")
    monkeypatch.delenv("FINANCE_FEATURES", raising=False)

    async def scenario(db, api):
        await other_barns(db)

        async def listed():
            r = await call(db, "owner")
            assert r.status_code == 200, r.text
            body = r.json()
            return [b["barn_id"] for b in body["barns"]], body["withheld_barns"], ids(r), r.text

        async def opens_west():
            detail = (await call(db, "owner", path=sent_text("west-1", "west"))).json()["detail"]
            return (detail["code"] if isinstance(detail, dict) else detail) == "not_sent_to_you"

        assert (await listed())[:3] == ([BARN, "west"], 0, ["form-west", "home-1", "west-1"])
        assert await opens_west()

        await db.barns.update_one({"id": "west"}, {"$set": {"status": "disabled"}})
        barns, withheld, rows, text = await listed()
        assert (barns, withheld, rows) == ([BARN], 1, ["home-1"])
        assert "West Stables" not in text and "west" not in text
        assert not await opens_west()

        async def role_in_west(role):
            await db.account_memberships.update_one({"id": "m-west"}, {"$set": {"role": role}})

        await db.barns.update_one({"id": "west"}, {"$set": {"status": "active", "dunning_restricted": True}})
        assert (await listed())[:2] == ([BARN], 1)                       # a rider there: refused
        assert not await opens_west()
        await role_in_west("parent")                                     # a parent there: refused, though a
        assert (await listed())[:2] == ([BARN], 1)                       # horse owner in the barn worked in
        assert not await opens_west()
        monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
        assert (await listed())[:2] == ([BARN, "west"], 0)               # read-only: reads pass
        assert await opens_west()
        monkeypatch.delenv("FINANCE_FEATURES")
        await role_in_west("horse_owner")
        assert (await listed())[:2] == ([BARN, "west"], 0)               # never blocked for a horse owner
        assert await opens_west()

        # Working in West as a parent: home is judged by the horse-owner role held there, so it is kept.
        await role_in_west("parent")
        await db.barns.update_one({"id": "west"}, {"$set": {"dunning_restricted": False}})
        await db.barns.update_one({"id": BARN}, {"$set": {"dunning_restricted": True}})
        body = (await call(db, "owner", active="west")).json()
        assert ([b["barn_id"] for b in body["barns"]], body["withheld_barns"]) == (["west", BARN], 0)
    on_mongo(scenario)


def test_another_barn_whose_status_cannot_be_read_is_an_error_not_a_refusal(on_mongo, monkeypatch):
    """The gate's own read failing is not a decision about the barn: the list answers 503, and the card refuses."""
    monkeypatch.setenv("COMMS_FEATURES", ON + ",signer_document_copies")

    async def scenario(db, api):
        await other_barns(db)
        collection = type(db.barns)
        real_find_one = collection.find_one

        def unreadable(self, flt=None, projection=None, *args, **kwargs):
            if self.name == "barns" and "dunning_restricted" in (projection or {}):   # the facility gate's read only
                raise RuntimeError("barn status unreadable")
            return real_find_one(self, flt, projection, *args, **kwargs)
        monkeypatch.setattr(collection, "find_one", unreadable)
        r = await call(db, "owner")
        assert r.status_code == 503
        assert r.json()["detail"].startswith("We couldn't read all of your barns")
        r = await call(db, "owner", path=sent_text("west-1", "west"))
        assert r.status_code == 404 and r.json()["detail"] == "Not found"
    on_mongo(scenario)


def record_gate_calls(monkeypatch):
    """[(barn_id, role)] each time core/tenancy's facility gate is asked about a barn from this module."""
    import core.tenancy as tenancy
    real, asked = tenancy.make_require_active_facility, []

    def recording(db, get_current_user):
        gate = real(db, get_current_user)

        async def asking(user, request=None):
            asked.append((user.get("barn_id"), user.get("role")))
            return await gate(user=user, request=request)
        return asking
    monkeypatch.setattr(tenancy, "make_require_active_facility", recording)
    return asked


def test_the_active_barn_is_never_put_to_the_gate_again_only_each_other_barn_once(on_mongo, monkeypatch):
    """The active barn has already passed the real gate with the real request: only other barns are asked, each under
    the role held there."""
    monkeypatch.setenv("COMMS_FEATURES", ON + ",signer_document_copies")

    async def scenario(db, api):
        await other_barns(db)
        await db.account_memberships.update_one({"id": "m-east"}, {"$set": {"role": "rider"}})   # a second barn
        asked = record_gate_calls(monkeypatch)
        assert (await call(db, "owner")).status_code == 200
        assert sorted(asked) == [("east", "rider"), ("west", "rider")]
        asked.clear()
        assert (await call(db, "owner", path=sent_text("home-1"))).json()["detail"]["code"] == "not_sent_to_you"
        assert (await call(db, "owner", path=sent_text("home-1", BARN))).json()["detail"]["code"] == "not_sent_to_you"
        assert asked == []
        assert (await call(db, "owner", path=sent_text("west-1", "west"))).json()["detail"]["code"] == "not_sent_to_you"
        assert asked == [("west", "rider")]
        asked.clear()
        await db.account_memberships.delete_many({"id": {"$in": ["m-west", "m-east"]}})
        assert ids(await call(db, "owner")) == ["home-1"]
        assert asked == []                                               # the active barn alone: none asked
    on_mongo(scenario)


def test_off_nothing_changes_and_no_other_barn_is_put_to_the_gate(on_mongo, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "signer_document_copies")

    async def scenario(db, api):
        await other_barns(db)
        await db.barns.update_one({"id": "west"}, {"$set": {"status": "disabled"}})
        asked = record_gate_calls(monkeypatch)
        r = await call(db, "owner")
        assert r.status_code == 200 and ids(r) == ["home-1"]
        assert not {"barns", "contexts", "withheld_barns"} & set(r.json())
        r = await call(db, "owner", path=sent_text("west-1", "west"))
        assert r.status_code == 404 and r.json()["detail"] == "Not found"
        assert asked == []
    on_mongo(scenario)


def test_working_in_another_barn_an_unpaid_private_home_is_judged_as_home_and_left_out(on_mongo, monkeypatch):
    """A switch home puts the person back in their private workspace, where an unpaid owner plan meets the paywall
    (402). Probed from West, home is judged the same way (its own role and workspace), not as a barn workspace."""
    monkeypatch.setenv("COMMS_FEATURES", ON + ",signer_document_copies")
    monkeypatch.delenv("PAYWALL_GATE_DISABLED", raising=False)

    async def scenario(db, api):
        from core.billing_workspace import personal_workspace_id
        await other_barns(db)
        home = personal_workspace_id({"id": "owner"})
        await db.users.update_one({"id": "owner"}, {"$set": {
            "barn_id": home, "workspace": "private", "signup_source": "marketplace",
            "subscription_plan_code": "individual_owner"}})
        await db[REQUESTS].insert_one(request_row("own-1", barn_id=home))

        async def from_west():
            body = (await call(db, "owner", active="west")).json()
            card = (await call(db, "owner", path=sent_text("own-1", home), active="west")).json()["detail"]
            return ([b["barn_id"] for b in body["barns"]], body["withheld_barns"],
                    "own-1" in [d["id"] for d in body["documents"]], card["code"] if isinstance(card, dict) else card)
        assert await from_west() == (["west"], 1, False, "Not found")
        monkeypatch.setenv("PAYWALL_GATE_DISABLED", "1")                # the paywall is what refused it
        assert await from_west() == (["west", home], 0, True, "not_sent_to_you")
    on_mongo(scenario)
