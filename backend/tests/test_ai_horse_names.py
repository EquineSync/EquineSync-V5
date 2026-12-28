"""A horse's name that shares a word with a young rider's (core/ai_minor_names.horse_name_sent).

What is sent says "the horse", whole, in every lane that names the horse; the reader's own screen shows the real name.
Actual routes and parser with the lanes' own in-memory setups; no provider, network or Mongo."""
from datetime import datetime, timezone
import json

import pytest

import test_ai_care_checklists as care
import test_ai_day_plan as day_plan
import test_ai_equipment_comparison as equipment
import test_ai_horse_week as horse_week
import test_ai_incident_draft as incident
import test_ai_lesson_prep as lesson_prep
import test_ai_owner_message as owner_message
import test_ai_owner_update_draft as owner_update
import test_ai_practice_checklist as practice
import test_ai_shift_changes as shift_changes
import test_ai_training_log as training_log
from core.ai_minor_names import horse_name_sent, redactor
from test_ai_care_checklists import environment  # noqa: F401  (autouse key setup)

SHARED = "Lucky Juniper Star"  # one word of it is a young rider's name
PLAIN = "Copper Penny"
RIDER = {"id": "r-young", "barn_id": "barn", "full_name": "Juniper Lane", "age": 11}


def row(sent, source_id):
    return next(source for source in sent["sources"] if source["id"] == source_id)


def scope_name(sent):
    return [sent["scope"]["horse"]]


def horse_field(sent):
    return [sent["horse"]]


def lesson_prep_names(sent):
    return [sent["scope"]["horse"], row(sent, "lesson:l1")["values"]["horse"],
            row(sent, "stall_rest:sr1")["label"].removeprefix("Stall rest: "),
            row(sent, "horse_lesson:other")["label"].removesuffix("'s lesson 2026-10-28")]


def day_plan_names(sent):
    rest = row(sent, "stall_rest:s1")
    return [*row(sent, "task:t-late")["values"]["horses"], *row(sent, "miss:m1")["values"]["horses"],
            rest["values"]["horse"], rest["label"].removeprefix("Stall rest: ")]


def shift_changes_names(sent):
    change, edit, meal = (row(sent, key) for key in ("care_plan_change:c1", "profile_edit:a1", "meal:l1"))
    return [change["values"]["horse"], edit["values"]["horse"], meal["values"]["horse"],
            change["label"].removeprefix("Care plan change: ").removesuffix(", feeding"),
            edit["label"].removeprefix("feeding fields edited: "), meal["label"].removeprefix("Meal on: ")]


# lane: (its tests' module, its switch, the subject it asks about, where what it sends names the horse)
SUMMARIES = {
    "horse-week": (horse_week, "assistant_horse_week", "h1", scope_name),
    "owner-update": (owner_update, "assistant_owner_update", "h1", scope_name),
    "lesson-prep": (lesson_prep, "assistant_lesson_prep", "l1", lesson_prep_names),
    "practice-checklist": (practice, "assistant_practice_checklist", "l1",
                           lambda sent: [row(sent, "lesson:l1")["values"]["horse"]]),
    "day-plan": (day_plan, "assistant_day_plan", None, day_plan_names),
    "shift-changes": (shift_changes, "assistant_shift_changes", None, shift_changes_names),
}
DRAFTS = {
    "training-log": (training_log, "assistant_training_log", horse_field),
    "owner-message": (owner_message, "assistant_owner_message", horse_field),
    "incident-draft": (incident, "assistant_incident_draft", horse_field),
    "care-checklist": (care, "", lambda sent: [sent["horse_context"]["name"]]),
    "equipment-comparison": (equipment, "", lambda sent: [sent["horse"]["name"]]),
}
LANES = [*SUMMARIES, *DRAFTS]


def open_lane(monkeypatch, lane, horse):
    """The lane switched on, its horse called ``horse`` and the young rider in the barn: (module, db, extractor, client)."""
    module, feature = (SUMMARIES.get(lane) or DRAFTS[lane])[:2]
    monkeypatch.setenv("AI_FEATURES", feature)
    monkeypatch.setenv("TRAINING_FEATURES", "practice")
    monkeypatch.setenv("FACILITY_FEATURES", "equipment_comparison,tack_setups")
    db, *_, extractor, client = module.setup()
    db.horses.rows[0].update(name=horse, barn_name=None)
    db.riders.rows.append(dict(RIDER))
    return module, db, extractor, client


def context(client, lane):
    module, _, subject, _ = SUMMARIES[lane]
    got = client.get(module.ROOT + "/context", params={"subject": subject} if subject else {})
    assert got.status_code == 200, got.text
    return got.json()


def send(monkeypatch, lane, horse, **draft):
    """What the lane sends to the provider about a horse called ``horse``, and the horse names in it."""
    module, _, extractor, client = open_lane(monkeypatch, lane, horse)
    if lane in SUMMARIES:
        subject = SUMMARIES[lane][2]
        made = client.post(module.ROOT + "/prepare", json={
            "request_id": "horse-name-1", "source_version": context(client, lane)["source_version"],
            **({"subject": subject} if subject else {})})
        assert made.status_code == 201, made.text
    else:
        module.prepare(client, **draft)
    sent = json.loads(extractor.calls[0]["text"])
    return sent, (SUMMARIES.get(lane) or DRAFTS[lane])[-1](sent)


