"""The horse that has moved to the second barn: its move accepted there, and its history carried over.

Which horse it is comes from the cast (``parts.transfer_horse``). Where the cast leaves that part out, nothing here
is built and the run's report says so. The cast's own check takes no horse another part uses, none the file calls
a lesson horse, none whose owner rides (the lessons and the show at the first barn use those), and not the only
horse of an owner who signs in: the app moves such an owner's account with the horse, and their own screens would
then be the second barn's.

The first barn's manager starts the horse's move to the second barn (``POST /horse-moves/facility``). The app asks
the horse's owner to agree first when the owner has an account; where the owner signs in, they agree here as
themselves (``POST /horse-moves/{id}/approve``). An owner with an account whom the seed does not sign in as would
leave the move waiting for them, and the run would say so. The second barn's manager then accepts it as the
receiving barn (``POST /horse-moves/{id}/approve``). On acceptance the app itself:

- puts a cleaned copy of the horse's medications, vet records, farrier visits, injuries and wellness records in
  the second barn; the originals stay with the first barn;
- moves the horse, its passport and its equipment to the second barn, and clears its stall, turnout group and
  trainer;
- lets the horse go from the first barn's schedule: its own care templates stop and their tasks still to come
  are removed, and a template it shares drops it.

Every row the acceptance writes is written inside the run, so it carries the tag and goes with the sample barn.
This is built last, after every other pack has written what it writes about every horse at the first barn. The
horse being sold (``sale``) is another horse; its move stays waiting for the second barn.
"""
from __future__ import annotations

from scripts.sample_barn import screens

NAME = "transfer"
ROWS = (20,)
PARTS = ("transfer_horse",)
PRODUCTION_BRANCHES = ()
SWITCHES = ()
NEEDS = ("people", "herd", "history")

PART = screens.TRANSFER_HORSE
#: The cast role of the second barn's manager, who answers for the receiving barn.
RECEIVING_ROLE = "second_barn_manager"
MOVE_NOTE = "Moving to the second barn for the winter, with its records."
#: The move's states (core/horse_moves).
AWAITING_OWNER = "awaiting_owner"
AWAITING_DESTINATION = "awaiting_destination"
COMPLETED = "completed"


def receiver(cast):
    """The second barn's manager, who signs in to make that barn."""
    return next((person for person in cast.sign_ins() if person.role == RECEIVING_ROLE), None)


def build(run) -> None:
    horse = run.cast.part_horse(PART)
    if horse is None:                        # left out by the cast: the run's report says so
        return
    keeper = run.driver.as_(run.made["keeper"])
    horse_id = run.made["horses"][horse.name]

    move = keeper.post("/horse-moves/facility", {
        "horse_id": horse_id, "destination_barn_id": run.made["barns"]["second"], "note": MOVE_NOTE})
    if move["status"] == AWAITING_OWNER:
        if run.driver.signed_in(horse.owner):
            move = run.driver.as_(horse.owner).post(f"/horse-moves/{move['id']}/approve")
        else:
            run.note("The move of the horse going to the second barn waits for its owner, who does not sign in "
                     "here.")
    if move["status"] == AWAITING_DESTINATION:
        move = run.driver.as_(receiver(run.cast).key).post(f"/horse-moves/{move['id']}/approve")
    if move["status"] != COMPLETED:
        run.note("The move of the horse going to the second barn is not complete: the second barn holds none of "
                 "its history.")
    run.made["transfer"] = {"horse": horse.name, "move": move["id"], "status": move["status"],
                            "carried": dict(move.get("carried_counts") or {}),
                            "owner_outcome": move.get("owner_account_outcome")}
