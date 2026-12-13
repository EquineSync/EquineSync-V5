"""The horse being sold: listed for sale, with its move to the second barn
started and waiting for that barn's answer.

Which horse it is comes from the cast (``parts.sale_horse``). Where the cast
leaves that part out, nothing here is built and the run's report says so.

The barn's manager lists the horse (``PUT /horses/{id}/listing``) and starts
its move to the second barn (``POST /horse-moves/facility``). The app asks
the horse's owner to agree first when the owner has an account; an owner
who is only on the barn's records cannot answer in the app, so the barn that
holds the record stands for them. Where the owner signs in, they agree here
as themselves (``POST /horse-moves/{id}/approve``). An owner with an account
whom the seed does not sign in as would leave the move waiting for them, and
the run would say so. The move then waits for the second barn, which is the
state the screen shows: a sale in progress, with its transfer step open.

A change of owner is not seeded. The app changes a horse's owner only when
the current owner starts a transfer to a new owner's account and that
person accepts; the cast has no buyer.
"""
from __future__ import annotations

NAME = "sale"
ROWS = (4,)
PARTS = ("sale_horse",)
PRODUCTION_BRANCHES = ()
SWITCHES = ()
NEEDS = ("people", "herd")

PART = "sale_horse"
LISTING = "for_sale"
MOVE_NOTE = "Sold. Moving to the buyer's barn as soon as it confirms a stall."
#: The move's states (core/horse_moves).
AWAITING_OWNER = "awaiting_owner"
AWAITING_DESTINATION = "awaiting_destination"


def build(run) -> None:
    horse = run.cast.part_horse(PART)
    if horse is None:                        # left out by the cast: the run's report says so
        return
    keeper = run.driver.as_(run.made["keeper"])
    horse_id = run.made["horses"][horse.name]

    keeper.put(f"/horses/{horse_id}/listing", {"state": LISTING})
    move = keeper.post("/horse-moves/facility", {
        "horse_id": horse_id, "destination_barn_id": run.made["barns"]["second"], "note": MOVE_NOTE})
    if move["status"] == AWAITING_OWNER:
        if run.driver.signed_in(horse.owner):
            move = run.driver.as_(horse.owner).post(f"/horse-moves/{move['id']}/approve")
        else:
            run.note("The move of the horse being sold waits for its owner, who does not sign in here.")
    run.made["sale"] = {"horse": horse.name, "move": move["id"], "status": move["status"]}
