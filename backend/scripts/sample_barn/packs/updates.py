"""The owner update feed: what the barn tells each owner about their horse.

Every update is written by the barn's manager on the app's own form
(``POST /owner-updates``) and published (``POST /owner-updates/{id}/publish``),
so the owner's feed is the app's own read of published updates. It is
published as the app's publishing screen publishes it (``publish``): with the
version and the words the barn wrote, the readers the publication preview
shows, and a request id of the update's own, so the same publish request
sent again is answered with the stored publication and publishes nothing
more. One update
is marked sensitive. The app does not let a sensitive update be published by
its author: it is sent for review (``POST /owner-updates/{id}/submit``) and
waits there, held, which is the state the feed is meant to show.

How many updates a horse gets depends on the cast alone: each owner's feed
holds at least ``FEED_MINIMUM`` across that owner's horses. A horse the barn
itself owns has no owner to tell, and gets none.

An update says only what the barn's own records say: the horse's turnout
group and feed plan (the herd pack) and its farrier dates (the history
pack). A horse that lives outdoors has no stall and no turnout group, so
its updates are a set of their own that names the place it lives in, the
way the others name a group. The app dates an update when it is published
and has no field for an earlier day, so every update carries the day the
seed ran.

Which horse's update is held comes from the cast (``parts.held_update_horse``).
Where the cast leaves that part out, no update is held.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from scripts.sample_barn import layout, screens

NAME = "updates"
ROWS = (2,)
# Also reads ``screens.TRANSFER_HORSE`` without asking for it (``how_many``), as ``messages`` does and for the same
# reason: the transfer pack, which asks for it, is built wherever this one is.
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

#: The same, for a stalled horse turned out at night (out after the evening feed, in before the morning feed):
#: each update that says when the horse is out says so for the night.
_AT_NIGHT: Dict[int, Tuple[str, str]] = {
    0: ("routine", "{name} went out with the {group} after the evening feed and came in relaxed this morning. "
                   "Both meals eaten up."),
    5: ("wellness", "{name} finished all the hay in the stall today and is drinking well. No change to the feed "
                    "plan: {feed_plan}"),
    6: ("routine", "Turnout for {name}: out with the {group} after the evening feed, in before breakfast."),
    9: ("recap", "This week for {name}: turnout every night, two grooming sessions and a clean bill from the daily "
                 "checks."),
    11: ("wellness", "Quiet day for {name}: ate well, drank well and dozed in the stall through the afternoon."),
}
NIGHT_UPDATES: Tuple[Tuple[str, str], ...] = tuple(_AT_NIGHT.get(index, update) for index, update in enumerate(UPDATES))

#: The same, for a horse that lives outdoors: ``{place}`` is the pasture or dry lot it lives in.
OUTDOOR_UPDATES: Tuple[Tuple[str, str], ...] = (
    ("routine", "{name} was grazing quietly in the {place} at the morning check. Both meals eaten up."),
    ("wellness", "Weekly check on {name}: bright eyes, good appetite, legs cool and tight. Weight is holding steady."),
    ("routine", "The farrier saw {name} on {last_farrier}. Stood quietly, and the feet look good. "
                "The next visit is booked for {next_farrier}."),
    ("routine", "{name} had a thorough groom today: curry, brush and feet picked out. The coat is looking glossy."),
    ("routine", "The water trough in the {place} was scrubbed and refilled today, and the fence line walked."),
    ("wellness", "{name} cleaned up the morning hay and is drinking well. No change to the feed plan: {feed_plan}"),
    ("routine", "{name} lives out in the {place}: checked at the morning and evening feeds, and all is well."),
    ("wellness", "{name} was a little fresh at feed time today, then settled as soon as the hay went out."),
    ("routine", "Feet picked out and legs checked at the evening feed. Nothing to report for {name}."),
    ("recap", "This week for {name}: out in the {place} every day, two grooming sessions and a clean bill from the "
              "daily checks."),
    ("routine", "{name} was first to the gate at feed time and waited politely."),
    ("wellness", "Quiet day for {name}: ate well, drank well and dozed in the sun."),
)

#: The update that is held. A scrape is the barn's to describe carefully, so it goes to review first.
HELD_KIND = "incident"
HELD_BODY = ("{name} came in from turnout with a small scrape on the near hind. Cleaned and dressed, and sound at "
             "the walk. We will keep an eye on it and ask the vet to look at the next visit.")
HELD_BODY_OUTDOORS = ("{name} had a small scrape on the near hind at the morning check. Cleaned and dressed, and "
                      "sound at the walk. We will keep an eye on it and ask the vet to look at the next visit.")


def day_words(day) -> str:
    """A date as the barn would write it: 3 December."""
    return f"{day.day} {day:%B}"


def how_many(cast, horse, barn_owner_key: str) -> int:
    """How many updates ``horse`` gets: enough that its owner's feed reaches
    the minimum, and none for a horse the barn itself owns. The feed counts
    only the horses that stay at the first barn: the one the second barn
    takes at the end of the run (``screens.TRANSFER_HORSE``) leaves its
    updates behind it, so the owner's other horses carry the minimum."""
    if horse.owner == barn_owner_key:
        return 0
    moved = cast.part_horse(screens.TRANSFER_HORSE)
    staying = [other for other in cast.horses_of(horse.owner) if other != moved] or [horse]
    return min(len(texts(horse)), max(HORSE_MINIMUM, -(-FEED_MINIMUM // len(staying))))


def texts(horse, when: Optional[str] = None) -> Tuple[Tuple[str, str], ...]:
    """What the barn writes about ``horse``, oldest first: by where it lives,
    and for a stalled horse by when it is out (``when``, the turnout schedule
    the horse was stored with)."""
    if horse.lives_in != layout.STALL:
        return OUTDOOR_UPDATES
    return NIGHT_UPDATES if when == "night" else UPDATES


def held_text(horse) -> str:
    return HELD_BODY if horse.lives_in == layout.STALL else HELD_BODY_OUTDOORS


def publish_request_id(update_id: str) -> str:
    """The id an update's publish carries. The same update always gives the
    same id, so the app answers the same publish request sent again as a
    replay of the first (its stored publication), never as a second
    publication."""
    return "sample-barn-publish-" + update_id


def publish(keeper, update: Dict[str, Any]) -> Dict[str, Any]:
    """Publish ``update`` (as ``POST /owner-updates`` answered it) as the app's
    publishing screen does (``components/OwnerUpdatePublication.jsx``): it
    sends back the version and the words the update was written with, and the
    readers its publication preview shows
    (``GET /owner-updates/{id}/publication-preview``), under one request id."""
    shown = keeper.get(f"/owner-updates/{update['id']}/publication-preview")
    return keeper.post(f"/owner-updates/{update['id']}/publish", {
        "request_id": publish_request_id(update["id"]), "reviewed_version": update["updated_at"],
        "body": update["body"], "audience_user_ids": shown["audience_user_ids"]})


def _words(run, horse) -> Dict[str, Any]:
    history = run.made["history"][horse.name]
    herd = run.made["herd"][horse.name]
    return {"name": horse.barn_name or horse.name, "group": herd["group"], "place": horse.place,
            "feed_plan": herd["feed_plan"],
            "last_farrier": day_words(history["last_farrier"]), "next_farrier": day_words(history["next_farrier"])}


def build(run) -> None:
    cast = run.cast
    keeper = run.driver.as_(run.made["keeper"])
    held_horse = cast.part_horse("held_update_horse")
    counts: Dict[str, int] = {}

    for horse in cast.horses:
        horse_id = run.made["horses"][horse.name]
        words = _words(run, horse)
        written = texts(horse, run.made["herd"][horse.name]["when"])
        for kind, body in written[:how_many(cast, horse, run.made["lead"])]:
            update = keeper.post("/owner-updates", {"horse_id": horse_id, "kind": kind, "body": body.format(**words)})
            publish(keeper, update)
            counts[horse.name] = counts.get(horse.name, 0) + 1

    held: List[str] = []
    if held_horse is not None:               # left out by the cast: the run's report says so
        update = keeper.post("/owner-updates", {
            "horse_id": run.made["horses"][held_horse.name], "kind": HELD_KIND, "sensitive": True,
            "body": held_text(held_horse).format(**_words(run, held_horse))})
        keeper.post(f"/owner-updates/{update['id']}/submit")
        held.append(update["id"])

    run.made["updates"] = {"published": counts, "held": held}
