"""The horses: each one's details, its owner, its stall on the board, its
emergency contact, its turnout group and its feed plan.

Each horse is added by the barn's manager on the app's own form
(``POST /horses``), with the owner the cast names: that person's account
where they sign in, the barn's record of them where they do not. What the
form has no field for is recorded the way the app records it afterwards
(sex, through an identity correction) or is left out and listed as a gap
(markings: no route writes them).

Every horse has an age and a height, and both are sent (``measures`` is the
one place that says how). Text that reads "(to confirm)" is stored as
written, except where the app's field is not free text.

Feed and turnout are the cast's where the cast gives them, and the seed's
own filler where it does not:

* A horse with ``feed`` gets feed templates of its own, one per meal, in the
  file's words. Any other horse gets one of the barn's rations by its place
  in the file.
* A horse with ``turnout`` goes out with the horses that turnout names, at
  the outdoor place it names, by day or by night. Any other stalled horse is
  dealt across the turnout paddocks in turn, by day.

A horse that lives outdoors (the cast's ``lives_in``) has no stall: none is
sent, it has no entry on the stall board, and it is in no turnout group,
because it is not turned out from a stall. It has a feed plan and an
emergency contact like any horse. Where it lives is recorded by the
``outdoors`` pack, on the app's own path for that.

What else some horses carry: ``personality`` and ``nicknames`` have no field
in the app and are a listed gap; ``hooves`` and ``care_quirk`` are used by
later packs: the farrier's visits in the care history, and a staff note on
the horse for the quirk. The run says so for each (``NOT_HELD``,
``NOT_YET``).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Tuple

from scripts.sample_barn import layout
from scripts.sample_barn.packs import grounds

NAME = "herd"
ROWS = (1,)
PRODUCTION_BRANCHES = ()
SWITCHES = ()
NEEDS = ("people", "grounds")

#: The cast's way of saying a value is not settled yet.
TO_CONFIRM = "(to confirm)"

#: What the run says of the fields some horses carry that this pack does not record. Never dropped silently.
NOT_HELD = ("A horse's personality and nicknames are not recorded: the app has one barn name for a horse and no "
            "field for further nicknames or for a personality.")
NOT_YET = ("A horse's hooves (shoes, farrier interval, note) and care quirk are checked and not recorded by the "
           "packs built so far: they are used where the farrier's visits and the horse's staff notes are built.")

#: The reason an identity correction gives for a value the add-a-horse form has no field for.
SEX_REASON = "Recorded from the horse's arrival paperwork"

#: Day turnout: out after the morning feed, in at the evening feed. Night turnout: out after the evening
#: feed, in before the morning feed. The words are the horse route's own (``turnout_schedule``).
TURNOUT_SCHEDULE = "day"
TURNOUT_HOURS = ("08:00", "16:00")
HOURS = {"day": TURNOUT_HOURS, "night": ("18:00", "06:30")}
TURNOUT_STATUS = "planned"

#: The rations the barn feeds, each given morning and evening. A horse gets
#: the one its place in the cast lands on.
RATIONS: Tuple[Dict[str, Any], ...] = (
    {"hay_type": "Timothy", "hay_lbs": 6, "grain_type": "Performance pellet", "grain_lbs": 2,
     "instructions": "Check water buckets"},
    {"hay_type": "Orchard grass", "hay_lbs": 7, "grain_type": "Senior feed", "grain_lbs": 3,
     "instructions": "Soak the grain for ten minutes"},
    {"hay_type": "Timothy and alfalfa mix", "hay_lbs": 5, "grain_type": "Ration balancer", "grain_lbs": 1,
     "instructions": "Slow-feed hay net"},
)
MEALS = ("morning", "evening")


def feed_plan_text(ration: Dict[str, Any]) -> str:
    """The horse's feed plan as one line, from the ration it is on."""
    return (f"{ration['hay_type']} hay {ration['hay_lbs']} lb and {ration['grain_type'].lower()} "
            f"{ration['grain_lbs']} lb, morning and evening. {ration['instructions']}.")


