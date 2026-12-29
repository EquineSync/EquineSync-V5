"""A horse's name that shares a word with a young rider's (core/ai_minor_names.horse_name_sent).

What is sent says "the horse", whole, in every lane that names the horse; the reader's own screen shows the real name.
Actual routes and parser with the lanes' own in-memory setups; no provider, network or Mongo."""
import asyncio
from datetime import datetime, timezone
import json
from types import SimpleNamespace

import pytest

import test_ai_care_checklists as care
import test_ai_day_plan as day_plan
import test_ai_equipment_comparison as equipment
import test_ai_horse_week as horse_week
import test_ai_incident_draft as incident
import test_ai_invoice_draft_bridge as invoices
import test_ai_lesson_prep as lesson_prep
import test_ai_owner_message as owner_message
import test_ai_owner_update_draft as owner_update
import test_ai_practice_checklist as practice
import test_ai_shift_briefings as briefings
import test_ai_shift_changes as shift_changes
import test_ai_training_log as training_log
from core.ai_invoice_drafts import board_move_charges, label_sent
from core.ai_minor_names import horse_name_sent, redactor, task_title_sent
from core.assistant import chat
from core.feed_schedule import task_template_doc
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


def test_a_new_name_that_is_sent_the_same_way_is_the_same_summary(monkeypatch):
    """The version covers what is sent. The name for the screen is not in it, or a rename would make a kept summary old."""
    _, db, _, client = open_lane(monkeypatch, "horse-week", SHARED)
    first = context(client, "horse-week")
    db.horses.rows[0]["name"] = "Juniper's Moon"
    second = context(client, "horse-week")
    assert [first["shown"], second["shown"]] == [{"horse": SHARED}, {"horse": "Juniper's Moon"}]
    assert first["source_version"] == second["source_version"]


def feed_title(horse):
    """A meal's task title for a horse, from the code that writes it."""
    return task_template_doc(horse={"id": "h1", "name": horse}, feed_template={"id": "f1", "meal": "AM"}, barn_id="barn",
                             actor_id="manager", dtstart="2026-10-01T07:00:00+00:00")["title"]


@pytest.mark.parametrize("horse,sent", [(SHARED, "the horse"), (PLAIN, PLAIN)], ids=["shared", "plain"])
def test_a_feed_tasks_title_names_the_horse_as_every_other_field_does(monkeypatch, horse, sent):
    title, expected = feed_title(horse), feed_title(sent)
    module, db, _, client = open_lane(monkeypatch, "day-plan", horse)
    next(task for task in db.tasks.rows if task["id"] == "t-late").update(title=title, category="feed")
    db.care_misses.rows[0].update(task_title=title, category="feed")
    plan = context(client, "day-plan")
    late, missed = row(plan, "task:t-late"), row(plan, "miss:m1")
    assert [late["label"], late["values"]["title"], missed["label"]] == [expected, expected, f"Missed: {expected}"]
    _, db, _, client = open_lane(monkeypatch, "lesson-prep", horse)
    db.care_misses.rows[0].update(task_title=title, category="feed")
    assert row(context(client, "lesson-prep"), "miss:m1")["label"] == f"Missed: {expected}"


@pytest.mark.parametrize("horse,sent", [(SHARED, "the horse"), (PLAIN, PLAIN)], ids=["shared", "plain"])
def test_a_shift_briefing_sends_a_feed_task_the_same_way(monkeypatch, horse, sent):
    monkeypatch.setenv("FACILITY_FEATURES", "shift_briefing")
    db, _, extractor, client = briefings.setup()
    db.riders.rows.append(dict(RIDER))
    db.tasks.rows[0].update(title=feed_title(horse), category="feed")
    briefings.prepare(client)
    task = row(json.loads(extractor.calls[0]["text"]), "task:t1")
    assert [task["label"], task["values"]["title"]] == [feed_title(sent)] * 2
    # The reader's own list, before anything is sent, reads the record.
    assert row(client.get(briefings.ROOT + "/context").json(), "task:t1")["label"] == feed_title(horse)


