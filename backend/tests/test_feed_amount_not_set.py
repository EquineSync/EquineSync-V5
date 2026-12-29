"""FF-05-R002-A, words approved 27 Dec (card Q28): a missing feed amount is never stored or shown as 0.

A named feed with no amount is stored as not set and reads "amount not set"; an amount given must be more than 0;
a meal saved with 0 before this change also reads "amount not set". Runs on the import test's in-memory fake of the
collections, so it needs no Mongo.
"""
from __future__ import annotations

import asyncio
import os
from copy import deepcopy
from types import SimpleNamespace

import pytest

os.environ.setdefault("MONGO_URL", "mongodb" + "://127.0.0.1:27017/?serverSelectionTimeoutMS=3000")
os.environ.setdefault("DB_NAME", "test_database")

from core import care_instruction_versions as w1  # noqa: E402
from core.feed_schedule import ration_text, set_amount  # noqa: E402
from routes.onboarding import FeedTemplateIn  # noqa: E402
from test_csv_import_expansion import FakeDb, _app, _commit, _matches, _preview  # noqa: E402

A3 = "{} must be more than 0. Leave it blank if you don't know the amount yet."
A4 = "{} type is given but its amount is blank. The meal will say “amount not set” until a barn manager adds it."
A5 = "{} amount must be more than 0, or blank if not known."


# ---------------------------------------------------------------- the ration line (A6)

@pytest.mark.parametrize("amount", [None, 0, 0.0, -2], ids=["blank", "zero", "zero_float", "minus2"])
def test_a_named_hay_with_no_amount_reads_amount_not_set(amount):
    assert ration_text({"hay_type": "Timothy", "hay_lbs": amount}) == "Timothy, amount not set"


def test_the_ration_line_names_each_feed_with_its_amount_or_says_it_is_not_set():
    meal = {"hay_type": "Timothy", "hay_lbs": None, "grain_type": "sweet feed", "grain_lbs": 3, "supplements": "biotin"}
    assert ration_text(meal) == "Timothy, amount not set, 3 lb sweet feed, biotin"
    assert ration_text({"hay_type": "Timothy", "hay_lbs": 6.5, "grain_type": None, "grain_lbs": 2}) == "6.5 lb Timothy, 2 lb grain"
    assert ration_text({"hay_type": None, "hay_lbs": 0, "grain_type": None, "grain_lbs": 0}) == ""   # nothing named, nothing fed


@pytest.mark.parametrize("value", [None, 0, -1, float("inf"), float("nan"), True, "5"],
                         ids=["blank", "zero", "minus1", "inf", "nan", "true", "text"])
def test_only_a_finite_number_above_0_is_a_set_amount(value):
    assert set_amount(value) is None


def test_a_set_amount_is_returned_as_given():
    assert (set_amount(5), set_amount(0.25)) == (5, 0.25)


# ---------------------------------------------------------------- setup's form (A3)

def test_a_blank_amount_is_not_set_rather_than_0():
    body = FeedTemplateIn(meal="morning", hay_type="Timothy")
    assert (body.hay_lbs, body.grain_lbs) == (None, None)


@pytest.mark.parametrize("field, label", [("hay_lbs", "Hay (lbs)"), ("grain_lbs", "Grain (lbs)")], ids=["hay", "grain"])
@pytest.mark.parametrize("value", [0, -1], ids=["zero", "minus1"])
def test_the_route_refuses_an_amount_of_0_or_less_with_the_approved_words(field, label, value):
    db = FakeDb()
    response = _app(db).post("/feed-templates", json={"meal": "morning", "hay_type": "Timothy", field: value})
    assert response.status_code == 422 and response.json()["detail"] == A3.format(label)
    assert db.feed_templates.rows == []


def test_the_route_stores_a_blank_amount_as_not_set():
    db = FakeDb()
    response = _app(db).post("/feed-templates", json={"meal": "morning", "hay_type": "Timothy", "grain_lbs": 2})
    assert response.status_code == 200, response.text
    stored = db.feed_templates.rows[-1]
    assert (stored["hay_lbs"], stored["grain_lbs"]) == (None, 2)


def _command(client, data, request_id="feed-req-1", base_version="new"):
    return client.post("/onboarding/commands/feed_templates", json={"request_id": request_id, "base_version": base_version, "data": data})