def measures(horse) -> Dict[str, Any]:
    """A horse's age and height as the horse route stores them. This is the
    one place that says how: ``age`` takes the whole years, and
    ``height_hands`` takes the hands notation's own number (15.2 for 15
    hands 2 inches), which the horse's profile prints as written, followed
    by "hh". Nothing is turned into decimal hands or inches."""
    return {"age": horse.age, "height_hands": horse.height_hh}


#: What may close a sentence after its stop: a bracket or a quotation mark.
_CLOSERS = ")]\"'\u2019\u201d"
_OPENING = {")": "(", "]": "["}


def _sentence(text: str) -> str:
    """``text`` as one sentence of a line. The words are the file's and are not changed: a full stop is added
    only where the text does not already end one (with a stop, a question or exclamation mark, or an ellipsis,
    before any closing quotation mark). A stop inside a closing bracket ends the text only where the bracket
    holds the whole text: "(Soaked overnight.)" is a sentence in brackets, while "Hay (approx.)" is a sentence
    that ends in a bracket, and gets its own stop."""
    ended = text.rstrip(_CLOSERS)
    if not ended or ended[-1] not in ".!?\u2026":
        return text + "."
    brackets = [mark for mark in text[len(ended):] if mark in _OPENING]
    return text + "." if brackets and not text.startswith(_OPENING[brackets[-1]]) else text


def own_feed_plan_text(feed) -> str:
    """The feed plan of a horse whose feed the cast gives, as one line in the file's words."""
    # Each sentence is judged on the file's own words, before its label goes in front of them.
    parts = [_sentence(feed.hay), "Morning: " + _sentence(feed.morning), "Evening: " + _sentence(feed.evening)]
    if feed.supplements:
        parts.append("Supplements: " + _sentence(", ".join(feed.supplements)))
    return " ".join(parts)


def own_templates(feed) -> Dict[str, Dict[str, Any]]:
    """The feed templates of a horse whose feed the cast gives, one per
    meal: the hay, what that meal is, and the supplements, each where the
    feed template has a text field for it. No weight is sent: the file
    gives none, and the app then reads the text out as written."""
    supplements = ", ".join(feed.supplements)
    return {meal: {"meal": meal, "hay_type": feed.hay, "grain_type": getattr(feed, meal),
                   **({"supplements": supplements} if supplements else {})} for meal in MEALS}


@dataclass(frozen=True)
class OwnGroup:
    """A turnout group the cast itself gives."""
    label: str
    place: str
    when: str
    names: Tuple[str, ...]


def own_groups(horses) -> List[OwnGroup]:
    """The turnout groups the cast gives: each horse with a ``turnout`` and
    the horses it goes out with, at the outdoor place and time of day it
    names, in the file's order. Two groups at one place and time of day are
    told apart by a number."""
    order = {horse.name: index for index, horse in enumerate(horses)}
    groups: List[OwnGroup] = []
    placed: set = set()
    used: Dict[Tuple[str, str], int] = {}
    for horse in horses:
        if horse.turnout is None or horse.name in placed:
            continue
        names = tuple(sorted({horse.name, *horse.turnout.companions}, key=lambda name: order[name]))
        key = (horse.turnout.place, horse.turnout.when)
        used[key] = used.get(key, 0) + 1
        label = f"{horse.turnout.place} {horse.turnout.when} group" + (f" {used[key]}" if used[key] > 1 else "")
        groups.append(OwnGroup(label=label, place=horse.turnout.place, when=horse.turnout.when, names=names))
        placed.update(names)
    return groups


def turnout_groups(horses) -> Dict[str, List[str]]:
    """Which horses go out together, by paddock, where the cast does not
    say: the horses that live in a stall and have no ``turnout`` of their
    own, in stall order, dealt across the paddocks in turn. A horse that
    lives outdoors is in no group."""
    order = {stall: index for index, stall in enumerate(layout.stalls())}
    groups: Dict[str, List[str]] = {paddock: [] for paddock in layout.PADDOCKS}
    stalled = [horse for horse in horses if horse.lives_in == layout.STALL and horse.turnout is None]
    for index, horse in enumerate(sorted(stalled, key=lambda entry: order[entry.stall])):
        groups[layout.PADDOCKS[index % len(layout.PADDOCKS)]].append(horse.name)
    return {paddock: names for paddock, names in groups.items() if names}


def group_name(paddock: str) -> str:
    return f"{paddock} group"