@pytest.mark.parametrize("title,category,sent", [
    (f"Follow-up: Morning feed · {SHARED}", "feed", "Follow-up: Morning feed · the horse"),
    (f"Walk {SHARED}", "exercise", "Walk Lucky the rider Star"),  # typed: as in any text
    (f"Morning feed · {SHARED}", "exercise", "Morning feed · Lucky the rider Star"),
    ("Juniper brings hay", "feed", "the rider brings hay"),
    (None, "feed", None),
], ids=["follow-up", "typed", "another-category", "typed-feed-task", "no-title"])
def test_only_a_title_the_app_wrote_is_read_for_its_horse(title, category, sent):
    assert task_title_sent(title, category, redactor([RIDER])) == sent


@pytest.mark.parametrize("kind,record_id,label,sent", [
    ("recurring_charge", "board-m1", f"Board, {SHARED}", "Board, the horse"),
    ("recurring_charge", "board-m1", f"Board, {PLAIN}", f"Board, {PLAIN}"),
    ("recurring_charge", "board-m1", "Stall and hay for Juniper", "Stall and hay for the rider"),  # reworded since
    ("recurring_charge", "rc1", "Board, hay for Juniper", "Board, hay for the rider"),  # typed: as in any text
    ("training", "board-m1", "Board, hay for Juniper", "Board, hay for the rider"),
], ids=["shared", "plain", "reworded", "typed", "another-kind"])
def test_only_a_board_moves_own_charge_is_read_for_its_horse(kind, record_id, label, sent):
    assert label_sent({"kind": kind, "id": record_id, "label": label}, redactor([RIDER])) == sent


@pytest.mark.parametrize("now", [SHARED, "Comet"], ids=["same-name", "renamed-since"])
def test_an_invoice_draft_sends_a_board_charge_that_way_and_the_reviewer_reads_the_record(monkeypatch, now):
    async def riders(db, reader):
        return [dict(RIDER)]

    async def prepared():
        case = invoices.BridgeTests()
        await case.asyncSetUp()
        try:
            case.db.horses.rows[0]["name"] = now
            case.db.training.rows = []
            case.db.recurring_charges.rows = [{**case.recurring(), "id": "board-m1", "description": f"Board, {SHARED}"}]
            monkeypatch.setattr(invoices.a, "barn_minor_names", riders)
            kept, _ = await case.prepared()
        finally:
            await case.asyncTearDown()
        return kept, json.loads(case.generations[0]["source_text"])

    kept, sent = asyncio.run(prepared())
    assert sent["sources"][0]["description"] == "Board, the horse"
    assert kept["units"][0]["evidence"]["label"] == f"Board, {SHARED}"


class Moves:
    """board_moves for the bridge's in-memory store, which has no $in."""
    def __init__(self, rows, broken=False):
        self.rows, self.broken, self.reads = rows, broken, []

    def find(self, query, projection=None):
        self.reads.append((query, projection))
        if self.broken:
            raise RuntimeError("board_moves could not be read")
        rest = {key: value for key, value in query.items() if key != "recurring_charge_id"}
        return invoices.Cursor([{"recurring_charge_id": move["recurring_charge_id"]} for move in self.rows
                                if move.get("recurring_charge_id") in query["recurring_charge_id"]["$in"]
                                and invoices.match(move, rest)])


async def draft_of_an_older_board_charge(monkeypatch, moves, ids=("rc-older",)):
    """A draft of "Board, …" charges with these ids, with these board_moves: (the case, its preparation or the error)."""
    async def riders(db, reader):
        return [dict(RIDER)]

    case = invoices.BridgeTests()
    await case.asyncSetUp()
    try:
        case.db.training.rows = []
        case.db.recurring_charges.rows = [{**case.recurring(), "id": i, "description": f"Board, {SHARED}"} for i in ids]
        case.db.collections["board_moves"] = moves
        monkeypatch.setattr(invoices.a, "barn_minor_names", riders)
        try:
            kept, _ = await case.prepared()
        except RuntimeError as error:
            return case, error
        return case, kept
    finally:
        await case.asyncTearDown()