@pytest.mark.parametrize("lane", LANES)
def test_a_name_with_a_withheld_word_is_sent_whole_as_the_horse(monkeypatch, lane):
    sent, names = send(monkeypatch, lane, SHARED)
    assert set(names) == {"the horse"}
    assert not [word for word in SHARED.split() if word in json.dumps(sent)]


@pytest.mark.parametrize("lane", LANES)
def test_a_name_with_no_withheld_word_is_sent_as_written(monkeypatch, lane):
    _, names = send(monkeypatch, lane, PLAIN)
    assert set(names) == {PLAIN}


@pytest.mark.parametrize("lane", ["horse-week", "lesson-prep"])
@pytest.mark.parametrize("horse", [SHARED, PLAIN], ids=["shared", "plain"])
def test_the_readers_screen_gets_the_real_name(monkeypatch, lane, horse):
    *_, client = open_lane(monkeypatch, lane, horse)
    assert context(client, lane).get("shown") == {"horse": horse}


def test_the_real_name_is_not_kept_with_the_summary(monkeypatch):
    module, db, _, client = open_lane(monkeypatch, "horse-week", SHARED)
    made = client.post(module.ROOT + "/prepare", json={
        "request_id": "horse-name-1", "source_version": context(client, "horse-week")["source_version"], "subject": "h1"})
    assert made.status_code == 201, made.text
    view = client.get(module.ROOT + "/create-receipts/horse-name-1")
    assert view.status_code == 200, view.text
    assert view.json()["original"]["scope"]["horse"] == "the horse"
    assert "Lucky" not in view.text and "Lucky" not in json.dumps(db.ai_draft_jobs.rows, default=str)


def test_a_one_word_horse_name_in_typed_words_is_still_withheld(monkeypatch):
    """Typed words cannot say whether "Juniper" is the horse or the rider, so they read as they did."""
    sent, names = send(monkeypatch, "training-log", "Juniper", words="Juniper did well over the poles.")
    assert sent["words"] == "the rider did well over the poles."
    assert names == ["the horse"]


@pytest.mark.parametrize("typed,sent", [
    (["June", SHARED], ["June", "the horse"]),
    (f"June, {SHARED}", "June, the horse"),
    (f"{SHARED}\nJune", "the horse, June"),
    ("June,Pip", "June,Pip"),  # nothing withheld: as typed
], ids=["list", "commas", "lines", "nothing-withheld"])
def test_a_turnout_plans_list_of_horses_is_checked_name_by_name(monkeypatch, typed, sent):
    _, db, _, client = open_lane(monkeypatch, "shift-changes", PLAIN)
    db.backlog_audit_events.rows[0]["after"]["data"]["horse_names"] = typed
    now = row(context(client, "shift-changes"), "turnout_plan:e1")["values"]["horse_names_now"]
    assert (json.loads(now) if isinstance(typed, list) else now) == sent


def test_a_stall_plans_horse_is_sent_whole_as_the_horse(monkeypatch):
    _, db, _, client = open_lane(monkeypatch, "shift-changes", PLAIN)
    db.backlog_audit_events.rows.append({
        "id": "e-stall", "barn_id": "barn", "module_key": "stall-map", "action": "record_created",
        "created_at": datetime.now(timezone.utc).isoformat(), "actor_role": "barn_manager",
        "after": {"data": {"stall_id": "12", "horse_name": SHARED, "status": "occupied"}}})
    assert row(context(client, "shift-changes"), "turnout_plan:e-stall")["values"]["horse_name_now"] == "the horse"


def test_a_stall_rest_order_that_only_kept_the_horses_name_follows_the_same_rule(monkeypatch):
    _, db, _, client = open_lane(monkeypatch, "day-plan", PLAIN)
    db.stall_rest_orders.rows[0].update(horse_id="gone", horse_name=SHARED)
    assert row(context(client, "day-plan"), "stall_rest:s1")["values"]["horse"] == "the horse"


@pytest.mark.parametrize("name,sent", [
    ("Lucky Juniper Star", "the horse"), ("JUNIPER", "the horse"), ("Lane's Pride", "the horse"),
    ("Junipero", "Junipero"),  # whole words only, as in any text
    ("  Copper  Penny ", "  Copper  Penny "), (None, None),
], ids=["one-word-of-it", "all-of-it", "possessive", "part-of-a-word", "spacing-kept", "no-name"])
def test_a_horses_name_is_kept_as_written_or_replaced_whole(name, sent):
    assert horse_name_sent(name, redactor([RIDER])) == sent


def test_a_long_name_is_checked_before_it_is_shortened():
    clean = redactor([RIDER])
    assert horse_name_sent("Copper " * 30 + "Juniper", clean, 120) == "the horse"
    assert horse_name_sent("Copper " * 30, clean, 120) == ("Copper " * 17).rstrip()
