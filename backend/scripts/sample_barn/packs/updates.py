"""The owner update feed: what the barn tells each owner about their horse.

Every update is written by the barn's manager on the app's own form
(``POST /owner-updates``) and published (``POST /owner-updates/{id}/publish``),
so the owner's feed is the app's own read of published updates. One update
is marked sensitive. The app does not let a sensitive update be published by
its author: it is sent for review (``POST /owner-updates/{id}/submit``) and
waits there, held, which is the state the feed is meant to show.

How many updates a horse gets depends on the cast alone: each owner's feed
holds at least ``FEED_MINIMUM`` across that owner's horses. A horse the barn
itself owns has no owner to tell, and gets none.

An update says only what the barn's own records say: the horse's turnout
group and feed plan (the herd pack) and its farrier dates (the history
pack). The app dates an update when it is published and has no field for an
earlier day, so every update carries the day the seed ran.
"""
from __future__ import annotations

from typing import Any, Dict, List, Tuple

from scripts.sample_barn import screens

NAME = "updates"
ROWS = (2,)
PARTS = ("held_update_horse",)
PRODUCTION_BRANCHES = ()
SWITCHES = ()
NEEDS = ("people", "herd", "history")

#: An owner's feed holds at least this many updates, across their horses.
FEED_MINIMUM = screens.FEED_MINIMUM
#: A horse gets at least this many.
HORSE_MINIMUM = 4

#: What the barn writes, oldest first. ``{name}`` is what the barn calls the
#: horse; the other words come from the barn's own records of it.
UPDATES: Tuple[Tuple[str, str], ...] = (
    ("routine", "{name} went out with the {group} this morning and came back in relaxed. Both meals eaten up."),
    ("wellness", "Weekly check on {name}: bright eyes, good appetite, legs cool and tight. Weight is holding steady."),
    ("routine", "The farrier saw {name} on {last_farrier}. Stood quietly, and the feet look good. "
                "The next visit is booked for {next_farrier}."),
    ("routine", "{name} had a thorough groom today: curry, brush and feet picked out. The coat is looking glossy."),
    ("routine", "Deep clean of {name}'s stall today, with fresh bedding and the water buckets scrubbed."),
    ("wellness", "{name} finished all the hay overnight and is drinking well. No change to the feed plan: {feed_plan}"),
    ("routine", "Turnout for {name}: out with the {group} after breakfast, in before the evening feed."),
    ("wellness", "{name} was a little fresh coming in from the paddock today, then settled as soon as the hay went in."),
    ("routine", "Feet picked out and legs checked after turnout. Nothing to report for {name}."),
    ("recap", "This week for {name}: turnout every day, two grooming sessions and a clean bill from the daily checks."),
    ("routine", "{name} was first to the gate at bringing-in time and walked in politely."),
    ("wellness", "Quiet day for {name}: ate well, drank well and dozed in the sun at the back of the paddock."),
)

#: The update that is held. A scrape is the barn's to describe carefully, so it goes to review first.
HELD_KIND = "incident"
HELD_BODY = ("{name} came in from turnout with a small scrape on the near hind. Cleaned and dressed, and sound at "
             "the walk. We will keep an eye on it and ask the vet to look at the next visit.")


def day_words(day) -> str:
    """A date as the barn would write it: 3 December."""
    return f"{day.day} {day:%B}"


def how_many(cast, horse, barn_owner_key: str) -> int:
    """How many updates ``horse`` gets: enough that its owner's feed reaches
    the minimum, and none for a horse the barn itself owns."""
    if horse.owner == barn_owner_key:
        return 0
    shared = len(cast.horses_of(horse.owner))
    return min(len(UPDATES), max(HORSE_MINIMUM, -(-FEED_MINIMUM // shared)))


def _words(run, horse) -> Dict[str, Any]:
    history = run.made["history"][horse.name]
    herd = run.made["herd"][horse.name]
    return {"name": horse.barn_name or horse.name, "group": herd["group"], "feed_plan": herd["feed_plan"],
            "last_farrier": day_words(history["last_farrier"]), "next_farrier": day_words(history["next_farrier"])}


def build(run) -> None:
    cast = run.cast
    keeper = run.driver.as_(run.made["keeper"])
    held_horse = cast.part_horse("held_update_horse")
    counts: Dict[str, int] = {}

    for horse in cast.horses:
        horse_id = run.made["horses"][horse.name]
        words = _words(run, horse)
        for kind, body in UPDATES[:how_many(cast, horse, run.made["lead"])]:
            update = keeper.post("/owner-updates", {"horse_id": horse_id, "kind": kind, "body": body.format(**words)})
            keeper.post(f"/owner-updates/{update['id']}/publish")
            counts[horse.name] = counts.get(horse.name, 0) + 1

    held: List[str] = []
    if held_horse is None:
        run.note("No horse is named for the held update (parts.held_update_horse), so no update is held for review.")
    else:
        update = keeper.post("/owner-updates", {
            "horse_id": run.made["horses"][held_horse.name], "kind": HELD_KIND, "sensitive": True,
            "body": HELD_BODY.format(**_words(run, held_horse))})
        keeper.post(f"/owner-updates/{update['id']}/submit")
        held.append(update["id"])

    run.made["updates"] = {"published": counts, "held": held}
