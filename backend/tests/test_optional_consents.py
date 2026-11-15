"""FF-30-R002 (founder 3c-1, 15 Nov 2026: "3c-1 optional"): the media / photo release is an optional consent,
behind COMMS_FEATURES=optional_consents. Off, the document routes answer exactly as before.

Real Mongo (the on_mongo fixture from test_docusign_sending): "mgr" manages barn "barn", "owner" is a horse owner
there, and template "tpl-1" is a boarding agreement. Paperwork review is in test_optional_consents_review.py.
"""
import copy

import httpx
from fastapi import FastAPI

from core import optional_consents
from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION as REQUESTS
from core.document_workflows import DOCUMENT_TEMPLATES_COLLECTION as TEMPLATES
from core.document_workflows import DOCUMENT_TYPE_MATRIX, build_template_contract, document_matrix
from test_docusign_sending import BARN, on_mongo, request_row  # noqa: F401

ON = "optional_consents"
REQUIRED_FIELDS = ("required_for_customer_types", "required_for_roles", "required_for_workflows")
# A media release template stored before the switch: it copied the old contract, so it still lists the roles.
LEGACY_MEDIA = {**build_template_contract("media_photo_release", template_id="tpl-media", barn_id=BARN,
                                          status="active"), "created_at": "2026-10-01T00:00:00Z"}


