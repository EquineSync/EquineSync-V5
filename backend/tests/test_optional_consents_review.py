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
        # Never a "gap": not giving an optional consent is a choice, not something owed.
        assert "finding" not in media
        assert (media["state"], media["reason"]) == ("awaiting", "request_awaiting_completion")
    on_mongo(scenario)


def test_on_saying_no_to_the_media_release_changes_nothing_that_is_required(on_mongo, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db):
        await barn_with_media_release(db, media_status="declined")
        declined = await run_review(db)
        await db.document_requests.update_one({"id": "r-media"}, {"$set": {"status": "completed",
                                                                           "local_status": "completed"}})
        given = await run_review(db)
        await db.document_requests.delete_one({"id": "r-media"})
        never_asked = await run_review(db)
        # Everything but the optional list itself is the same whether it was declined, given or never asked.
        rest = [{k: v for k, v in r.items() if k not in ("as_of", "optional_items")}
                for r in (declined, given, never_asked)]
        assert rest[0] == rest[1] == rest[2]
        assert declined["summary"] == {"required": 1, "matched": 1, "gaps": 0, "unsettled": 0, "with_uncertainty": 0}
        assert [(i["state"], i["reason"]) for i in declined["optional_items"]] == [
            ("not_given", "request_not_completed")]
        assert [i["state"] for i in given["optional_items"]] == ["given"]
        assert never_asked["optional_items"] == []
    on_mongo(scenario)


def test_on_an_optional_type_is_listed_only_where_it_was_asked(on_mongo, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db):
        # Stored as required of riders before the change, and nothing asked of this rider: not listed at all. The
        # stored roles decide nothing.
        await db.document_templates.insert_one(template("t-media", "media_photo_release"))
        result = await run_review(db)
        assert result["optional_items"] == [] and result["items"] == []
        # Asked of the rider: listed as optional and given; still nothing is counted as required or matched.
        await db.document_requests.insert_one(request("r-media", "t-media", "media_photo_release", "completed"))
        result = await run_review(db)
        [media] = result["optional_items"]
        assert (media["state"], media["consent"]) == ("given", "optional")
        assert result["items"] == [] and result["summary"] == {
            "required": 0, "matched": 0, "gaps": 0, "unsettled": 0, "with_uncertainty": 0}
    on_mongo(scenario)


# Each way an optional consent can stand, in its own words. Fixed dates against NOW (25 Oct 2026); no clock reads.
STATE_CASES = [
    ("lapsed: given more than the template's term ago",
     [template("t-m", "media_photo_release", expires_after_days=365)],
     [request("r-m", "t-m", "media_photo_release", "completed", provider_status_changed_at="2025-09-01T00:00:00Z")],
     "lapsed", "completed_request_older_than_template_term"),
    ("lapsed: given only on a version since replaced",
     [template("t-m1", "media_photo_release", status="retired"), template("t-m2", "media_photo_release", version=2)],
     [request("r-m", "t-m1", "media_photo_release", "completed")], "lapsed", "completed_only_on_superseded_version"),
    ("awaiting: an open request past its own expiry date", [template("t-m", "media_photo_release")],
     [request("r-m", "t-m", "media_photo_release", "sent", expires_at="2026-10-01T00:00:00+00:00")],
     "awaiting", "request_past_its_expiry_date"),
    ("awaiting: an open request on a version since replaced",
     [template("t-m1", "media_photo_release", status="retired"), template("t-m2", "media_photo_release", version=2)],
     [request("r-m", "t-m1", "media_photo_release", "sent")], "awaiting", "no_request"),
    ("not_given: a request on a version since replaced that ended",
     [template("t-m1", "media_photo_release", status="retired"), template("t-m2", "media_photo_release", version=2)],
     [request("r-m", "t-m1", "media_photo_release", "voided")], "not_given", "no_request"),
    ("unsettled: given on a template whose version is unknown", [template("t-m", "media_photo_release", version=2)],
     [request("r-m", "t-gone", "media_photo_release", "completed")], "unsettled",
     "completed_on_template_of_unknown_version"),
]


def test_on_each_way_an_optional_consent_stands_has_its_own_word(on_mongo, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db):
        for label, templates, requests, state, reason in STATE_CASES:
            await db.document_templates.delete_many({})
            await db.document_requests.delete_many({})
            await db.document_templates.insert_many([dict(t) for t in templates])
            await db.document_requests.insert_many([dict(r) for r in requests])
            result = await run_review(db)
            [media] = result["optional_items"]
            assert (media["state"], media["reason"]) == (state, reason), label
            assert result["items"] == [] and result["summary"]["required"] == 0, label
    on_mongo(scenario)