def _settled(value) -> bool:
    return value is not None and value != TO_CONFIRM


def _owner_id(run, horse) -> str:
    made = run.made
    return made["people"].get(horse.owner) or made["owner_records"][horse.owner]


def _feed_templates(keeper) -> List[Dict[str, str]]:
    """One feed template per ration and meal; returns, per ration, the template id of each meal."""
    by_ration = []
    for ration in RATIONS:
        by_ration.append({meal: keeper.post("/feed-templates", {"meal": meal, **ration})["id"] for meal in MEALS})
    return by_ration


def ration_index(horses, name: str) -> int:
    """Which of the barn's rations a horse without a ``feed`` of its own is on: by its place in the file."""
    return [horse.name for horse in horses].index(name) % len(RATIONS)


def build(run) -> None:
    cast = run.cast
    keeper = run.driver.as_(run.made["keeper"])
    horses = run.made.setdefault("horses", {})
    groups = turnout_groups(cast.horses)
    paddock_of = {name: paddock for paddock, names in groups.items() for name in names}
    given = own_groups(cast.horses)
    group_of = {name: group for group in given for name in group.names}
    templates = _feed_templates(keeper)

    for horse in cast.horses:
        ration = ration_index(cast.horses, horse.name)
        stalled = horse.lives_in == layout.STALL
        body: Dict[str, Any] = {"name": horse.name, "owner_id": _owner_id(run, horse), **measures(horse),
                                "feed_plan": (own_feed_plan_text(horse.feed) if horse.feed
                                              else feed_plan_text(RATIONS[ration]))}
        if stalled and horse.name in group_of:
            body.update({"stall": horse.stall, "turnout_group": group_of[horse.name].label,
                         "turnout_schedule": group_of[horse.name].when})
        elif stalled:
            body.update({"stall": horse.stall, "turnout_group": group_name(paddock_of[horse.name]),
                         "turnout_schedule": TURNOUT_SCHEDULE})
        for field, value in (("barn_name", horse.barn_name), ("breed", horse.breed), ("color", horse.colour),
                             ("discipline", horse.discipline)):
            if value is not None:
                body[field] = value
        horse_id = horses[horse.name] = keeper.post("/horses", body)["id"]

        if _settled(horse.sex):
            keeper.post(f"/horses/{horse_id}/corrections", {"reason": SEX_REASON, "updates": {"sex": horse.sex}})
        else:
            run.note("A horse whose sex the cast leaves open has none recorded.")
        if _settled(horse.markings):
            run.note("Markings are not recorded: the app has no route that writes a horse's markings.")
        if horse.personality or horse.nicknames:
            run.note(NOT_HELD)
        if horse.hooves is not None or horse.care_quirk:
            run.note(NOT_YET)

        if stalled:
            keeper.post("/feature-modules/stall-map/records",
                        grounds.board_entry(horse.stall, horse.name, "occupied"))

        owner = cast.person(horse.owner)
        if owner.phone:
            keeper.post("/feature-modules/emergency-contacts/records", {"data": {
                "person_name": owner.display_name, "relationship": "Owner", "phone": owner.phone,
                "horse_name": horse.name, "priority": 1}})
        else:
            run.note("A horse whose owner has no phone number in the cast has no emergency contact.")

        if horse.feed:
            fed = {meal: keeper.post("/feed-templates", template)["id"]
                   for meal, template in own_templates(horse.feed).items()}
        else:
            fed = templates[ration]
        for meal in MEALS:
            keeper.put(f"/horses/{horse_id}/feed/{fed[meal]}", {"on": True})

    for paddock, names in groups.items():
        keeper.post("/feature-modules/pasture-schedule/records", {"data": {
            "pasture": paddock, "group_name": group_name(paddock), "horse_names": ", ".join(names),
            "start_time": TURNOUT_HOURS[0], "end_time": TURNOUT_HOURS[1], "status": TURNOUT_STATUS}})
    for group in given:
        keeper.post("/feature-modules/pasture-schedule/records", {"data": {
            "pasture": group.place, "group_name": group.label, "horse_names": ", ".join(group.names),
            "start_time": HOURS[group.when][0], "end_time": HOURS[group.when][1], "status": TURNOUT_STATUS}})