async def call(db, uid, method="get", path="/api/owner-portal/documents", json=None):
    from routes.document_signatures import build_router
    person = await db.users.find_one({"id": uid}, {"_id": 0})
    app = FastAPI()
    app.include_router(build_router(get_current_user=lambda: dict(person), db=db, include_webhook=False), prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        return await client.request(method, path, json=json)


async def seed(db):
    await db[TEMPLATES].insert_one(dict(LEGACY_MEDIA))
    await db[REQUESTS].insert_many([
        request_row("req-board", updated_at="2026-11-02"),
        request_row("req-media", template_id="tpl-media", document_type="media_photo_release",
                    display_name="Media / photo release", updated_at="2026-11-01"),
    ])


def test_the_code_names_the_optional_types():
    assert optional_consents.OPTIONAL_CONSENT_TYPES == {"media_photo_release"}
    # Required only where the code's contract names someone it is required of; a lease names no one.
    assert optional_consents.consent_kind("general_liability_waiver") == "required"
    assert optional_consents.consent_kind("lease_agreement") == "requested"
    assert optional_consents.consent_kind("not_a_type") == "requested"
    assert optional_consents.is_optional("  Media_Photo_Release ") is True
    for other in ("general_liability_waiver", "boarding_facility_services_agreement", "", None):
        assert optional_consents.is_optional(other) is False
    # The legacy row really does list roles: the switch has to overrule it, not rely on it.
    assert LEGACY_MEDIA["required_for_roles"] == ["horse_owner", "parent", "rider"]


def test_reading_a_row_as_optional_never_changes_the_contract_it_came_from():
    before = copy.deepcopy(DOCUMENT_TYPE_MATRIX)
    seen = optional_consents.effective_matrix(document_matrix())
    assert seen["media_photo_release"]["consent"] == "optional"
    assert all(seen["media_photo_release"][field] == [] for field in REQUIRED_FIELDS)
    waiver = seen["general_liability_waiver"]
    assert waiver["consent"] == "required"
    assert {k: v for k, v in waiver.items() if k != "consent"} == DOCUMENT_TYPE_MATRIX["general_liability_waiver"]
    row = dict(LEGACY_MEDIA)
    assert optional_consents.effective(row)["required_for_roles"] == [] and row == LEGACY_MEDIA
    assert DOCUMENT_TYPE_MATRIX == before and set(seen) == set(before)


def test_off_every_route_answers_as_before(on_mongo, monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)

    async def scenario(db, api):
        await seed(db)
        owner = (await call(db, "owner")).json()
        assert "optional_consents" not in owner
        assert all("consent" not in doc for doc in owner["documents"])
        requests = (await call(db, "mgr", path="/api/document-signatures/requests")).json()["requests"]
        assert requests and all("consent" not in row for row in requests)
        templates = (await call(db, "mgr", path="/api/document-signatures/templates")).json()["templates"]
        media = next(t for t in templates if t["id"] == "tpl-media")
        assert "consent" not in media and media["required_for_roles"] == ["horse_owner", "parent", "rider"]
        types = (await call(db, "mgr", path="/api/document-signatures/document-types")).json()["document_types"]
        assert types == document_matrix()
        made = await call(db, "mgr", "post", "/api/document-signatures/templates",
                          json={"document_type": "media_photo_release"})
        assert made.status_code == 200, made.text
        assert "consent" not in made.json()
        assert made.json()["required_for_roles"] == ["horse_owner", "parent", "rider"]
        stored = await db[TEMPLATES].find_one({"id": made.json()["id"]}, {"_id": 0})
        assert "consent" not in stored and stored["required_for_roles"] == ["horse_owner", "parent", "rider"]
    on_mongo(scenario)


def test_on_a_template_stored_before_the_switch_reads_as_optional_and_is_not_rewritten(on_mongo, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        await seed(db)
        templates = (await call(db, "mgr", path="/api/document-signatures/templates")).json()["templates"]
        media = next(t for t in templates if t["id"] == "tpl-media")
        assert media["consent"] == "optional"
        assert all(media[field] == [] for field in REQUIRED_FIELDS)
        # Read as optional by the code; the stored row is left as it was.
        stored = await db[TEMPLATES].find_one({"id": "tpl-media"}, {"_id": 0})
        assert stored == LEGACY_MEDIA
        # A required type's row is read as required and keeps what it lists.
        board = next(t for t in templates if t["id"] == "tpl-1")
        assert board["consent"] == "required"
    on_mongo(scenario)


def test_on_a_new_template_is_stored_as_always_so_switching_off_again_changes_nothing(on_mongo, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        made = await call(db, "mgr", "post", "/api/document-signatures/templates",
                          json={"document_type": "media_photo_release"})
        assert made.status_code == 200, made.text
        # Answered as the code reads it...
        assert made.json()["consent"] == "optional" and all(made.json()[field] == [] for field in REQUIRED_FIELDS)
        # ...but stored exactly as before the change: the code decides each time it is read, never the row.
        stored = await db[TEMPLATES].find_one({"id": made.json()["id"]}, {"_id": 0})
        assert "consent" not in stored and stored["required_for_roles"] == ["horse_owner", "parent", "rider"]
        listed = (await call(db, "mgr", path="/api/document-signatures/templates")).json()["templates"]
        assert [t["consent"] for t in listed if t["id"] == made.json()["id"]] == ["optional"]
        monkeypatch.delenv("COMMS_FEATURES")
        listed = (await call(db, "mgr", path="/api/document-signatures/templates")).json()["templates"]
        [again] = [t for t in listed if t["id"] == made.json()["id"]]
        assert "consent" not in again and again["required_for_roles"] == ["horse_owner", "parent", "rider"]
    on_mongo(scenario)


def test_on_the_type_list_says_which_are_optional(on_mongo, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        types = (await call(db, "mgr", path="/api/document-signatures/document-types")).json()["document_types"]
        assert {key for key, row in types.items() if row["consent"] == "optional"} == {"media_photo_release"}
        assert all(types["media_photo_release"][field] == [] for field in REQUIRED_FIELDS)
        assert types["emergency_vet_authorization"]["required_for_roles"] == ["horse_owner", "parent"]
    on_mongo(scenario)


def test_on_owners_and_managers_see_required_and_optional_apart(on_mongo, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        await seed(db)
        await db.digital_forms.insert_one({"id": "form-1", "barn_id": BARN, "owner_user_id": "owner",
                                           "data": {"status": "sent", "form_name": "Arena rules"}})
        # A row that itself says "required" is still read by its type; a lease is required of no one.
        await db[REQUESTS].update_one({"id": "req-media"}, {"$set": {"consent": "required"}})
        await db[REQUESTS].insert_one(request_row("req-lease", document_type="lease_agreement",
                                                  updated_at="2026-10-30"))
        owner = (await call(db, "owner")).json()
        assert owner["optional_consents"] is True
        rows = {doc["id"]: doc for doc in owner["documents"]}
        assert {key: rows[key]["consent"] for key in ("req-media", "req-board", "req-lease")} == {
            "req-media": "optional", "req-board": "required", "req-lease": "requested"}
        # A local acknowledgement is not a document request; it carries no consent kind.
        assert "consent" not in rows["form-1"]
        requests = (await call(db, "mgr", path="/api/document-signatures/requests")).json()["requests"]
        assert {row["id"]: row["consent"] for row in requests} == {
            "req-board": "required", "req-media": "optional", "req-lease": "requested"}
    on_mongo(scenario)


def test_barn_contexts_alone_say_nothing_about_consent(on_mongo, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "owner_document_contexts")

    async def scenario(db, api):
        await seed(db)
        await db.barns.insert_one({"id": BARN, "name": "Home Farm"})
        await db.account_memberships.insert_one({"id": "m-home", "user_id": "owner", "barn_id": BARN,
                                                 "account_type": "facility", "membership_status": "active",
                                                 "role": "horse_owner"})
        body = (await call(db, "owner")).json()
        assert body["contexts"] is True and "optional_consents" not in body
        assert len(body["documents"]) == 2 and all("consent" not in doc for doc in body["documents"])
    on_mongo(scenario)


def test_on_with_barn_contexts_the_flag_rides_along(on_mongo, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", f"{ON},owner_document_contexts")

    async def scenario(db, api):
        await seed(db)
        await db.barns.insert_one({"id": BARN, "name": "Home Farm"})
        await db.account_memberships.insert_one({"id": "m-home", "user_id": "owner", "barn_id": BARN,
                                                 "account_type": "facility", "membership_status": "active",
                                                 "role": "horse_owner"})
        body = (await call(db, "owner")).json()
        assert body["contexts"] is True and body["optional_consents"] is True
        assert {doc["id"]: doc["consent"] for doc in body["documents"]} == {"req-board": "required",
                                                                            "req-media": "optional"}
    on_mongo(scenario)
