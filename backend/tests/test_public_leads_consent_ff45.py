"""FF-45-R004: a website lead's note says which consent wording the visitor agreed
to, the server's time of the post, and the page the form was on. Nothing else new
goes to Attio, and an existing company's stage is never set by a form post.

Attio is the mock transport from test_public_leads; the outbox is real MongoDB.
"""
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from core import attio_leads
from routes import public_leads
from test_public_leads import LEAD, aged_token, make_due, world  # noqa: F401  (world is a fixture)

FORM = Path(__file__).resolve().parents[2] / "frontend" / "src" / "components" / "LeadForm.jsx"
AT = datetime(2026, 12, 24, 9, 30, 15, tzinfo=timezone.utc)
FIRST = "These details were typed on the website and have not been verified."


def _post(api, **change):
    return api.post("/api/public/leads", json={**LEAD, "form_token": aged_token(), **change})


def _head(note):
    return note["content"].split("\n")[:4]


def test_the_note_says_the_wording_the_time_and_the_page_under_the_unverified_line(world, monkeypatch):
    monkeypatch.setattr(attio_leads, "_now", lambda: AT)

    async def scenario(db, api, attio):
        r = await _post(api, consent_version="1", source_page="/pricing")
        assert r.status_code == 200 and r.json() == {"received": True}
        [note] = attio.notes
        assert _head(note) == [FIRST, "Consent: yes, 2026-12-24 09:30 UTC, consent wording 1",
                               "Source: website lead form, page /pricing", ""]
    world(scenario)


def test_a_held_lead_keeps_the_time_of_the_post_not_the_time_attio_was_reached(world, monkeypatch):
    monkeypatch.setattr(attio_leads, "_now", lambda: AT)

    async def scenario(db, api, attio):
        attio.fail_on = "/notes"
        await _post(api, consent_version="1", source_page="/")
        [held] = await db[attio_leads.OUTBOX].find({}).to_list(5)
        assert {k: held["lead"][k] for k in ("consent_version", "consent_at", "source_page")} == {
            "consent_version": "1", "consent_at": "2026-12-24 09:30 UTC", "source_page": "/"}
        attio.fail_on = None
        await make_due(db)
        monkeypatch.setattr(attio_leads, "_now", lambda: datetime(2026, 12, 25, 18, 0, tzinfo=timezone.utc))
        assert await attio_leads.flush(db, force=True) == 1
        [note] = attio.notes
        assert _head(note)[1] == "Consent: yes, 2026-12-24 09:30 UTC, consent wording 1"
    world(scenario)


def test_the_lead_is_these_keys_and_attio_is_sent_nothing_new_but_the_note(world, monkeypatch):
    monkeypatch.setattr(attio_leads, "_now", lambda: AT)
    seen = {}
    real = attio_leads.post_lead

    async def spy(lead, **kwargs):
        seen["lead"] = dict(lead)
        return await real(lead, **kwargs)
    monkeypatch.setattr(attio_leads, "post_lead", spy)

    async def scenario(db, api, attio):
        await _post(api, consent_version="1", source_page="/pricing")
        assert seen["lead"] == {"name": "Dana Rivers", "email": "dana@example.com", "phone": None,
                                "barn_name": "Rivers Farm", "role": "barn_owner_or_manager", "horse_count": 24,
                                "message": "Twenty stalls, two trainers.", "consent_version": "1",
                                "consent_at": "2026-12-24 09:30 UTC", "source_page": "/pricing"}
        sent = {(m, p): body for m, p, _, _, body in attio.calls}
        assert set(sent["PUT", "/v2/objects/people/records"]["data"]["values"]) == {"email_addresses"}
        assert set(sent["PATCH", "/v2/objects/people/records/rec-1"]["data"]["values"]) == {"name"}
        assert set(sent["POST", "/v2/objects/companies/records"]["data"]["values"]) == {"name", "team"}
        assert set(sent["POST", "/v2/notes"]["data"]) == {
            "parent_object", "parent_record_id", "title", "format", "content"}
        # No stage: the list's default applies to a new company, and a stage set by hand in Attio is never reset.
        assert sent["PUT", "/v2/lists/leads/entries"]["data"]["entry_values"] == {}
    world(scenario)


def test_a_page_opened_before_versions_is_accepted_as_the_first_wording(world, monkeypatch):
    monkeypatch.setattr(attio_leads, "_now", lambda: AT)

    async def scenario(db, api, attio):
        r = await _post(api)
        assert r.status_code == 200 and r.json() == {"received": True}
        [note] = attio.notes
        assert _head(note)[1:3] == ["Consent: yes, 2026-12-24 09:30 UTC, consent wording 1",
                                    "Source: website lead form, page not recorded"]
    world(scenario)


def test_a_wording_this_server_does_not_know_is_refused_in_a_sentence_and_nothing_is_sent_or_kept(world):
    async def scenario(db, api, attio):
        r = await _post(api, consent_version="99", source_page="/")
        assert r.status_code == 409
        assert r.json()["detail"] == {"code": "consent_wording_changed",
                                      "message": "This form has changed since the page opened. "
                                                 "Please reload the page and send it again."}
        assert attio.calls == [] and await db[attio_leads.OUTBOX].count_documents({}) == 0
    world(scenario)


def test_a_bot_with_an_unknown_wording_still_gets_the_same_answer(world):
    async def scenario(db, api, attio):
        for change in ({"company_website": "spam.example"}, {"form_token": "forged.0"}):
            r = await _post(api, consent_version="99", **change)
            assert r.status_code == 200 and r.json() == {"received": True}
        assert attio.calls == []
    world(scenario)


@pytest.mark.parametrize("path, recorded", [
    ("/", "/"), ("/pricing", "/pricing"), ("/pricing/", "/pricing"), ("/pricing?plan=barn", "/pricing"),
    ("/#demo", "/"), ("/for/barns", "other"), ("https://elsewhere.example/", "other"), (None, "not recorded")])
def test_the_page_is_one_of_the_two_that_show_the_form_or_other(path, recorded):
    assert public_leads.source_page(path) == recorded


def test_the_form_offers_the_wordings_this_server_knows(world):
    async def scenario(db, api, attio):
        body = (await api.get("/api/public/lead-form")).json()
        assert body.get("consent_versions") == list(public_leads.CONSENT_VERSIONS)
    world(scenario)


def test_the_forms_wording_and_version_are_the_last_known_pair():
    """New words on the form need a new version, added after the old ones, which stay."""
    text = FORM.read_text(encoding="utf-8")
    [version] = re.findall(r'^export const CONSENT_VERSION = "([^"]+)";$', text, re.M)
    [words] = re.findall(r'^export const CONSENT_WORDS = "([^"]+)";$', text, re.M)
    known = list(public_leads.CONSENT_VERSIONS.items())
    assert known[-1] == (version, words)
    assert known[0][0] == "1"   # a page older than versions showed the first wording
