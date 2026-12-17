"""Conversations: one-to-one threads between the barn's manager and each owner, and each of the barn's staff.

Every message is written by its sender on the app's own form (``POST /messages``), naming the one person it is for
(``to_user_id``), so each thread is the app's own pairing of two people. A thread with an owner is about their horses'
next farrier visits, the dates the history pack booked; an owner gets one only where they sign in and have a horse.
The horse the second barn takes (``transfer``) is left out of it: its visits are the second barn's to book.
A groom's thread is about the day's work.

The app tells each recipient through its notice dispatcher, by the recipient's own preferences; the people pack
turned mail and push off for everyone, so each notice stays in the app.

The app's minor-safety gate refuses a message that reaches a guardian's account where the child the account holds a
profile for is banded under 13 (``403 COMMUNICATION_BLOCKED``, ``core/provider_messaging``). That thread stops at the
refusal, the run says how many threads it stopped, and the rest are written. Any other refusal fails the step.

No broadcast is sent. The screen is a broadcast's review, which lists who would receive it before it goes
(``POST /broadcasts/audience-review``, which writes nothing): opening it is a capture step. Sending one would put it
in every client's inbox, and is not done here.

The app dates a message when it is sent and has no field for an earlier time, so every message carries the time the
seed ran, in the order written below.
"""
from __future__ import annotations

import uuid
from typing import Dict, List, Tuple

from scripts.sample_barn import cast as casting
from scripts.sample_barn import screens
from scripts.sample_barn.driver import refused_with
from scripts.sample_barn.packs import updates

NAME = "messages"
ROWS = (15,)
# Reads ``screens.TRANSFER_HORSE`` without asking for it, only to leave the horse the second barn takes out of its
# owner's thread: the transfer pack asks for that part, and has no switch and needs only what this pack needs, so
# it is built wherever this one is (``test_sample_barn_parts``).
PARTS = ()
PRODUCTION_BRANCHES = ()
SWITCHES = ()
NEEDS = ("people", "herd", "history")

#: Who writes each message of a thread, in order: the barn's manager (``BARN``) or the other person (``THEM``).
BARN, THEM = "barn", "them"

#: An owner's thread. ``{visits}`` lists each of the owner's horses with its next farrier date.
OWNER_THREAD: Tuple[Tuple[str, str, str], ...] = (
    (BARN, "Farrier visits", "Hi! The farrier visits are booked: {visits}. Anything you'd like us to pass on?"),
    (THEM, "Re: Farrier visits", "Thanks for letting me know. Nothing new from me. Could he take a look at the "
                                 "fronts while he is here?"),
    (BARN, "Re: Farrier visits", "Will do. I'll send you a note after each visit."),
)

#: A groom's thread.
STAFF_THREAD: Tuple[Tuple[str, str, str], ...] = (
    (THEM, "Hay delivery", "The hay delivery came in this morning. It is stacked at the back of the feed room, "
                           "with the older bales at the front."),
    (BARN, "Re: Hay delivery", "Perfect, thank you. Please use the older bales first."),
)


def visits(run, horses) -> str:
    """The owner's horses, each with its next farrier date, in the cast's order."""
    booked = run.made["history"]
    return ", ".join(f"{horse.barn_name or horse.name} on {updates.day_words(booked[horse.name]['next_farrier'])}"
                     for horse in horses)


def owners(cast) -> List:
    """Owners who sign in and have a horse: each has a thread."""
    return [person for person in cast.sign_ins() if person.role == "horse_owner" and cast.horses_of(person.key)]


def held_back(cast) -> List:
    """The owners whose conversation the app's minor-safety gate stops (``BLOCKED``): a guardian of a child who
    rides and whom the app bands under 13 (``casting.YOUNGEST_IN_LESSONS``)."""
    young = {entry.guardian for entry in cast.riders()
             if entry.guardian and entry.age is not None and entry.age < casting.YOUNGEST_IN_LESSONS}
    return [person for person in owners(cast) if person.key in young]


def staff(cast) -> List:
    """The barn's staff who sign in: each has a thread."""
    return [person for person in cast.sign_ins() if person.role == "barn_staff"]


#: The app's refusal of a message its minor-safety gate stops.
BLOCKED = (403, "COMMUNICATION_BLOCKED")


def _thread(driver, keeper, other, thread, words) -> int:
    """Write ``thread`` between the manager and ``other``; the number of messages written. It stops at the gate's
    refusal."""
    for written, (who, subject, body) in enumerate(thread):
        sender, recipient = (keeper, other) if who == BARN else (other, keeper)
        response = sender.request("POST", "/messages", expect=(), json={
            "subject": subject, "body": body.format(**words), "to_user_id": recipient.user_id,
            "request_id": f"sample_barn_{uuid.uuid4().hex}"})
        if refused_with(response, *BLOCKED):
            return written
        if response.status_code not in (200, 201):
            raise driver.refusal("POST", "/messages", response)
    return len(thread)


def build(run) -> None:
    cast = run.cast
    keeper = run.driver.as_(run.made["keeper"])
    written: Dict[str, int] = {}
    moved = cast.part_horse(screens.TRANSFER_HORSE)       # the second barn's by the end of the run
    for person in owners(cast):
        written[person.key] = _thread(run.driver, keeper, run.driver.as_(person.key), OWNER_THREAD,
                                      {"visits": visits(run, [horse for horse in cast.horses_of(person.key)
                                                              if horse != moved])})
    for person in staff(cast):
        written[person.key] = _thread(run.driver, keeper, run.driver.as_(person.key), STAFF_THREAD, {})
    stopped = sum(written[person.key] < len(OWNER_THREAD) for person in owners(cast)) + sum(
        written[person.key] < len(STAFF_THREAD) for person in staff(cast))
    if stopped:
        run.note(f"{stopped} of {len(written)} conversations stopped at the app's minor-safety gate (403 "
                 f"COMMUNICATION_BLOCKED): a guardian's account whose child the app bands under 13.")
    run.made["messages"] = {"threads": written}
