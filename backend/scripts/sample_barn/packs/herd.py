"""The horses: each one's details, its owner, its stall on the board, its
emergency contact, its turnout group and its feed plan.

Each horse is added by the barn's manager on the app's own form
(``POST /horses``), with the owner the cast names: that person's account
where they sign in, the barn's record of them where they do not. What the
form has no field for is recorded the way the app records it afterwards
(sex, through an identity correction) or is left out and listed as a gap
(markings: no route writes them).

A value the cast leaves open is left open here too. A null age or height is
not sent. Text that reads "(to confirm)" is stored as written, except where
the app's field is not free text.

A horse that lives outdoors (the cast's ``lives_in``) has no stall: none is
sent, it has no entry on the stall board, and it is not dealt into a turnout
group, because it is not turned out from a stall. It has a feed plan and an
emergency contact like any horse. Where it lives is recorded by the
``outdoors`` pack, on the app's own path for that.
"""
from __future__ import annotations

from typing import Any, Dict, List, Tuple

from scripts.sample_barn import layout
from scripts.sample_barn.packs import grounds

NAME = "herd"
ROWS = (1,)
PARTS = ("kept_apart", "special_feed_horse")
PRODUCTION_BRANCHES = ()
SWITCHES = ()
NEEDS = ("people", "grounds")

#: The cast's way of saying a value is not settled yet.
TO_CONFIRM = "(to confirm)"

#: The reason an identity correction gives for a value the add-a-horse form has no field for.
SEX_REASON = "Recorded from the horse's arrival paperwork"

#: Day turnout: out after the morning feed, in at the evening feed.
TURNOUT_SCHEDULE = "day"
TURNOUT_HOURS = ("08:00", "16:00")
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


def turnout_groups(horses) -> Dict[str, List[str]]:
    """Which horses go out together, by paddock: the horses that live in a
    stall, in stall order, dealt across the paddocks in turn. A horse that
    lives outdoors is in no group."""
    order = {stall: index for index, stall in enumerate(layout.stalls())}
    groups: Dict[str, List[str]] = {paddock: [] for paddock in layout.PADDOCKS}
    stalled = [horse for horse in horses if horse.lives_in == layout.STALL]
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


def build(run) -> None:
    cast = run.cast
    keeper = run.driver.as_(run.made["keeper"])
    horses = run.made.setdefault("horses", {})
    groups = turnout_groups(cast.horses)
    paddock_of = {name: paddock for paddock, names in groups.items() for name in names}
    templates = _feed_templates(keeper)

    for index, horse in enumerate(cast.horses):
        ration = index % len(RATIONS)
        stalled = horse.lives_in == layout.STALL
        body: Dict[str, Any] = {"name": horse.name, "owner_id": _owner_id(run, horse),
                                "feed_plan": feed_plan_text(RATIONS[ration])}
        if stalled:
            body.update({"stall": horse.stall, "turnout_group": group_name(paddock_of[horse.name]),
                         "turnout_schedule": TURNOUT_SCHEDULE})
        for field, value in (("barn_name", horse.barn_name), ("breed", horse.breed), ("color", horse.colour),
                             ("discipline", horse.discipline)):
            if value is not None:
                body[field] = value
        if horse.age is not None:
            body["age"] = int(horse.age)
        if horse.height_hh is not None:
            body["height_hands"] = horse.height_hh
        horse_id = horses[horse.name] = keeper.post("/horses", body)["id"]
        run.made.setdefault("herd", {})[horse.name] = {"group": body.get("turnout_group"), "feed_plan": body["feed_plan"]}

        if _settled(horse.sex):
            keeper.post(f"/horses/{horse_id}/corrections", {"reason": SEX_REASON, "updates": {"sex": horse.sex}})
        else:
            run.note("A horse whose sex the cast leaves open has none recorded.")
        if _settled(horse.markings):
            run.note("Markings are not recorded: the app has no route that writes a horse's markings.")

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

        for meal in MEALS:
            keeper.put(f"/horses/{horse_id}/feed/{templates[ration][meal]}", {"on": True})

    for paddock, names in groups.items():
        keeper.post("/feature-modules/pasture-schedule/records", {"data": {
            "pasture": paddock, "group_name": group_name(paddock), "horse_names": ", ".join(names),
            "start_time": TURNOUT_HOURS[0], "end_time": TURNOUT_HOURS[1], "status": TURNOUT_STATUS}})
