"""FF-29-R012 PR 3 (COMMS_FEATURES=preference_version_check): while message_corrections is on, an acknowledgment says
which wording it is of. POST /messages/{id}/read without expected_version is refused and records nothing, so a client
that sends none can't acknowledge a correction its reader never saw. With either switch off, the route is as before.

Real MongoDB and the real route, through test_message_corrections' harness (messages sent and corrected for real)."""
import pytest

from test_message_corrections import compose, correct, on_mongo  # noqa: F401

BOTH = "message_corrections,minor_sender_policy,preference_version_check"
REFUSAL = "Say which wording of this message you read, then acknowledge again."


def test_an_acknowledgment_without_the_wording_it_is_of_is_refused_and_records_nothing(on_mongo, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", BOTH)

    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        for body in (None, {}, {"expected_version": None}):
            refused = await as_("owner-1").post(f"/api/messages/{mid}/read", **({"json": body} if body is not None else {}))
            assert refused.status_code == 422, refused.text
            assert refused.json()["detail"] == REFUSAL
        row = await db.messages.find_one({"id": mid})
        assert not row.get("read_by") and not row.get("read")
        # The rule comes after the answers that come first: its sender is told they sent it, and someone who can't
        # read it is told nothing about it.
        own = await as_("trainer-1").post(f"/api/messages/{mid}/read")
        assert own.status_code == 409 and own.json()["detail"] == "You sent this message"
        assert (await as_("owner-2").post(f"/api/messages/{mid}/read")).status_code == 404
        # With the wording it is of, it is recorded as before.
        ok = await as_("owner-1").post(f"/api/messages/{mid}/read", json={"expected_version": 1})
        assert ok.status_code == 200, ok.text
        assert [r["user_id"] for r in ok.json()["read_by"]] == ["owner-1"]
    on_mongo(scenario)


def test_after_a_correction_only_the_current_wording_is_acknowledged(on_mongo, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", BOTH)

    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        assert (await correct(as_("trainer-1"), mid)).status_code == 200
        assert (await as_("owner-1").post(f"/api/messages/{mid}/read")).status_code == 422
        stale = await as_("owner-1").post(f"/api/messages/{mid}/read", json={"expected_version": 1})
        assert stale.status_code == 409
        ok = await as_("owner-1").post(f"/api/messages/{mid}/read", json={"expected_version": 2})
        assert ok.status_code == 200 and [(r["user_id"], r.get("version")) for r in ok.json()["read_by"]] == [("owner-1", 2)]
    on_mongo(scenario)


@pytest.mark.parametrize("switches", ["message_corrections,minor_sender_policy",
                                      "minor_sender_policy,preference_version_check"])
def test_with_either_switch_off_an_acknowledgment_without_a_wording_is_recorded_as_before(on_mongo, monkeypatch, switches):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", switches)

    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        ok = await as_("owner-1").post(f"/api/messages/{mid}/read")
        assert ok.status_code == 200, ok.text
        assert [r["user_id"] for r in ok.json()["read_by"]] == ["owner-1"]
    on_mongo(scenario)