@pytest.mark.parametrize("move,sent", [
    ({"barn_id": "barn", "recurring_charge_id": "rc-older"}, "Board, the horse"),
    (None, "Board, Lucky the rider Star"),
    ({"barn_id": "another-barn", "recurring_charge_id": "rc-older"}, "Board, Lucky the rider Star"),
    ({"barn_id": "barn", "recurring_charge_id": "rc-another"}, "Board, Lucky the rider Star"),
], ids=["its-move-names-it", "no-move", "another-barns-move", "a-move-of-another-charge"])
def test_an_older_board_charge_is_known_by_the_moves_own_record(monkeypatch, move, sent):
    """Board moves before the "board-" ids gave the charge they set up a plain id. The move's record names it."""
    moves = Moves([move] if move else [])
    case, kept = asyncio.run(draft_of_an_older_board_charge(monkeypatch, moves))
    assert json.loads(case.generations[0]["source_text"])["sources"][0]["description"] == sent
    assert kept["units"][0]["evidence"]["label"] == f"Board, {SHARED}"
    assert moves.reads == [({"recurring_charge_id": {"$in": ["rc-older"]}, "barn_id": "barn"},
                            {"_id": 0, "recurring_charge_id": 1})]


def test_a_draft_reads_the_board_moves_once_for_all_its_plain_id_board_charges(monkeypatch):
    moves = Moves([{"barn_id": "barn", "recurring_charge_id": "rc-older"}])
    case, _ = asyncio.run(draft_of_an_older_board_charge(monkeypatch, moves, ("rc-older", "board-m1", "rc-typed")))
    sent = sorted(s["description"] for s in json.loads(case.generations[0]["source_text"])["sources"])
    assert sent == ["Board, Lucky the rider Star", "Board, the horse", "Board, the horse"]
    assert moves.reads == [({"recurring_charge_id": {"$in": ["rc-older", "rc-typed"]}, "barn_id": "barn"},
                            {"_id": 0, "recurring_charge_id": 1})]


def test_a_draft_whose_board_charges_all_have_board_ids_reads_no_board_moves(monkeypatch):
    moves = Moves([])
    case, _ = asyncio.run(draft_of_an_older_board_charge(monkeypatch, moves, ("board-m1",)))
    assert json.loads(case.generations[0]["source_text"])["sources"][0]["description"] == "Board, the horse"
    assert moves.reads == []


def test_a_draft_whose_board_moves_cannot_be_read_sends_and_keeps_nothing(monkeypatch):
    case, error = asyncio.run(draft_of_an_older_board_charge(monkeypatch, Moves([], broken=True)))
    assert isinstance(error, RuntimeError) and str(error) == "board_moves could not be read"
    assert case.generations == [] and case.db.ai_invoice_draft_preparations.rows == []


def test_the_charge_the_board_move_route_sets_up_is_known_by_its_id_and_by_the_move(monkeypatch):
    """Tied to what POST /billing/board-moves writes: the charge it sets up, and the move's record that names it."""
    import test_barn_invoice_payments as payments
    db, _, recurring, stall, _, _, _, _ = payments._board_setup(monkeypatch)
    db.horses.rows[0]["name"] = SHARED
    made = recurring.post("/api/billing/board-moves", json={"horse_id": "horse-1", "to_catalog_item_id": stall["id"]})
    assert made.status_code == 200, made.text
    [charge], [move] = db.recurring_charges.rows, db.board_moves.rows
    assert (charge["description"], move["recurring_charge_id"]) == (f"Board, {SHARED}", charge["id"])
    clean, reader = redactor([RIDER]), payments._admin()
    as_written = {"kind": "recurring_charge", "id": charge["id"], "label": charge["description"]}
    assert label_sent(as_written, clean, asyncio.run(board_move_charges(db, reader, [as_written]))) == "Board, the horse"
    # The same move made before the "board-" ids: a plain id on the charge, named by the move.
    older = {**as_written, "id": "rc-older"}
    move["recurring_charge_id"] = "rc-older"
    assert label_sent(older, clean) == "Board, Lucky the rider Star"
    assert label_sent(older, clean, asyncio.run(board_move_charges(db, reader, [older]))) == "Board, the horse"


@pytest.mark.parametrize("horse,sent", [(SHARED, "the horse"), (PLAIN, PLAIN)], ids=["shared", "plain"])
def test_a_lookups_horse_name_is_sent_the_same_way(horse, sent):
    """The in-app AI assistant's lookups come back as rows with a horse_name field."""
    async def call(name, arguments):
        return SimpleNamespace(ok=True, withheld=0, truncated=False,
                               data=[{"id": "l1", "horse_name": horse, "outcome": "Juniper rode well"}])
    block = SimpleNamespace(id="use-1", name="lessons_on_day", input={"day": "2026-10-01"})
    result, *_ = asyncio.run(chat._call(SimpleNamespace(call=call), block, redactor([RIDER])))
    assert json.loads(result["content"])["data"] == [{"id": "l1", "horse_name": sent, "outcome": "the rider rode well"}]