def test_the_setup_command_refuses_0_before_it_claims_a_receipt_so_an_older_app_shows_the_words():
    """An app from before this change sends a typed 0 as 0. It shows the server's message, so that is A3 itself."""
    db = FakeDb()
    response = _command(_app(db), {"meal": "morning", "hay_type": "Timothy", "hay_lbs": 0})
    assert response.status_code == 422
    assert response.json()["detail"] == {"code": "onboarding_command_rejected", "message": A3.format("Hay (lbs)")}
    assert db.feed_templates.rows == [] and db.onboarding_command_receipts.rows == []


def test_the_setup_command_still_needs_the_empty_editor_and_saves_a_blank_amount_as_not_set():
    db = FakeDb()
    client = _app(db)
    stale = _command(client, {"meal": "morning", "hay_type": "Timothy"}, base_version="v1")
    assert stale.status_code == 409 and stale.json()["detail"]["message"] == "This create requires the current empty editor."
    saved = _command(client, {"meal": "morning", "hay_type": "Timothy", "grain_type": "sweet feed", "grain_lbs": 3}, request_id="feed-req-2")
    assert saved.status_code == 200, saved.text
    stored = db.feed_templates.rows[-1]
    assert (stored["hay_type"], stored["hay_lbs"], stored["grain_lbs"]) == ("Timothy", None, 3)


# ---------------------------------------------------------------- spreadsheet import (A4, A5)

def test_a_named_feed_with_a_blank_amount_imports_as_not_set_and_the_preview_says_so():
    db = FakeDb()
    client = _app(db)
    preview = _preview(client, "feed", "meal,hay_type,hay_lbs,grain_type,grain_lbs\nmorning,Timothy,,Sweet feed,\nevening,Orchard,7,,\n")
    reviews = preview["row_reviews"]
    assert [r["status"] for r in reviews] == ["ready", "ready"]   # never "warning": the screen reads that as a duplicate
    assert reviews[0]["messages"] == [A4.format("Hay"), A4.format("Grain")]
    assert reviews[1]["messages"] == []
    _commit(client, "feed_templates", preview["rows"])
    first, second = db.feed_templates.rows
    assert (first["hay_lbs"], first["grain_lbs"]) == (None, None)
    assert (second["hay_lbs"], second["grain_lbs"]) == (7.0, None)


@pytest.mark.parametrize("cell", ["0", "-3", "0.0"], ids=["zero", "minus3", "zero_float"])
def test_an_amount_that_is_not_more_than_0_is_refused(cell):
    db = FakeDb()
    preview = _preview(_app(db), "feed", f"meal,hay_type,hay_lbs,grain_type,grain_lbs\nmorning,Timothy,5,Sweet feed,{cell}\n")
    review = preview["row_reviews"][0]
    assert (review["status"], review["messages"]) == ("error", [A5.format("Grain")])


@pytest.mark.parametrize("cell", ["abc", "inf", "nan"], ids=["text", "inf", "nan"])
def test_an_unreadable_amount_reads_as_none_given_and_is_stored_as_not_set(cell):
    """As before, an unreadable number is read as if none was given; none given is now not set, never 0."""
    db = FakeDb()
    client = _app(db)
    preview = _preview(client, "feed", f"meal,hay_lbs,grain_lbs\nmorning,{cell},2\n")
    assert [r["status"] for r in preview["row_reviews"]] == ["ready"]
    assert _commit(client, "feed_templates", preview["rows"])["created"] == 1
    row = db.feed_templates.rows[-1]
    assert (row["hay_lbs"], row["grain_lbs"]) == (None, 2.0)


def test_a_refused_amount_is_the_only_message_on_its_row():
    """An error row is not imported, so it never says what the imported meal will read."""
    db = FakeDb()
    preview = _preview(_app(db), "feed", "meal,hay_type,hay_lbs,grain_type,grain_lbs\nmorning,Timothy,,Sweet feed,0\n")
    assert preview["row_reviews"][0]["messages"] == [A5.format("Grain")]


