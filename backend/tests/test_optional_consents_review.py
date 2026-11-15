"""FF-30-R002 (founder 3c-1): paperwork review never counts an optional consent toward what a role requires, and a
template stored before the switch, still listing roles, is read as optional because the code says so.

Real Mongo (the on_mongo fixture from test_paperwork_review): "rider-1" is an adult rider in barn "barn"; the
``template`` helper there stores ``required_for_roles: ["rider", "horse_owner"]`` on every row, as a media release
template made before the change would.
"""
from test_paperwork_review import NOW, by_type, on_mongo, request, run_review, template  # noqa: F401

ON = "optional_consents"


async def barn_with_media_release(db, media_status="completed"):
    await db.document_templates.insert_many([template("t-waiver", "general_liability_waiver"),
                                             template("t-media", "media_photo_release")])
    await db.document_requests.insert_many([request("r-waiver", "t-waiver", "general_liability_waiver", "completed"),
                                            request("r-media", "t-media", "media_photo_release", media_status)])


def test_off_the_review_is_exactly_as_before(on_mongo, monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)

    async def scenario(db):
        await barn_with_media_release(db)
        result = await run_review(db)
        assert "optional_items" not in result
        assert set(by_type(result)) == {"general_liability_waiver", "media_photo_release"}
        assert result["summary"]["required"] == 2
    on_mongo(scenario)


def test_on_a_template_stored_with_media_release_required_is_read_as_optional(on_mongo, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db):
        await barn_with_media_release(db, media_status="sent")
        stored = await db.document_templates.find_one({"id": "t-media"}, {"_id": 0})
        assert stored["required_for_roles"] == ["rider", "horse_owner"] and "consent" not in stored
        result = await run_review(db)
        assert set(by_type(result)) == {"general_liability_waiver"}
        assert result["summary"] == {"required": 1, "matched": 1, "gaps": 0, "unsettled": 0, "with_uncertainty": 0}
        [media] = result["optional_items"]
        assert media["document_type"] == "media_photo_release" and media["consent"] == "optional"
        assert (media["finding"], media["reason"]) == ("gap", "request_awaiting_completion")
    on_mongo(scenario)


def test_on_saying_no_to_the_media_release_changes_nothing_that_is_required(on_mongo, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db):
        await barn_with_media_release(db, media_status="declined")
        declined = await run_review(db)
        await db.document_requests.delete_one({"id": "r-media"})
        never_asked = await run_review(db)
        for result in (declined, never_asked):
            result.pop("as_of")
        assert declined["items"] == never_asked["items"]
        assert declined["summary"] == never_asked["summary"] == {
            "required": 1, "matched": 1, "gaps": 0, "unsettled": 0, "with_uncertainty": 0}
        # The waiver request itself was never touched by the media release's outcome.
        waiver = await db.document_requests.find_one({"id": "r-waiver"}, {"_id": 0})
        assert waiver["status"] == waiver["local_status"] == "completed"
        assert [i["reason"] for i in declined["optional_items"]] == ["request_not_completed"]
    on_mongo(scenario)


def test_on_an_optional_type_is_listed_only_where_it_was_asked_or_once_required(on_mongo, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db):
        # Stored for trainers only, and nothing asked of this rider: not listed at all.
        await db.document_templates.insert_one(template("t-media", "media_photo_release",
                                                        required_for_roles=["trainer"]))
        result = await run_review(db)
        assert result["optional_items"] == [] and result["items"] == []
        # Asked of the rider: listed as optional even though the stored row names no rider.
        await db.document_requests.insert_one(request("r-media", "t-media", "media_photo_release", "completed"))
        [media] = (await run_review(db))["optional_items"]
        assert (media["finding"], media["consent"]) == ("match", "optional")
    on_mongo(scenario)