def test_a_one_word_horse_name_in_typed_words_is_still_withheld(monkeypatch):
    """Typed words cannot say whether "Juniper" is the horse or the rider, so they read as they did."""
    sent, names = send(monkeypatch, "training-log", "Juniper", words="Juniper did well over the poles.")
    assert sent["words"] == "the rider did well over the poles."
    assert names == ["the horse"]


@pytest.mark.parametrize("typed,sent", [
    (["June", SHARED], ["June", "the horse"]),
    (f"June, {SHARED}", "June, the horse"),
    (f"{SHARED.lower()}\nJune", "the horse, June"),
    ("June,Pip", "June,Pip"),  # nothing withheld: as typed
    ("All geldings, not Juniper", "All geldings, not the rider"),  # not a horse's name: typed words, as in any text
    (f"{SHARED}, not Juniper", "the horse, not the rider"),
], ids=["list", "commas", "lines", "nothing-withheld", "words-about-the-list", "both"])
def test_a_turnout_plans_list_of_horses_is_checked_name_by_name(monkeypatch, typed, sent):
    _, db, _, client = open_lane(monkeypatch, "shift-changes", SHARED)
    db.backlog_audit_events.rows[0]["after"]["data"]["horse_names"] = typed
    now = row(context(client, "shift-changes"), "turnout_plan:e1")["values"]["horse_names_now"]
    assert (json.loads(now) if isinstance(typed, list) else now) == sent


@pytest.mark.parametrize("action,before,after", [
    ("record_updated", {"horse_names": f"{SHARED}, June"}, {"horse_names": "June"}),
    ("record_archived", {"horse_names": f"{SHARED}, June"}, {"horse_names": f"{SHARED}, June"}),
], ids=["changed", "ended"])
def test_an_earlier_typed_turnout_list_follows_the_same_rule(monkeypatch, action, before, after):
    _, db, _, client = open_lane(monkeypatch, "shift-changes", SHARED)
    db.backlog_audit_events.rows[0].update(action=action, before={"data": {"pasture": "North", **before}},
                                           after={"data": {"pasture": "North", **after}})
    assert row(context(client, "shift-changes"), "turnout_plan:e1")["values"].get("horse_names_before") == "the horse, June"


@pytest.mark.parametrize("change,sent", [
    ({"name": "Papers Only", "barn_name": SHARED}, "the horse, June"),
    ({"name": SHARED, "barn_id": "elsewhere"}, "Lucky  the rider Star, June"),
], ids=["its-barn-name", "another-barns-horse"])
def test_a_typed_turnout_list_is_matched_to_this_barns_horses(monkeypatch, change, sent):
    _, db, _, client = open_lane(monkeypatch, "shift-changes", PLAIN)
    db.horses.rows.append({"id": "h-more", "barn_id": "barn", **change})
    db.backlog_audit_events.rows[0]["after"]["data"]["horse_names"] = "Lucky  Juniper Star, June"  # spaced as someone typed it
    assert row(context(client, "shift-changes"), "turnout_plan:e1")["values"]["horse_names_now"] == sent


HELD = {"data": {"stall_id": "12", "horse_name": SHARED, "status": "occupied"}}


@pytest.mark.parametrize("action,before,after,field", [
    ("record_created", None, HELD, "horse_name_now"),
    ("record_updated", HELD, {"data": {**HELD["data"], "horse_name": PLAIN}}, "horse_name_before"),
    ("record_archived", HELD, HELD, "horse_name_before"),
], ids=["added", "changed", "ended"])
def test_a_stall_plans_horse_is_sent_whole_as_the_horse(monkeypatch, action, before, after, field):
    _, db, _, client = open_lane(monkeypatch, "shift-changes", PLAIN)
    db.backlog_audit_events.rows.append({
        "id": "e-stall", "barn_id": "barn", "module_key": "stall-map", "action": action,
        "created_at": datetime.now(timezone.utc).isoformat(), "actor_role": "barn_manager",
        **({"before": before} if before else {}), "after": after})
    assert row(context(client, "shift-changes"), "turnout_plan:e-stall")["values"].get(field) == "the horse"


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