def test_a_blank_amount_on_a_duplicate_meal_keeps_both_notes():
    db = FakeDb()
    db.feed_templates.rows.append({"id": "f0", "barn_id": "barn_a", "meal": "morning", "hay_type": "Timothy", "grain_type": None})
    preview = _preview(_app(db), "feed", "meal,hay_type,hay_lbs\nmorning,Timothy,\n")
    review = preview["row_reviews"][0]
    assert review["status"] == "warning" and review["messages"][0] == A4.format("Hay") and len(review["messages"]) == 2


# ---------------------------------------------------------------- a hay instruction on a meal saved now

class _Found:
    def __init__(self, rows):
        self.rows = rows

    def limit(self, n):
        return _Found(self.rows[:n])

    async def to_list(self, length):
        return deepcopy(self.rows[:length])


class _Saved:
    """The two reads the hay instruction's source check makes, over what the setup command saved."""

    def __init__(self, db):
        self.db = db

    def __getitem__(self, name):
        rows = getattr(self.db, name).rows
        return SimpleNamespace(find=lambda query, session=None: _Found([r for r in rows if _matches(r, query)]))


def _hay_source(db, data):
    """The source a hay instruction would be made from, or {"held": reason}."""
    db.feed_templates.rows[-1].setdefault("_id", "physical-meal-1")   # as Mongo gives every row it inserts
    try:
        return asyncio.run(w1.resolve_confirmed_hay_source(
            _Saved(db), barn_id="barn_a", meal_id=db.feed_templates.rows[-1]["id"],
            reference={"actor_id": "u_admin", "request_id": "feed-req-1", "base_version": "new"},
            original_input=data, session=None))
    except w1.CareAssignmentHeld as held:
        return {"held": str(held)}


HAY_ONLY = {"meal": "morning", "hay_type": "Timothy", "hay_lbs": 5}


def test_a_hay_only_meal_saved_with_its_grain_left_out_can_have_a_hay_instruction():
    """Setup stores the grain amount it was not sent as not set; the hay instruction still knows that save."""
    db = FakeDb()
    assert _command(_app(db), HAY_ONLY).status_code == 200
    assert db.feed_templates.rows[-1]["grain_lbs"] is None
    source = _hay_source(db, HAY_ONLY)
    assert source.get("held") is None
    assert (source["content"]["hay_lbs"], source["content"]["grain_lbs"]) == (5, 0)   # its content is as before


def test_a_meal_stored_before_this_change_with_its_grain_as_0_still_can():
    db = FakeDb()
    assert _command(_app(db), HAY_ONLY).status_code == 200
    db.feed_templates.rows[-1]["grain_lbs"] = 0   # as setup stored an amount it was not sent, before 27 Dec 2026
    source = _hay_source(db, HAY_ONLY)
    assert source.get("held") is None and source["content"]["grain_lbs"] == 0


@pytest.mark.parametrize("stored", [None, 0], ids=["saved_now", "saved_before"])
def test_a_meal_saved_with_its_hay_amount_left_out_is_never_a_hay_source(stored):
    db = FakeDb()
    left_out = {"meal": "morning", "hay_type": "Timothy"}
    assert _command(_app(db), left_out).status_code == 200
    db.feed_templates.rows[-1]["hay_lbs"] = stored   # None as setup stores it now, 0 as it did before 27 Dec 2026
    assert _hay_source(db, left_out) == {"held": "outside_explicit_hay_subset"}


def test_a_grain_amount_stored_after_a_save_that_left_it_out_is_not_that_save():
    db = FakeDb()
    assert _command(_app(db), HAY_ONLY).status_code == 200
    db.feed_templates.rows[-1]["grain_lbs"] = 3   # changed after the save, which left the grain amount out
    assert _hay_source(db, HAY_ONLY) == {"held": "producer_save_or_content_unconfirmed"}


def test_an_amount_the_save_was_sent_must_still_be_the_one_stored():
    db = FakeDb()
    sent = {**HAY_ONLY, "grain_lbs": None}
    assert _command(_app(db), sent).status_code == 200
    source = _hay_source(db, sent)
    assert source.get("held") is None and source["content"]["grain_lbs"] is None
    db.feed_templates.rows[-1]["grain_lbs"] = 0   # changed after the save it was sent with
    assert _hay_source(db, sent) == {"held": "producer_save_or_content_unconfirmed"}
